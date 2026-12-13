#!/usr/bin/env python3
"""京麦自动上架 MVP：预检、上传图片、发布多 SKU 商品并回查。"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import uuid
from collections import Counter
from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from source_pricing import component_mode, component_source_audit


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "config" / "modern-decorative-painting.reference.json"
STORE_CONFIG = ROOT / "config" / "store.local.json"
CATEGORY_ID = 35381
CATEGORY_NAME = "现代装饰画"
JDO_CLI = Path.home() / ".jdo-cli" / "bin" / "jdo-cli.exe"
JDO_BRIDGE = ROOT / "scripts" / "jdo_large_body_bridge.py"
JDO_RUNTIME = ROOT / "outputs" / ".runtime" / "jdo-cli.pyc"
PYTHON312_CANDIDATES = tuple(
    Path(value)
    for value in (
        os.environ.get("JDO_PYTHON312"),
        str(Path.home() / "AppData" / "Local" / "Programs" / "Python" / "Python312" / "python.exe"),
        r"C:\Program Files\LibreOffice\program\python.exe",
    )
    if value
)
MAX_IMAGE_BYTES = 3 * 1024 * 1024
IMAGE_FORMATS = {"JPEG", "PNG", "GIF", "WEBP"}
MAIN_IMAGE_FORMATS = {"JPEG", "PNG"}
PROFILE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
_ACTIVE_JDO_PROFILE: str | None = None
_VERIFIED_JDO_STORE: dict[str, Any] | None = None


class JdoError(RuntimeError):
    pass


def validate_full_edit_schema(payload: dict, request_text: str, *, confirm_sku_rebuild: str = "",
                              check_target_template: bool = False) -> list[dict]:
    schema = payload.get("schema")
    if isinstance(schema, str):
        schema = json.loads(schema)
    groups = [row for row in schema or [] if row.get("componentCode") == "SKUS"]
    if len(groups) != 1 or not groups[0].get("value"):
        raise JdoError("编辑 Schema 缺少唯一且非空的 SKU 集合")
    sku_rows = groups[0]["value"]
    existing_ids = set()
    missing_identity = False
    for sku in sku_rows:
        fields = {}
        for item in sku.get("value") or []:
            code = item["componentCode"]
            if code in fields:
                raise JdoError(f"编辑 Schema 的 SKU 字段重复：{code}")
            fields[code] = item
        if "SkuStockNum" in fields:
            raise JdoError("已有商品整版编辑禁止携带SkuStockNum；请用库存专用接口单独设置")
        sid = fields.get("SkuId", {}).get("value")
        uid = fields.get("SkuUUid", {}).get("value")
        if sid not in (None, ""):
            if not re.fullmatch(r"[1-9][0-9]*", str(sid)) or str(sid) in existing_ids:
                raise JdoError("编辑 Schema 的 SkuId 无效或重复")
            existing_ids.add(str(sid))
        if sid in (None, "") or uid is None or not str(uid).strip():
            missing_identity = True
        elif str(sid) != str(uid):
            raise JdoError("编辑 Schema 的 SkuId 和 SkuUUid 必须对应同一原 SKU")
        for attribute in fields.get("VenderCategoryValue", {}).get("value") or []:
            mappings = [p.get("value") for p in attribute.get("properties") or [] if p.get("key") == "mappingId"]
            if (len(mappings) != 1 or isinstance(mappings[0], bool)
                    or not isinstance(mappings[0], (int, str)) or not str(mappings[0]).strip()):
                raise JdoError(f"销售属性 {attribute['componentCode']} 的 mappingId 必须非空，"
                               "请用原销售属性的 attrValues 回填并核对颜色图组后再提交")
    if check_target_template and target_category_requires_sku_rebuild(payload["productApplyDTO"], existing_ids):
        missing_identity = True
    if missing_identity:
        scope = json.dumps(require_verified_jdo_store(), ensure_ascii=False, sort_keys=True)
        fingerprint = hashlib.sha256((scope + "\n" + request_text).encode("utf-8")).hexdigest()
        if confirm_sku_rebuild != fingerprint:
            raise JdoError("目标类目模板或编辑 Schema 缺少 SkuId 或 SkuUUid。旧链接将失效，需重新生成新 SKU ID。"
                           "请告知商家并取得二次明确确认后，再对同店同一请求传入 "
                           f"--confirm-sku-rebuild {fingerprint}")
    return sku_rows


def target_category_requires_sku_rebuild(product_apply: dict, existing_ids: set[str]) -> bool:
    product_id = product_apply["productId"]
    target_category = str((product_apply.get("categoryDTO") or {}).get("lastCategoryId") or "")
    if not re.fullmatch(r"[1-9][0-9]*", target_category):
        raise JdoError("编辑请求缺少有效的目标类目，无法核对 SKU 身份")
    detail = get("jdo-product-status", "/rest/sp-product/v0/products/{productId}",
                 {"productId": product_id, "scene": "pop"}).get("data") or {}
    product = detail.get("productInfo") or {}
    current_id = product.get("productId") or detail.get("productId")
    current_category = str((product.get("categoryDetail") or detail.get("categoryDTO") or {}).get("lastCategoryId") or "")
    if str(current_id) != str(product_id) or not re.fullmatch(r"[1-9][0-9]*", current_category):
        raise JdoError("未能核对原商品和当前类目，已阻止整版编辑")
    current_skus = detail.get("skuList")
    if not isinstance(current_skus, list) or not current_skus:
        raise JdoError("未取得原商品 SKU 清单，已阻止整版编辑")
    current_ids = {str(row.get("skuId") or "") for row in current_skus if isinstance(row, dict)}
    if len(current_ids) != len(current_skus) or any(not re.fullmatch(r"[1-9][0-9]*", sku_id) for sku_id in current_ids):
        raise JdoError("原商品 SKU 清单存在重复或无效身份，已阻止整版编辑")
    if existing_ids - current_ids:
        raise JdoError("编辑 Schema 含不属于原商品的 SkuId，已阻止整版编辑")
    response = get("jdo-product-publish", "/rest/sp-product/v0/product-schemas",
                   {"scene": "pop", "lastCategoryId": int(target_category), "productId": product_id})
    data = response.get("data")
    if isinstance(data, list) and len(data) == 1:
        item = data[0]
        if isinstance(item, str):
            data = json.loads(item)
        elif isinstance(item, dict) and "componentList" in item:
            data = item
    if isinstance(data, dict):
        if any(field in data and str(data[field]) != expected for field, expected in (
                ("productId", str(product_id)), ("lastCategoryId", target_category))):
            raise JdoError("官方模板不属于本次商品和目标类目，已阻止整版编辑")
        data = data.get("componentList")
    if not isinstance(data, list) or not data:
        raise JdoError("未取得官方目标类目模板，已阻止整版编辑")
    group = next((row for row in data if row.get("componentCode") == "SKUS"), {})
    required = {"SkuId", "SkuUUid"}
    rows = group.get("value") or []
    if current_ids - existing_ids:
        return True
    if rows:
        return any(not required <= {item.get("componentCode") for item in row.get("value") or []
                                    if item.get("value") is not None and str(item["value"]).strip()} for row in rows)
    return not required <= {item.get("componentCode") for item in group.get("childrenComponents") or []}


def configure_jdo_profile(profile: str) -> str:
    global _ACTIVE_JDO_PROFILE, _VERIFIED_JDO_STORE
    normalized = str(profile or "").strip().lower()
    if not normalized:
        raise JdoError("必须明确指定 jdo-cli Profile")
    if normalized == "default":
        raise JdoError("禁止使用含糊的 default Profile，请使用店铺专属名称")
    if not PROFILE_PATTERN.fullmatch(normalized):
        raise JdoError(f"jdo-cli Profile 名称不合法：{profile}")
    _ACTIVE_JDO_PROFILE = normalized
    _VERIFIED_JDO_STORE = None
    return normalized


def active_jdo_profile() -> str:
    if not _ACTIVE_JDO_PROFILE:
        raise JdoError("必须先明确指定 jdo-cli Profile")
    return _ACTIVE_JDO_PROFILE


def mark_jdo_store_verified(profile: str, vender_id: int, shop_name: str, shop_id: int | None = None) -> None:
    global _VERIFIED_JDO_STORE
    active_profile = active_jdo_profile()
    if str(profile).strip().lower() != active_profile:
        raise JdoError(f"店铺核验 Profile 与当前 Profile 不一致：{profile} != {active_profile}")
    if int(vender_id or 0) <= 0 or not str(shop_name or "").strip():
        raise JdoError("店铺身份核验结果不完整")
    _VERIFIED_JDO_STORE = {
        "profile": active_profile,
        "venderId": int(vender_id),
        "shopName": str(shop_name).strip(),
    }
    if shop_id:
        _VERIFIED_JDO_STORE["shopId"] = int(shop_id)


def require_verified_jdo_store() -> dict[str, Any]:
    profile = active_jdo_profile()
    if not _VERIFIED_JDO_STORE or _VERIFIED_JDO_STORE.get("profile") != profile:
        raise JdoError(f"Profile {profile} 尚未完成店铺身份回查，禁止写操作")
    return dict(_VERIFIED_JDO_STORE)


def recheck_verified_jdo_store() -> dict[str, Any]:
    expected = require_verified_jdo_store()
    data = get(
        "jdo-seller-info",
        "/rest/sp-seller/v0/venderinfo",
        {"scopeSet": "baseInfo"},
    ).get("data") or {}
    shop = data.get("shopBaseInfo") or {}
    actual_vender_id = int(data.get("venderId") or 0)
    actual_shop_name = str(shop.get("shopName") or "").strip()
    if (
        actual_vender_id != int(expected["venderId"])
        or actual_shop_name != str(expected["shopName"])
        or (expected.get("shopId") and str(expected["shopId"]) != str(shop.get("shopId") or ""))
    ):
        raise JdoError(
            f"写操作前店铺身份已变化：Profile={expected['profile']}, "
            f"venderId={actual_vender_id}, shopName={actual_shop_name}"
        )
    return expected


def profile_bound_arguments(arguments: list[str]) -> list[str]:
    profile = active_jdo_profile()
    bound = list(arguments)
    if "--profile" in bound:
        index = bound.index("--profile")
        supplied = bound[index + 1] if index + 1 < len(bound) else ""
        if supplied != profile:
            raise JdoError(f"命令 Profile 与当前 Profile 不一致：{supplied} != {profile}")
        return bound
    return [*bound, "--profile", profile]


def jdo_arguments_are_write(arguments: list[str]) -> bool:
    if not arguments or arguments[0] != "invoke":
        return False
    if "--method" not in arguments:
        return False
    index = arguments.index("--method")
    method = arguments[index + 1].upper() if index + 1 < len(arguments) else ""
    return method not in {"", "GET", "HEAD", "OPTIONS"}


def decode_process_output(value: bytes) -> str:
    if not value:
        return ""
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return value.decode(encoding)
        except UnicodeDecodeError:
            continue
    return value.decode("utf-8", errors="replace")


def _cli_result(completed, *, method=None, url=None):
    """Keep the JSON channel separate from benign diagnostics on Windows."""
    def text(raw):
        return raw if isinstance(raw, str) else decode_process_output(raw)
    out, err = text(completed.stdout), text(completed.stderr)
    if out.strip() and err.strip() and any(
            line.lstrip().startswith(("{", "[{", "HTTP ")) for line in err.splitlines()):
        raise JdoError("出现多份接口回执，保留原请求待核。")
    parsed = parse_response(out if out.strip() else err, method=method, url=url)
    if completed.returncode or not out.strip():
        raise JdoError("进程结果与接口回执不一致，请先回查原请求。")
    return parsed


def _single_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("重复字段")
    return obj


def _bad_number(value):
    raise ValueError("非有限值")


def parse_response(text: str, *, method=None, url=None) -> dict[str, Any]:
    cleaned = text.strip().lstrip("\ufeff")
    header = re.match(r"^HTTP (\d{3})[^:\r\n]*:\s*", cleaned)
    if header:
        cleaned = cleaned[header.end():]
    try:
        payload = json.loads(cleaned, object_pairs_hook=_single_object, parse_constant=_bad_number)
    except (ValueError, RecursionError) as exc:
        raise JdoError("jdo-cli 回执无法唯一解析，请先核对原请求。") from exc
    if not isinstance(payload, dict) or ("success" in payload and type(payload["success"]) is not bool):
        raise JdoError("jdo-cli 回执格式异常，结果待核。")
    if header and not header[1].startswith("2"):
        raise JdoError("接口传输状态异常，操作结果待回查。")
    if payload.get("success") is False:
        errors = payload.get("errorList") or []
        if isinstance(errors,dict):
            errors=[errors]
        complete_codes=isinstance(errors,list) and all(isinstance(item,dict) for item in errors)
        errors=[item for item in errors if isinstance(item,dict)] if isinstance(errors,list) else []
        message = "; ".join(
            f"{item.get('code', 'UNKNOWN')} {item.get('message', '')}" for item in errors
        )
        error=JdoError(message or "jdo-cli 调用失败")
        codes=[str(item.get('code','')) for item in errors]
        error.platform_codes=sorted(set(codes)) if complete_codes and all(re.fullmatch(r'[0-9]{6,14}',c) for c in codes) else []
        error.platform_call=(method,url)
        result_data=payload.get('data')
        error.no_issued_ids=(result_data is None or result_data=={})
        error.no_issued_ids=error.no_issued_ids and not any(payload.get(k) for k in ('applyId','productId','jobId','taskId'))
        # A negative envelope with row results or an unfamiliar response shape cannot prove an all-or-none refusal.
        refusal_envelope={'success','errorList','data','requestId','traceId','code','message','msg','timestamp'}
        refusal_fields={'code','message','msg','description'}
        error.no_partial_results=bool(error.no_issued_ids and error.platform_codes and set(payload)<=refusal_envelope
                                      and all(set(row)<=refusal_fields for row in errors))
        request_id=str(payload.get('requestId') or '')
        error.request_id=request_id if re.fullmatch('[a-fA-F0-9-]{6,64}',request_id) else None
        raise error
    if (payload.get("errorList")
            or payload.get("partial") or payload.get("truncated") or payload.get("ok") is False
            or ("success" not in payload and "data" not in payload)):
        raise JdoError("接口返回错误或不完整结果，请回查原请求，不重复写入。")
    return payload


def run_jdo(arguments: list[str]) -> dict[str, Any]:
    bound_arguments = profile_bound_arguments(arguments)
    if jdo_arguments_are_write(bound_arguments):
        recheck_verified_jdo_store()
    executable = Path(os.environ.get("JDO_CLI_PATH", str(JDO_CLI)))
    if not executable.exists():
        raise JdoError(f"找不到 jdo-cli：{executable}")
    environment = os.environ.copy()
    environment["JDO_ENV"] = "prod"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    from listing_eligibility_entry import run_cli
    completed = run_cli(
        [str(executable), *bound_arguments], arguments=bound_arguments,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
    )
    return _cli_result(completed)


def ensure_jdo_runtime() -> Path:
    try:
        from PyInstaller.archive.readers import CArchiveReader
    except ImportError as exc:
        raise JdoError("当前Python缺少PyInstaller，无法读取jdo-cli运行时代码") from exc
    executable = Path(os.environ.get("JDO_CLI_PATH", str(JDO_CLI)))
    if not executable.exists():
        raise JdoError(f"找不到 jdo-cli：{executable}")
    runtime = CArchiveReader(str(executable)).extract("jdo-cli")
    JDO_RUNTIME.parent.mkdir(parents=True, exist_ok=True)
    if not JDO_RUNTIME.exists() or JDO_RUNTIME.read_bytes() != runtime:
        JDO_RUNTIME.write_bytes(runtime)
    return JDO_RUNTIME


def _invoke_with_official_cli(
    *, url: str, method: str, body: str | None, skill_id: str, params: dict[str, Any] | None, yes: bool, profile: str,
) -> dict[str, Any]:
    executable = Path(os.environ.get("JDO_CLI_PATH", str(JDO_CLI)))
    arguments = ["invoke", "--skill-id", skill_id, "--url", url, "--method", method.upper(), "--profile", profile,
                 "--request-identity", "vender", "--timeout", "180"]
    if params is not None:
        arguments += ["--params", json.dumps(params, ensure_ascii=False, separators=(",", ":"))]
    if body is not None:
        arguments += ["--body", body]
    if yes:
        arguments.append("--yes")
    environment = os.environ.copy()
    environment["JDO_ENV"] = "prod"
    completed = subprocess.run([str(executable), *arguments], cwd=ROOT, env=environment, capture_output=True, check=False)
    return _cli_result(completed, method=method.upper(), url=url)


def run_jdo_large(
    *, url: str, method: str, body_path: Path | None = None, body_text: str | None = None, skill_id: str,
    params: dict[str, Any] | None = None, yes: bool = False, confirm_sku_rebuild: str = "",
    before_full_edit_submit: Callable[[], None] | None = None,
) -> dict[str, Any]:
    profile = active_jdo_profile()
    if method.upper() not in {"GET", "HEAD", "OPTIONS"}:
        recheck_verified_jdo_store()
    import jdo_bridge_probe as probe

    if body_path is not None:
        if body_text is not None:
            raise ValueError("请提供单一请求体来源")
        body_text = Path(body_path).read_bytes().decode("utf-8")
    if method.upper() == "POST" and url.rstrip("/") == "/rest/sp-product/v0/product-applies":
        payload = json.loads(body_text or "{}")
        product_apply = payload.get("productApplyDTO") or {}
        if product_apply.get("productId"):
            validate_full_edit_schema(payload, body_text, confirm_sku_rebuild=confirm_sku_rebuild,
                                      check_target_template=True)
            # Send the exact checked text even on the large-body route.
            body_path = None
    if not probe.needs_bridge(body_text):
        # Small request: the official CLI takes it on the command line. No system Python, no runtime extraction.
        if before_full_edit_submit:
            before_full_edit_submit()
        return _invoke_with_official_cli(
            url=url, method=method, body=body_text, skill_id=skill_id, params=params, yes=yes, profile=profile)
    python312 = probe.find_bridge_python()
    if not python312:
        raise JdoError(probe.bridge_status(exe=Path(os.environ.get("JDO_CLI_PATH", str(JDO_CLI))), python=None, runtime_ok=None)["userMessage"])
    runtime = ensure_jdo_runtime()
    verdict = probe.probe_runtime(runtime, runtime.read_bytes(), python=python312, cache=runtime.parent / "bridge-probe.json")
    if not verdict.get("ok"):
        raise JdoError(verdict.get("userMessage") or probe.interface_changed_message())
    JDO_RUNTIME.parent.mkdir(parents=True, exist_ok=True)
    request_path = JDO_RUNTIME.parent / f"request-{uuid.uuid4().hex}.json"
    request_path.write_text(json.dumps({
        "url": url,
        "method": method,
        **({"bodyFile": str(body_path.resolve())} if body_path is not None else {"body": body_text}),
        "params": params,
        "skillId": skill_id,
        "requestIdentity": "vender",
        "profile": profile,
        "timeout": 180,
        "yes": yes,
    }, ensure_ascii=False), encoding="utf-8")
    environment = os.environ.copy()
    environment["JDO_ENV"] = "prod"
    try:
        if before_full_edit_submit:
            before_full_edit_submit()
        completed = subprocess.run(
            [str(python312), str(JDO_BRIDGE), "--runtime", str(runtime), "--request", str(request_path)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    finally:
        request_path.unlink(missing_ok=True)
    return _cli_result(completed, method=method.upper(), url=url)


def get(skill: str, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    arguments = ["invoke", "--skill-id", skill, "--url", url, "--method", "GET"]
    if params:
        arguments += ["--params", json.dumps(params, ensure_ascii=False, separators=(",", ":"))]
    arguments += ["--request-identity", "vender"]
    return run_jdo(arguments)


def product_status_code(product: dict[str, Any]) -> int | None:
    value = product.get("productStatusNew")
    if value is None:
        value = product.get("productStatus")
        if isinstance(value, dict):
            value = value.get("productStatusNew")
    if type(value) in (int, str) and re.fullmatch(r"[0-9]+", str(value)):
        return int(value)
    return None


def verify_configured_store_identity(store_config_path: Path, profile: str) -> dict[str, Any]:
    config = load_json(store_config_path)
    expected = (config.get("stores") or {}).get(profile) or config.get("store") or {}
    return verify_store_identity(expected, profile)


def verify_store_identity(expected: dict[str, Any], profile: str) -> dict[str, Any]:
    expected_profile = str(expected.get("profile") or "").strip().lower()
    active_profile = configure_jdo_profile(profile)
    if expected_profile != active_profile:
        raise JdoError(
            f"命令 Profile 与店铺配置不一致：{active_profile} != {expected_profile or '未配置'}"
        )
    expected_vender_id = int(expected.get("venderId") or 0)
    expected_shop_name = str(expected.get("shopName") or "").strip()
    if expected_vender_id <= 0 or not expected_shop_name:
        raise JdoError("店铺配置缺少有效的 venderId 或 shopName")
    data = get(
        "jdo-seller-info",
        "/rest/sp-seller/v0/venderinfo",
        {"scopeSet": "baseInfo"},
    ).get("data") or {}
    shop = data.get("shopBaseInfo") or {}
    vender_id = int(data.get("venderId") or 0)
    shop_name = str(shop.get("shopName") or "").strip()
    if (vender_id != expected_vender_id or shop_name != expected_shop_name
            or (expected.get("shopId") and str(expected["shopId"]) != str(shop.get("shopId") or ""))):
        raise JdoError(
            f"Profile {active_profile} 对应店铺与配置不一致："
            f"venderId={vender_id}, shopName={shop_name}"
        )
    if int(shop.get("type", -1)) != 0 or int(shop.get("status") or 0) != 1:
        raise JdoError(f"Profile {active_profile} 对应店铺不是正常 POP 状态")
    mark_jdo_store_verified(active_profile, vender_id, shop_name, shop.get("shopId"))
    return {
        "profile": active_profile,
        "venderId": vender_id,
        "shopName": shop_name,
        "shopId": int(shop.get("shopId") or 0),
    }


def required(component: dict[str, Any]) -> bool:
    for rule in component.get("validateRule") or []:
        if rule.get("validateType") != "required":
            continue
        value = rule.get("validateRule")
        return value is True or (isinstance(value, str) and value.lower() == "true")
    return False


def flatten(components: list[dict[str, Any]], path: str = "root") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in components or []:
        code = item.get("componentCode")
        if not code:
            continue
        options = [
            {"label": option.get("label"), "value": option.get("value")}
            for option in item.get("optionsValueList") or []
            if option.get("label") is not None or option.get("value") is not None
        ]
        rows.append(
            {
                "path": path,
                "componentCode": code,
                "title": item.get("componentTitle"),
                "inputType": item.get("inputType"),
                "required": required(item),
                "options": options,
                "devTips": item.get("devTips"),
            }
        )
        rows += flatten(item.get("childrenComponents") or [], f"{path}/{code}")
    return rows


def brandless_option(schema: dict[str, Any]) -> bool:
    from listing_eligibility import brandless_option as allowed
    return allowed(schema)


def reference_output(category_id):
    return REFERENCE if category_id == CATEGORY_ID else REFERENCE.parent / f'category-{category_id}.reference.json'


def refresh_reference(
    output: Path | None, category_id: int | None = None, category_name: str = "",
    brand_category_id: int | None = None, *, terms=(),
) -> dict[str, Any]:
    from listing_eligibility_entry import read_budget
    with read_budget():
        return _refresh_reference(output, category_id, category_name, brand_category_id, terms)


def _refresh_reference(output, category_id, category_name, brand_category_id, terms):
    from listing_eligibility import authorized_reference
    from listing_eligibility_entry import brands_for_template, remaining_seconds, reference_inputs
    category_id, terms = reference_inputs(output, category_id, category_name, terms)
    if not category_id and not terms:
        raise JdoError('尚无本商品的末级类目，请传商品事实关键词、已知末级类目 ID 或原任务参考文件')
    evidence = authorized_reference(get, require_verified_jdo_store(), category_id=category_id, terms=terms,
                                    brand_category_id=brand_category_id, time_budget_seconds=remaining_seconds())
    live = evidence['category']
    category_id = int(live['categoryId'])
    category_name = live.get('categoryName') or category_name
    output = output if output is not None else reference_output(category_id)
    schema_response = get(
        "jdo-product-publish",
        "/rest/sp-product/v0/product-schemas",
        {"lastCategoryId": str(category_id), "scene": "pop"},
    )
    rows = schema_response.get("data")
    if not isinstance(rows, list) or len(rows) != 1:
        raise JdoError("未取得本店末级类目的唯一发布模板")
    schema = json.loads(rows[0]) if isinstance(rows[0], str) else rows[0]
    if not isinstance(schema, dict) or not isinstance(schema.get("componentList"), list):
        raise JdoError("发布模板缺少可核验组件")

    zones = get("jdo-product-material", "/rest/sp-product/v0/media-zones").get("data") or []
    image_zone = next((item for item in zones if item.get("zoneType") == 1), None)
    if not image_zone:
        raise JdoError("当前店铺没有图片空间")
    media_categories = get(
        "jdo-product-material",
        "/rest/sp-product/v0/media-zones/{zoneId}/categories",
        {"zoneId": image_zone["zoneId"], "page": 1, "pageSize": 100},
    ).get("data") or []
    default_category = next(
        (item for item in media_categories if item.get("categoryName") == "我的本地文件"),
        next((item for item in media_categories if item.get("status") == 1), None),
    )
    if not default_category:
        raise JdoError("图片空间没有可用分类")

    warnings: list[str] = []
    sale_attributes: Any = None
    try:
        sale_attributes = get(
            "jdo-product-publish",
            "/rest/sp-product/v0/categories/{categoryId}/sale-attr-templates",
            {"categoryId": category_id},
        ).get("data")
    except JdoError as exc:
        warnings.append(f"销售属性模板暂不可用：{exc}")

    result = {
        "schemaVersion": 1,
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "scene": "pop",
        "category": {"id": category_id, "name": category_name},
        "brands": brands_for_template(evidence["brands"], schema),
        "authorizedBrandCount":sum(str(row["brandId"]) != "-1" for row in evidence["brands"]),
        "thirdCategoryId": evidence['thirdCategoryId'],
        "shopIdentity": require_verified_jdo_store(),
        "brandSource": "shop-authorization",
        "schema": schema,
        "componentCatalog": flatten(schema.get("componentList") or []),
        "media": {
            "zoneId": image_zone["zoneId"],
            "freeSize": image_zone.get("freeSize"),
            "categories": media_categories,
            "defaultCategoryId": default_category["categoryId"],
            "defaultCategoryName": default_category.get("categoryName"),
        },
        "saleAttributeTemplates": sale_attributes,
        "warnings": warnings,
    }
    recheck_verified_jdo_store()
    output.parent.mkdir(parents=True, exist_ok=True)
    from photo_generation import atomic_json
    atomic_json(output, result)
    return result


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def present(value: Any) -> bool:
    return value is not None and str(value).strip() not in {"", "待填写", "TODO"}


def weighted_text_length(value: str) -> int:
    return sum(1 if ord(character) < 128 else 2 for character in value)


def size_suffix(order: int) -> str:
    if order < 1:
        raise ValueError("尺寸顺序必须为正整数")
    result = ""
    while order > 0:
        order -= 1
        result = chr(65 + order % 26) + result
        order //= 26
    return result


def resolved_vendor_sku(manifest: dict[str, Any], sku: dict[str, Any]) -> str:
    product = manifest.get("product") or {}
    prefix = str(product.get("vendorSkuPrefix") or "GZH").strip()
    style_start = int(product.get("vendorStyleStart") or 10000)
    style_order = int(sku.get("vendorStyleOrder") or sku.get("styleOrder") or 0)
    size_order = int(sku.get("vendorSizeOrder") or sku.get("sizeOrder") or 0)
    generated = f"{prefix}{style_start + style_order - 1:05d}{size_suffix(size_order)}"
    return str(sku.get("vendorSku") or generated).strip()


def size_dimensions(value: str) -> tuple[Decimal, Decimal, str]:
    if value == "单规格":
        return Decimal("0"), Decimal("0"), value
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*cm\s*", value)
    if match:
        width = Decimal(match.group(1))
        height = Decimal(match.group(2))
        return max(width, height), min(width, height), value
    single = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(cm|寸)\s*", value, re.I)
    if not single:
        raise ValueError(f"无法识别尺寸：{value}")
    length = Decimal(single.group(1))
    if single.group(2) == "寸":
        length *= Decimal("2.54")
    return length, Decimal("0"), value


def resolve_path(manifest_path: Path, local_path: str) -> Path:
    candidate = Path(local_path)
    if not candidate.is_absolute():
        candidate = manifest_path.parent / candidate
    return candidate.resolve()


def validate_image(item: dict[str, Any], path: Path) -> tuple[list[str], list[str]]:
    if not path.exists():
        return [f"图片不存在：{path}"], []
    errors: list[str] = []
    warnings: list[str] = []
    try:
        with Image.open(path) as image:
            width, height = image.size
            image_format = (image.format or "").upper()
    except Exception as exc:
        return [f"无法读取图片 {path.name}：{exc}"], []
    if image_format not in IMAGE_FORMATS:
        errors.append(f"图片格式不支持：{path.name} ({image_format})")
    role = item.get("role")
    if role in {"spu_main", "sku_main"}:
        if image_format not in MAIN_IMAGE_FORMATS:
            errors.append(f"主图仅支持JPEG或PNG实际编码：{path.name} ({image_format})")
        if width != height:
            errors.append(f"{role} 必须为1:1：{path.name} 当前{width}x{height}")
        if min(width, height) <= 480:
            errors.append(f"{role} 宽高必须大于480px：{path.name}")
    if role in {"search_main", "long"}:
        if width * 4 != height * 3:
            errors.append(f"{role} 必须为3:4：{path.name} 当前{width}x{height}")
        if min(width, height) <= 480:
            errors.append(f"{role} 宽高必须大于480px：{path.name}")
    if role == "detail":
        if not 750 <= width <= 1500:
            warnings.append(f"detail 宽度建议为750-1500px：{path.name} 当前{width}px；仍保留该图片")
        if height > 1500:
            warnings.append(f"detail 高度超过1500px：{path.name} 当前{height}px；仍保留该图片")
        if width * 2 < height:
            warnings.append(f"detail 宽高比小于1:2：{path.name} 当前{width}x{height}；仍保留该图片")
    if not errors and path.stat().st_size >= MAX_IMAGE_BYTES:
        try:
            prepare_upload_image(path)
        except JdoError as exc:
            errors.append(str(exc))
        else:
            warnings.append(f"上传前压缩至3MB以下：{path.name}，保留原文件与画幅")
    return errors, warnings


def multi_set_manifest_errors(manifest: dict[str, Any]) -> list[str]:
    product = manifest.get("product") or {}
    errors: list[str] = []
    if int((manifest.get("category") or {}).get("id") or 35381) == 35381 and product.get("mainImageMode") != "multi_set":
        errors.append("现代装饰画必须使用多套主图模式（mainImageMode=multi_set）")

    style_by_sku = {
        str(sku.get("skuKey") or ""): str(sku.get("styleAlias") or "")
        for sku in manifest.get("skus") or []
    }
    first_images_by_style: dict[str, set[str]] = {}
    for image in manifest.get("images") or []:
        if image.get("role") != "sku_main":
            continue
        sku_key = str(image.get("skuKey") or "")
        style_alias = style_by_sku.get(sku_key, "")
        upload = image.get("upload") or {}
        identity = str(upload.get("imgUrl") or image.get("localPath") or "").strip()
        if style_alias and identity:
            first_images_by_style.setdefault(style_alias, set()).add(identity)
    if str(product.get("mainImageMode") or "single_set") == "multi_set":
        for style_alias, identities in first_images_by_style.items():
            if len(identities) > 1:
                errors.append(
                    f"同一款式的不同尺寸必须共用同一套主图：{style_alias} 检测到{len(identities)}张不同首图"
                )
    return errors


def validate_manifest(path: Path, manifest: dict[str, Any], reference: dict[str, Any]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    manifest_category_id = int((manifest.get("category") or {}).get("id") or 0)
    reference_category_id = int((reference.get("category") or {}).get("id") or 0)
    if not manifest_category_id or manifest_category_id != reference_category_id:
        errors.append(
            f"商品类目与实时Schema不一致：商品{manifest_category_id}，参考{reference_category_id}"
        )
    product = manifest.get("product") or {}
    required_fields = {
        "productKey": "商品内部编号",
        "title": "商品标题",
        "brandId": "品牌ID",
        "sevenDayReturnCode": "无理由退货代码",
        "freightTemplateId": "运费模板ID",
    }
    freight_component = next(
        (item for item in reference.get("componentCatalog") or []
         if item.get("path") == "root" and item.get("componentCode") == "WareTransport"),
        None,
    )
    if freight_component and freight_component.get("required") is False:
        required_fields.pop("freightTemplateId")
    for field, label in required_fields.items():
        if not present(product.get(field)):
            errors.append(f"商品信息缺少：{label} ({field})")
    title = str(product.get("title") or "")
    title_units = sum(1 if character.isascii() else 2 for character in title)
    if title_units > 60:
        errors.append(f"商品标题超过京东60字符单位限制：当前{title_units}（汉字按2计算）")
    errors.extend(multi_set_manifest_errors(manifest))
    valid_brand_ids = {str(item.get("brandId")) for item in reference.get("brands", [])}
    if (
        present(product.get("brandId"))
        and str(product.get("brandId")) != "-1"
        and str(product.get("brandId")) not in valid_brand_ids
    ):
        errors.append("品牌ID不在当前店铺可选品牌列表中")
    raw_components = (reference.get("schema") or {}).get("componentList") or []

    def find_component(components: list[dict[str, Any]], component_code: str) -> dict[str, Any] | None:
        for component in components:
            if component.get("componentCode") == component_code:
                return component
            nested = find_component(component.get("childrenComponents") or [], component_code)
            if nested:
                return nested
        return None

    logistics_fields = {
        "packageLengthMm": "WareLength",
        "packageWidthMm": "WareWide",
        "packageHeightMm": "WareHeight",
        "weightKg": "WareWeight",
    }
    for field, component_code in logistics_fields.items():
        if not present(product.get(field)):
            continue
        component = find_component(raw_components, component_code) or next(
            (
                item for item in reference.get("componentCatalog") or []
                if item.get("path") == "root" and item.get("componentCode") == component_code
            ),
            {},
        )
        try:
            value = Decimal(str(product[field]))
        except (InvalidOperation, TypeError, ValueError):
            errors.append(f"{field} 不是有效数字")
            continue
        for rule in component.get("validateRule") or []:
            try:
                limit = Decimal(str(rule.get("validateRule")))
            except (InvalidOperation, TypeError, ValueError):
                continue
            if rule.get("validateType") == "maximum" and value > limit:
                errors.append(f"{field} 超过实时Schema上限{limit}")
            if rule.get("validateType") == "minimum" and value < limit:
                errors.append(f"{field} 低于实时Schema下限{limit}")
    vendor_sku_prefix = str(product.get("vendorSkuPrefix") or "GZH").strip()
    if not vendor_sku_prefix.isascii() or not vendor_sku_prefix.isalpha() or not vendor_sku_prefix.isupper():
        errors.append("商家编码前缀必须为大写英文字母")
    try:
        vendor_style_start = int(product.get("vendorStyleStart") or 10000)
        if not 0 <= vendor_style_start <= 99999:
            errors.append("商家编码款式起始号必须为0至99999的整数")
    except (TypeError, ValueError):
        errors.append("商家编码款式起始号必须为整数")

    attributes = {item.get("componentCode"): item for item in manifest.get("categoryAttributes") or []}
    required_attributes = [
        item for item in reference.get("componentCatalog") or []
        if item.get("path") == "root/CategoryGroupList" and item.get("required")
    ]
    for component in required_attributes:
        code = str(component.get("componentCode") or "")
        label = str(component.get("title") or code)
        row = attributes.get(code) or {}
        if not row.get("valueIds") and not row.get("valueLabels"):
            errors.append(f"类目属性缺少：{label} ({code})")
            continue
        valid_values = {str(option.get("value")) for option in component.get("options") or []}
        invalid_values = [str(value) for value in row.get("valueIds") or [] if valid_values and str(value) not in valid_values]
        if invalid_values:
            errors.append(f"类目属性值不在实时Schema中：{label} {invalid_values}")
    scene_values = (attributes.get("prop-product-243294") or {}).get("valueIds") or []
    if len(scene_values) > 3:
        errors.append(f"适用场景最多3项，当前{len(scene_values)}项")

    skus = manifest.get("skus") or []
    include_size_sale_attribute = bool(product.get("includeSizeSaleAttribute", True))
    sku_limit = int((reference.get("schema") or {}).get("extendMap", {}).get("skuBindThresholdNum") or 299)
    if not skus:
        errors.append("至少填写1个SKU")
    if len(skus) > sku_limit:
        errors.append(f"SKU数量超过类目上限：当前{len(skus)}，上限{sku_limit}")
    sku_keys: set[str] = set()
    vendor_skus: set[str] = set()
    combinations: set[tuple[str, ...]] = set()
    style_mapping_ids: dict[str, str] = {}
    size_mapping_ids: dict[str, str] = {}
    style_orders: dict[str, int] = {}
    size_orders: dict[str, int] = {}
    for index, sku in enumerate(skus, start=1):
        required_sku_fields = {
            "skuKey": "SKU内部编号",
            "jdPrice": "京东价",
            "stock": "库存",
            "styleAlias": "款式名称",
            "styleMappingId": "款式mappingId",
            "sizeAlias": "规格尺寸",
            "sizeMappingId": "尺寸mappingId",
        }
        if sku.get("skuAttributes") is None:
            required_sku_fields.update({
                "mountingValueId": "装裱属性ID",
                "subjectValueId": "题材属性ID",
            })
        for field, label in required_sku_fields.items():
            if not present(sku.get(field)):
                errors.append(f"SKU第{index}行缺少：{label} ({field})")
        sku_key = str(sku.get("skuKey") or "")
        if sku_key in sku_keys:
            errors.append(f"SKU内部编号重复：{sku_key}")
        sku_keys.add(sku_key)
        try:
            expected_vendor_sku = (
                f"{str(product.get('vendorSkuPrefix') or 'GZH')}"
                f"{int(product.get('vendorStyleStart') or 10000) + int(sku.get('vendorStyleOrder') or sku.get('styleOrder') or 0) - 1:05d}"
                f"{size_suffix(int(sku.get('vendorSizeOrder') or sku.get('sizeOrder') or 0))}"
            )
            vendor_sku = resolved_vendor_sku(manifest, sku)
            if not str(sku.get("vendorSku") or "").strip() and vendor_sku != expected_vendor_sku:
                errors.append(f"SKU第{index}行商家编码不符合规则：应为{expected_vendor_sku}，当前{vendor_sku}")
            if vendor_sku in vendor_skus:
                errors.append(f"商家编码重复：{vendor_sku}")
            vendor_skus.add(vendor_sku)
        except (TypeError, ValueError):
            errors.append(f"SKU第{index}行无法生成商家编码")
        style_alias = str(sku.get("styleAlias") or "")
        size_alias = str(sku.get("sizeAlias") or "")
        try:
            style_orders[style_alias] = int(sku.get("styleOrder") or 0)
            size_orders[size_alias] = int(sku.get("sizeOrder") or 0)
        except (TypeError, ValueError):
            errors.append(f"SKU第{index}行款式或尺寸顺序不是整数")
        combination = (
            (style_alias, size_alias)
            if include_size_sale_attribute
            else (style_alias,)
        )
        if combination in combinations:
            rendered_combination = " / ".join(combination)
            errors.append(f"销售属性组合重复：{rendered_combination}")
        combinations.add(combination)
        if weighted_text_length(style_alias) > 50 or weighted_text_length(size_alias) > 50:
            errors.append(f"SKU第{index}行销售属性别名超过50字符")
        for alias, mapping_id, known, label in (
            (style_alias, str(sku.get("styleMappingId") or ""), style_mapping_ids, "款式"),
            (size_alias, str(sku.get("sizeMappingId") or ""), size_mapping_ids, "尺寸"),
        ):
            if alias in known and known[alias] != mapping_id:
                errors.append(f"同一{label}使用了不同mappingId：{alias}")
            known[alias] = mapping_id
        try:
            if float(sku.get("jdPrice")) <= 0:
                errors.append(f"SKU第{index}行京东价必须大于0")
            stock = float(sku.get("stock"))
            if stock < 0 or not stock.is_integer():
                errors.append(f"SKU第{index}行库存必须为非负整数")
        except (TypeError, ValueError):
            errors.append(f"SKU第{index}行价格或库存不是有效数字")
        if manifest.get("source"):
            try:
                pricing = (manifest.get("source") or {}).get("pricing") or {}
                multiplier = Decimal(str(pricing.get("targetArrivalMultiplier") or "1"))
                below = Decimal(str(pricing.get("belowCompetitor", "0.10")))
                national_rate = Decimal(str(pricing.get("nationalSubsidyRate", "0.15")))
                activity_rate = Decimal(str(pricing.get("activityDiscountRate", "0.15")))
                coupon = Decimal(str(pricing.get("coupon", "0")))
                source_price = Decimal(str(sku["sourcePrice"]))
                actual_jd_price = Decimal(str(sku["jdPrice"]))
                target_arrival = (source_price * multiplier - below).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if component_mode(pricing):
                    price_audit = component_source_audit(source_price, actual_jd_price, pricing)
                    expected_jd_price = Decimal(price_audit["expectedJdPrice"])
                    expected_arrival = Decimal(price_audit["arrivalPrice"])
                    target_arrival = Decimal(price_audit["expectedArrivalPrice"])
                else:
                    expected_jd_price = (
                        (target_arrival + coupon)
                        / ((Decimal("1") - national_rate) * (Decimal("1") - activity_rate))
                    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    expected_arrival = (
                        actual_jd_price
                        * (Decimal("1") - national_rate)
                        * (Decimal("1") - activity_rate)
                        - coupon
                    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if actual_jd_price != expected_jd_price:
                    errors.append(
                        f"SKU第{index}行京东价计算不一致：应为{expected_jd_price}，当前{actual_jd_price}"
                    )
                if expected_arrival != target_arrival:
                    errors.append(
                        f"SKU第{index}行预计到手价不等于定价策略目标："
                        f"预计{expected_arrival}，目标{target_arrival}"
                    )
            except (KeyError, InvalidOperation, TypeError, ValueError):
                errors.append(f"SKU第{index}行缺少有效同行售价，禁止自动上架")
    if product.get("vendorSkuPrefix") or any(str(sku.get("vendorSku") or "").strip() for sku in skus):
        expected_style_orders = set(range(1, len(style_orders) + 1))
        if set(style_orders.values()) != expected_style_orders:
            errors.append("款式顺序必须从1开始连续递增，才能生成10000、10001……商家编码")
        try:
            sorted_sizes = sorted(size_orders, key=size_dimensions)
            expected_size_orders = {alias: index for index, alias in enumerate(sorted_sizes, start=1)}
            for alias, expected_order in expected_size_orders.items():
                if size_orders.get(alias) != expected_order:
                    errors.append(f"尺寸顺序不符合从小到大规则：{alias}应为{expected_order}")
        except ValueError:
            expected_orders = set(range(1, len(size_orders) + 1))
            if set(size_orders.values()) != expected_orders:
                errors.append("非物理尺寸规格顺序必须从1开始连续递增")
    images = manifest.get("images") or []
    roles = {item.get("role") for item in images}
    for role in ("spu_main", "sku_main"):
        if role not in roles:
            errors.append(f"缺少 role={role} 的图片")
    if sum(item.get("role") == "spu_main" for item in images) > 10:
        errors.append("SPU主图最多10张")
    if sum(item.get("role") == "detail" for item in images) > 50:
        errors.append("详情图最多50张")
    sku_image_keys = {str(item.get("skuKey") or "") for item in images if item.get("role") == "sku_main"}
    shared_sku_image_count = sum(
        item.get("role") == "spu_main" and int(item.get("order") or 0) > 1
        for item in images
    )
    for sku_key in sku_keys:
        if sku_key not in sku_image_keys:
            errors.append(f"SKU缺少方图：{sku_key}")
        sku_specific_count = sum(
            item.get("role") == "sku_main" and str(item.get("skuKey") or "") == sku_key
            for item in images
        )
        if sku_specific_count != 1:
            errors.append(f"每个SKU必须恰好有1张专属首图：{sku_key} 当前{sku_specific_count}张")
        if sku_specific_count + shared_sku_image_count > 10:
            errors.append(
                f"SKU方图超过10张：{sku_key} 专属图{sku_specific_count}张，公共图{shared_sku_image_count}张"
            )
    image_keys: set[str] = set()
    valid_media_ids = {
        str(item.get("categoryId")) for item in reference.get("media", {}).get("categories", [])
    }
    for index, item in enumerate(images, start=1):
        image_key = str(item.get("imageKey") or "")
        if image_key in image_keys:
            errors.append(f"图片编号重复：{image_key}")
        image_keys.add(image_key)
        local_path = str(item.get("localPath") or "").strip()
        if not local_path:
            errors.append(f"图片第{index}行缺少localPath")
            continue
        category_id = item.get("mediaCategoryId") or reference["media"]["defaultCategoryId"]
        if str(category_id) not in valid_media_ids:
            errors.append(f"图片第{index}行素材分类ID无效：{category_id}")
        image_errors, image_warnings = validate_image(item, resolve_path(path, local_path))
        errors += image_errors
        warnings += image_warnings
    video = manifest.get("video") or {}
    video_local_path = str(video.get("localPath") or "").strip()
    if video_local_path:
        resolved_video = resolve_path(path, video_local_path)
        if not resolved_video.is_file():
            errors.append(f"源商品存在视频，但本地视频文件缺失：{resolved_video}")
        else:
            warnings.append(
                f"主图视频已下载归档；商品发布后由素材接口自动上传、转码并逐SKU绑定：{resolved_video}"
            )
    try:
        from detail_pages import listing_detail_errors
        errors.extend(listing_detail_errors(images, product))
    except ImportError:  # synced standalone copies without the detail module keep legacy behaviour
        pass
    if any(item.get("role") == "detail" for item in images):
        warnings.append("详情图按输入清单全部保留；脚本不因图片中的价格、榜单或宣传文字自动剔除图片")
    return errors, warnings


def property_item(key: str, value: Any) -> dict[str, Any]:
    return {"key": key, "value": value}


def sale_attribute_components(
    sku: dict[str, Any], include_size: bool, definitions: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    definitions = definitions or {
        "style": {"componentCode": "sale-prop-1001080021", "attrName": "颜色"},
        "size": {"componentCode": "sale-prop-1001080022", "attrName": "尺寸"},
    }
    style_definition = definitions.get("style")
    if not style_definition:
        return []
    style_properties = [
        property_item("attrValueAlias", f"[{sku['styleAlias']}]") ,
        property_item("attrName", style_definition.get("attrName") or "颜色"),
        property_item("mappingId", str(sku["styleMappingId"])),
        property_item("index", "1"),
        property_item("attrValuesSeqNo", int(sku["styleOrder"])),
    ]
    style_value = style_definition.get("valueId")
    if style_definition.get("useAliasAsValue"):
        style_value = sku["styleAlias"]
    if style_value:
        style_properties.insert(0, property_item("saleAttrValues", f"[{style_value}]"))
    if sku.get("styleTemplateSkuProps"):
        # structured sale attribute: the platform validates the alias against these template inputs
        style_properties.append(property_item(
            "templateSkuProps", json.dumps(sku["styleTemplateSkuProps"], ensure_ascii=False, separators=(",", ":"))))
    components = [{
        "componentCode": style_definition["componentCode"],
        "properties": style_properties,
    }]
    size_definition = definitions.get("size")
    if include_size and size_definition:
        size_properties = [
            property_item("attrValueAlias", f"[{sku['sizeAlias']}]") ,
            property_item("attrName", size_definition.get("attrName") or "尺寸"),
            property_item("mappingId", str(sku["sizeMappingId"])),
            property_item("index", "2"),
            property_item("attrValuesSeqNo", int(sku["sizeOrder"])),
        ]
        size_value = size_definition.get("valueId")
        if size_definition.get("useAliasAsValue"):
            size_value = sku["sizeAlias"]
        if size_value:
            size_properties.insert(0, property_item("saleAttrValues", f"[{size_value}]"))
        if sku.get("sizeTemplateSkuProps"):
            size_properties.append(property_item(
                "templateSkuProps", json.dumps(sku["sizeTemplateSkuProps"], ensure_ascii=False, separators=(",", ":"))))
        components.append({
            "componentCode": size_definition["componentCode"],
            "properties": size_properties,
        })
    return components


def uploaded_image_url(item: dict[str, Any]) -> str:
    value = str((item.get("upload") or {}).get("imgUrl") or "").strip()
    if not value:
        raise JdoError(f"图片尚未上传：{item.get('imageKey')}")
    return value


def detail_image_url(value: str) -> str:
    if value.startswith("http://") or value.startswith("https://"):
        return value
    if value.startswith("//"):
        return "https:" + value
    return "https://img10.360buyimg.com/imgzone/" + value.lstrip("/")


def ordered_images(images: list[dict[str, Any]], role: str) -> list[dict[str, Any]]:
    return sorted(
        (item for item in images if item.get("role") == role),
        key=lambda item: int(item.get("order") or 0),
    )


def sku_gallery_images(
    sku_key: str,
    sku_images: dict[str, list[dict[str, Any]]],
    shared_images: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    specific_images = sku_images.get(sku_key, [])
    if len(specific_images) != 1:
        raise JdoError(f"每个SKU必须恰好有1张专属首图：{sku_key} 当前{len(specific_images)}张")
    result = [*specific_images, *shared_images]
    if len(result) > 10:
        raise JdoError(f"SKU方图最多10张：{sku_key} 当前{len(result)}张")
    return result


def build_publish_schema(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    image_mode_errors = multi_set_manifest_errors(manifest)
    if image_mode_errors:
        raise JdoError("；".join(image_mode_errors))
    product = manifest["product"]
    include_size_sale_attribute = bool(product.get("includeSizeSaleAttribute", True))
    sale_attribute_definitions = product.get("saleAttributeComponents") or None
    images = manifest.get("images") or []
    spu_images = ordered_images(images, "spu_main")
    detail_images = ordered_images(images, "detail")
    shared_sku_images = [item for item in spu_images if int(item.get("order") or 0) > 1]
    sku_images: dict[str, list[dict[str, Any]]] = {}
    for item in images:
        if item.get("role") != "sku_main":
            continue
        sku_images.setdefault(str(item.get("skuKey")), []).append(item)
    for sku_key in sku_images:
        sku_images[sku_key].sort(key=lambda item: int(item.get("order") or 0))

    components: list[dict[str, Any]] = [
        {"componentCode": "WareTitle", "value": product["title"]},
        {"componentCode": "WareBrand", "value": int(product["brandId"])},
        {
            "componentCode": "WareSkuImg",
            "value": [
                {
                    "componentCode": "img",
                    "properties": [
                        property_item("imgRefId", "0000000000"),
                        property_item("colorId", "0000000000"),
                        property_item("orderSort", str(index)),
                        property_item("imgUrl", uploaded_image_url(item)),
                    ],
                }
                for index, item in enumerate(spu_images, start=1)
            ],
        },
    ]
    if str(product.get("itemNumber") or "").strip():
        components.append({"componentCode": "WareItemnum", "value": str(product["itemNumber"]).strip()})
    for field, component_code in (
        ("packageLengthMm", "WareLength"),
        ("packageWidthMm", "WareWide"),
        ("packageHeightMm", "WareHeight"),
        ("weightKg", "WareWeight"),
    ):
        if present(product.get(field)):
            components.append({"componentCode": component_code, "value": str(product[field])})
    if detail_images:
        detail_html = "".join(
            f"<p><img style='max-width:790px;' src='{detail_image_url(uploaded_image_url(item))}'/></p>"
            for item in detail_images
        )
        editor_entries = [{
            "componentCode": "detail",
            "properties": [
                property_item("desc", detail_html),
                property_item("zhuangBaUseFlag", "0"),
                property_item("userAgent", "pc"),
            ],
        }]
        if product.get("detailMobile") is not False:
            # Mobile detail mirrors the PC image order so both channels read back identically.
            mobile_html = "".join(
                f"<p><img style='max-width:100%;' src='{detail_image_url(uploaded_image_url(item))}'/></p>"
                for item in detail_images
            )
            editor_entries.append({
                "componentCode": "detail",
                "properties": [
                    property_item("desc", mobile_html),
                    property_item("zhuangBaUseFlag", "0"),
                    property_item("userAgent", "mobile"),
                ],
            })
        components.append({"componentCode": "WareEditor", "value": editor_entries})
    components.append({"componentCode": "WareSevenDayReturn", "value": product["sevenDayReturnCode"]})

    category_values = []
    for item in manifest.get("categoryAttributes") or []:
        properties = [property_item("attrValues", ",".join(str(value) for value in item.get("valueIds") or []))]
        if item.get("percentage"):
            properties.append(property_item("expands", ",".join(item["percentage"])))
        if item.get("unit"):
            properties.append(property_item("units", ",".join(item["unit"])))
        category_values.append({"componentCode": item["componentCode"], "properties": properties})
    components.append({"componentCode": "CategoryGroupList", "value": category_values})
    if present(product.get("freightTemplateId")):
        components.append({"componentCode": "WareTransport", "value": str(product["freightTemplateId"])})

    sku_values = []
    for sku in manifest.get("skus") or []:
        style_mapping_id = str(sku["styleMappingId"])
        gallery_images = sku_gallery_images(str(sku["skuKey"]), sku_images, shared_sku_images)
        sku_components = [
            {"componentCode": "SkuJdprice", "value": str(sku["jdPrice"])},
            {"componentCode": "SkuStockNum", "value": int(sku["stock"])},
            {"componentCode": "SkuVendorSku", "value": resolved_vendor_sku(manifest, sku)},
        ]
        sku_attributes = sku.get("skuAttributes")
        if sku_attributes is None:
            sku_attributes = [
                {"componentCode": "prop-sku-243118", "valueId": sku["mountingValueId"]},
                {"componentCode": "prop-sku-243053", "valueId": sku["subjectValueId"]},
            ]
        if sku_attributes:
            sku_components.append({
                "componentCode": "SkuAttr",
                "value": [
                    {
                        "componentCode": item["componentCode"],
                        "properties": [property_item("attrValues", f"[{item['valueId']}]")],
                    }
                    for item in sku_attributes
                ],
            })
        sku_components.extend([
            {"componentCode": "SkuEnableStatus", "value": "1" if sku.get("enabled") else "2"},
            {
                "componentCode": "SkuMainImage",
                "value": [
                    {
                        "componentCode": "img",
                        "properties": [
                            property_item("imgUrl", uploaded_image_url(image)),
                            property_item("isGgt", 1 if index == 1 else 0),
                            property_item("isPrimary", 1 if index == 1 else 0),
                            property_item("imgRefId", style_mapping_id),
                            property_item("colorId", style_mapping_id),
                            property_item("orderSort", index),
                        ],
                    }
                    for index, image in enumerate(gallery_images, start=1)
                ],
            },
        ])
        sale_components = sale_attribute_components(
            sku, include_size_sale_attribute, sale_attribute_definitions,
        )
        if sale_components:
            sku_components.append({"componentCode": "VenderCategoryValue", "value": sale_components})
        sku_values.append({
            "componentCode": "SKU",
            "value": sku_components,
        })
    components.append({"componentCode": "SKUS", "value": sku_values})
    return components


def write_publish_payloads(input_path: Path, output_dir: Path) -> dict[str, Any]:
    manifest = load_json(input_path)
    schema_components = build_publish_schema(manifest)
    schema_text = json.dumps(schema_components, ensure_ascii=False, separators=(",", ":"))
    category_id = int(manifest["category"]["id"])
    product = manifest["product"]
    image_urls = sorted({uploaded_image_url(item) for item in manifest.get("images") or []})
    validation_body = {
        "scene": "pop",
        "schema": schema_text,
        "productApplyDTO": {
            "brandId": int(product["brandId"]),
            "categoryDTO": {"lastCategoryId": category_id},
        },
    }
    publish_body = {
        "scene": "pop",
        "schema": schema_text,
        "productApplyDTO": {
            "categoryDTO": {"lastCategoryId": category_id},
            "saveActionType": 1,
        },
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "schema": output_dir / "schema.json",
        "validation": output_dir / "validation-body.json",
        "publish": output_dir / "publish-body.json",
    }
    paths["schema"].write_text(json.dumps(schema_components, ensure_ascii=False, indent=2), encoding="utf-8")
    paths["validation"].write_text(json.dumps(validation_body, ensure_ascii=False), encoding="utf-8")
    paths["publish"].write_text(json.dumps(publish_body, ensure_ascii=False), encoding="utf-8")
    return {
        "skuCount": len(manifest.get("skus") or []),
        "uniqueImageCount": len(image_urls),
        "schemaBytes": len(schema_text.encode("utf-8")),
        "paths": {key: str(value) for key, value in paths.items()},
    }


def safe_upload_image_name(name: str) -> str:
    if weighted_text_length(name) <= 64:
        return name
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]
    return f"image-{digest}{Path(name).suffix.lower()}"


def prepare_upload_image(path: Path) -> tuple[str, bytes]:
    """Bound uploaded bytes without changing source files, geometry, or transparency."""
    if path.stat().st_size < MAX_IMAGE_BYTES:
        source = path.read_bytes()
        if len(source) < MAX_IMAGE_BYTES:
            return path.name, source
    try:
        with Image.open(path) as source_image:
            if source_image.format not in IMAGE_FORMATS or getattr(source_image, "is_animated", False):
                raise JdoError(f"超过3MB的图片格式无法安全压缩：{path.name}")
            source_image.load()
            if "A" in source_image.getbands() or "transparency" in source_image.info:
                target = io.BytesIO()
                source_image.convert("RGBA").save(target, format="PNG", optimize=True)
                if target.tell() < MAX_IMAGE_BYTES:
                    return path.with_suffix(".png").name, target.getvalue()
            else:
                image = source_image.convert("RGB")
                orientation = source_image.getexif().get(274, 1)
                if orientation != 1:
                    image.getexif()[274] = orientation
                metadata = {"exif": image.getexif()} if orientation != 1 else {}
                for quality in (90, 82, 74, 66, 58, 50, 42):
                    target = io.BytesIO()
                    image.save(target, format="JPEG", quality=quality, optimize=True, **metadata)
                    if target.tell() < MAX_IMAGE_BYTES:
                        return path.with_suffix(".jpg").name, target.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise JdoError(f"无法安全读取并压缩图片：{path.name}") from exc
    raise JdoError(f"保留画幅和透明通道后仍超过3MB：{path.name}")


def upload(zone_id: str, category_id: int, path: Path) -> dict[str, Any]:
    remote_name, image_bytes = prepare_upload_image(path)
    body = {
        "imgBase64": base64.b64encode(image_bytes).decode("ascii"),
        "zoneImageDTO": {"imgName": safe_upload_image_name(remote_name), "categoryId": category_id},
    }
    body_path = JDO_RUNTIME.parent / f"upload-{uuid.uuid4().hex}.json"
    body_path.parent.mkdir(parents=True, exist_ok=True)
    body_path.write_text(json.dumps(body, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    try:
        reply = run_jdo_large(
            url="/rest/sp-product/v0/media-zones/{zoneId}/images",
            method="POST",
            body_path=body_path,
            params={"zoneId": zone_id},
            skill_id="jdo-product-material",
            yes=True,
        )
        data = reply.get("data") if isinstance(reply, dict) else None
        for part in (reply, data):
            if (not isinstance(part, dict) or part.get("success", True) is not True
                    or part.get("ok", True) is not True or part.get("complete", True) is not True
                    or part.get("errorList") or part.get("partial") or part.get("truncated")):
                raise JdoError("图片上传回执不完整，先回查原上传记录。")
        return data
    finally:
        body_path.unlink(missing_ok=True)


def command_refresh(args: argparse.Namespace) -> int:
    result = refresh_reference(args.output, args.category_id, args.category_name, args.brand_category_id,
                               terms=getattr(args, 'term', ()))
    print(json.dumps({
        "ok": True,
        "output": str(args.output or reference_output(result["category"]["id"])),
        "brandCount": len(result["brands"]),
        "requiredComponentCount": sum(item["required"] for item in result["componentCatalog"]),
        "brandlessAvailable": brandless_option(result["schema"]),
        "defaultMediaCategory": {
            "id": result["media"]["defaultCategoryId"],
            "name": result["media"]["defaultCategoryName"],
        },
        "warnings": result["warnings"],
    }, ensure_ascii=False, indent=2))
    return 0


def command_preflight(args: argparse.Namespace) -> int:
    errors, warnings = validate_manifest(args.input, load_json(args.input), load_json(args.reference))
    print(json.dumps({
        "ok": not errors,
        "errorCount": len(errors),
        "warningCount": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }, ensure_ascii=False, indent=2))
    return 0 if not errors else 2


def command_upload(args: argparse.Namespace) -> int:
    manifest = load_json(args.input)
    reference = load_json(args.reference)
    errors, warnings = validate_manifest(args.input, manifest, reference)
    if errors:
        print(json.dumps({"ok": False, "stage": "preflight", "errors": errors}, ensure_ascii=False, indent=2))
        return 2
    if args.confirm != "UPLOAD_TO_JD":
        raise JdoError("真实上传必须传 --confirm UPLOAD_TO_JD")

    output = args.output or ROOT / "outputs" / "image-uploads" / datetime.now().strftime("%Y%m%d-%H%M%S") / "listing.uploaded.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    result = deepcopy(manifest)
    existing = load_json(output) if output.exists() else None
    if existing and [item.get("imageKey") for item in existing.get("images") or []] != [
        item.get("imageKey") for item in manifest.get("images") or []
    ]:
        raise JdoError("断点文件与当前图片清单不一致，请更换 --output 路径")
    if existing:
        existing_uploads = {
            item.get("imageKey"): item.get("upload")
            for item in existing.get("images") or []
            if (item.get("upload") or {}).get("imgUrl")
        }
        for item in result.get("images") or []:
            if item.get("imageKey") in existing_uploads:
                item["upload"] = existing_uploads[item["imageKey"]]
    cache: dict[str, dict[str, Any]] = {}
    for item in result.get("images") or []:
        if (item.get("upload") or {}).get("imgUrl"):
            image_path = resolve_path(args.input, item["localPath"])
            cache[hashlib.sha256(image_path.read_bytes()).hexdigest()] = item["upload"]
    uploaded_count = 0
    for item in result.get("images") or []:
        if (item.get("upload") or {}).get("imgUrl"):
            continue
        image_path = resolve_path(args.input, item["localPath"])
        digest = hashlib.sha256(image_path.read_bytes()).hexdigest()
        if digest not in cache:
            category_id = int(item.get("mediaCategoryId") or reference["media"]["defaultCategoryId"])
            cache[digest] = upload(reference["media"]["zoneId"], category_id, image_path)
            uploaded_count += 1
            print(json.dumps({
                "stage": "upload",
                "uploadedFiles": uploaded_count,
                "file": image_path.name,
            }, ensure_ascii=False), flush=True)
        data = cache[digest]
        item["upload"] = {
            "status": "uploaded",
            "imgId": data.get("imgId"),
            "imgUrl": data.get("imgUrl"),
            "width": data.get("imgWidth"),
            "height": data.get("imgHeight"),
            "size": data.get("imgSize"),
            "uploadedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "ok": True,
        "uploadedFiles": uploaded_count,
        "warningCount": len(warnings),
        "warnings": warnings,
        "output": str(output),
    }, ensure_ascii=False, indent=2))
    return 0


def command_build_payload(args: argparse.Namespace) -> int:
    result = write_publish_payloads(args.input, args.output_dir)
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    return 0


def command_validate_jd(args: argparse.Namespace) -> int:
    response = run_jdo_large(
        url="/rest/sp-product/v0/product-schemas/validations",
        method="POST",
        body_path=args.body,
        skill_id="jdo-product-publish",
        yes=True,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
    results = (response.get("data") or {}).get("wareKeeperDetectResultList") or []
    strong = [item for item in results if int(item.get("detectResult") or 0) == 1]
    print(json.dumps({
        "ok": not strong,
        "strongViolationCount": len(strong),
        "violationCount": len(results),
        "violations": results,
        "output": str(args.output),
    }, ensure_ascii=False, indent=2))
    return 0 if not strong else 2


def submit_product_once(body: Path, output: Path, *, confirm_sku_rebuild: str = "",
                        checked_request: str | None = None) -> dict[str, Any]:
    """Reuse matrix publishing's persisted unknown-write guard for direct entrances."""
    import matrix_listing as matrix
    state_path = Path(body).with_name(Path(body).stem + ".submit-state.json")
    matrix.publish_guard(load_json(state_path) if state_path.exists() else {})
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    body_bytes = Path(body).read_bytes()
    if checked_request is not None and body_bytes != checked_request.encode("utf-8"):
        raise JdoError("整版编辑请求内容已变化，请重新核对并确认")
    payload = json.loads(body_bytes)
    payload_sha=hashlib.sha256(body_bytes).hexdigest()
    def mark_submitting():
        matrix.save_json_atomic(state_path, {"stage":"SUBMITTING","payloadSha256":payload_sha})

    request_source = {"body_path": body}
    if (payload.get("productApplyDTO") or {}).get("productId"):
        request_source["before_full_edit_submit"] = mark_submitting
        if checked_request is not None:
            request_source.pop("body_path")
            request_source.update(body_text=checked_request, confirm_sku_rebuild=confirm_sku_rebuild)
    else:
        mark_submitting()
    response = run_jdo_large(url="/rest/sp-product/v0/product-applies", method="POST",
                             skill_id="jdo-product-publish", yes=True, **request_source)
    matrix.save_json_atomic(output, response)
    data = response.get("data") or {}
    matrix.save_json_atomic(state_path, {
        "stage": "PUBLISHED" if data.get("productId") else "SUBMITTING",
        "productId": data.get("productId"), "applyId": data.get("applyId"), "payloadSha256":payload_sha,
    })
    return response


def check_write_brand(category_id, brand_id, *, brand_name=None):
    from listing_eligibility_entry import check_write_brand as verify
    return verify(get, require_verified_jdo_store(), recheck_verified_jdo_store, category_id, brand_id,
                  brand_name=brand_name)


def check_publish_body(payload):
    dto = payload.get('productApplyDTO') or {}
    components = payload.get('schema', [])
    if isinstance(components, str):
        components = json.loads(components)
    brands = [row.get('value') for row in components if isinstance(row, dict) and row.get('componentCode') == 'WareBrand']
    if len(brands) != 1 or dto.get('brandId') is not None and str(dto['brandId']) != str(brands[0]):
        raise JdoError('提交体须包含唯一且一致的实际品牌。')
    return check_write_brand((dto.get('categoryDTO') or {}).get('lastCategoryId'), brands[0])


def command_publish(args: argparse.Namespace) -> int:
    if args.confirm != "PUBLISH_TO_JD":
        raise JdoError("真实发品必须传 --confirm PUBLISH_TO_JD")
    import matrix_listing as matrix
    marker = args.body.with_name(args.body.stem + ".submit-state.json")
    matrix.publish_guard(load_json(marker) if marker.is_file() else {})
    payload = load_json(args.body)
    if (payload.get("productApplyDTO") or {}).get("productId"):
        raise JdoError("已有商品整版编辑请用 edit-product")
    check_publish_body(payload)
    response = submit_product_once(args.body, args.output)
    print(json.dumps({"ok": True, "data": response.get("data"), "output": str(args.output)}, ensure_ascii=False, indent=2))
    return 0


def command_edit_product(args: argparse.Namespace) -> int:
    if args.confirm != "EDIT_EXISTING_PRODUCT":
        raise JdoError("整版编辑已有商品必须传 --confirm EDIT_EXISTING_PRODUCT")
    request_text = args.body.read_bytes().decode("utf-8")
    body = json.loads(request_text)
    product_apply = body.get("productApplyDTO") or {}
    if int(product_apply.get("productId") or 0) != args.product_id:
        raise JdoError("编辑请求中的productId与命令参数不一致")
    if int(product_apply.get("saveActionType") or 0) != 0:
        raise JdoError("整版编辑必须使用saveActionType=0保持商品状态不变")
    confirm_sku_rebuild = getattr(args, "confirm_sku_rebuild", "")
    sku_rows = validate_full_edit_schema(body, request_text, confirm_sku_rebuild=confirm_sku_rebuild)
    # Keep externally supplied requests bound to the bytes checked by this command.
    external = bool(getattr(args, "profile", None))
    response = submit_product_once(args.body, args.output, confirm_sku_rebuild=confirm_sku_rebuild,
                                   checked_request=request_text if external else None)
    print(json.dumps({
        "ok": True,
        "productId": args.product_id,
        "skuCount": len(sku_rows),
        "data": response.get("data"),
        "output": str(args.output),
    }, ensure_ascii=False, indent=2))
    return 0


def sale_aliases(item: dict[str, Any]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for attribute in item.get("saleAttrs") or item.get("saleAttributeDTOList") or []:
        value = attribute.get("attrValueAlias")
        if value is None:
            values = attribute.get("attrbuteValueAlias") or attribute.get("attributeValueAlias") or []
            value = values[0] if values else ""
        aliases[str(attribute.get("attrId") or attribute.get("attributeId"))] = str(value)
    return aliases


def normalized_sale_alias(value: str) -> str:
    return value.replace("[", "").replace("]", "")


def query_sku_stocks(sku_ids: list[int]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for start in range(0, len(sku_ids), 20):
        rows.extend(get(
            "jdo-product-status",
            "/rest/sp-product/v0/sku-stocks",
            {"skuIdList": sku_ids[start:start + 20], "venderScene": 1},
        ).get("data") or [])
    return rows


def style_sale_attribute_id(manifest: dict[str, Any]) -> str:
    component_code = str(
        ((((manifest.get("product") or {}).get("saleAttributeComponents") or {}).get("style") or {}).get("componentCode"))
        or "sale-prop-1001080021"
    )
    match = re.fullmatch(r"sale-prop-(\d+)", component_code)
    if not match:
        raise JdoError(f"款式销售属性组件编码无效：{component_code}")
    return match.group(1)


def online_style_color_ids(detail: dict[str, Any], style_attribute_id: str = "1001080021") -> dict[str, str]:
    result: dict[str, str] = {}
    for sku in detail.get("skuList") or []:
        for attribute in sku.get("saleAttrs") or []:
            if str(attribute.get("attrId")) != style_attribute_id:
                continue
            alias = normalized_sale_alias(str(attribute.get("attrValueAlias") or ""))
            color_id = str(attribute.get("attrValues") or attribute.get("mappingId") or "")
            if not alias or not color_id:
                continue
            if alias in result and result[alias] != color_id:
                raise JdoError(f"线上同一款式对应多个颜色ID：{alias}")
            result[alias] = color_id
    return result


def build_shared_image_update_payload(
    manifest: dict[str, Any], detail: dict[str, Any], product_id: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    shared_images = [
        item
        for item in ordered_images(manifest.get("images") or [], "spu_main")
        if int(item.get("order") or 0) > 1
    ]
    if not shared_images:
        raise JdoError("没有可追加到SKU的公共主图（需要SPU主图第2张及以后）")
    if len(shared_images) > 9:
        raise JdoError(f"公共主图最多9张，当前{len(shared_images)}张")

    style_rows: dict[str, dict[str, Any]] = {}
    for sku in manifest.get("skus") or []:
        alias = normalized_sale_alias(str(sku.get("styleAlias") or ""))
        current = style_rows.get(alias)
        if current is None or int(sku.get("styleOrder") or 0) < int(current.get("styleOrder") or 0):
            style_rows[alias] = sku
    online_ids = online_style_color_ids(detail, style_sale_attribute_id(manifest))
    missing_styles = sorted(set(style_rows) - set(online_ids))
    if missing_styles:
        raise JdoError(f"线上找不到{len(missing_styles)}个款式颜色ID：{missing_styles[:5]}")
    online_groups = {
        str(group.get("uuid")): group.get("imageInfoList") or []
        for group in (detail.get("material") or {}).get("mainImages") or []
    }

    patch_operations: list[dict[str, Any]] = []
    position_update_count = 0
    for alias, sku in sorted(style_rows.items(), key=lambda item: int(item[1].get("styleOrder") or 0)):
        color_id = online_ids[alias]
        current_images = sorted(
            online_groups.get(color_id) or [],
            key=lambda item: int(item.get("orderSort") or 0),
        )
        if not current_images or not current_images[0].get("imgUrl"):
            raise JdoError(f"线上款式缺少可保留的专属首图：{alias} ({color_id})")
        gallery = [(1, str(current_images[0]["imgUrl"]))]
        gallery.extend(
            (order_sort, uploaded_image_url(image))
            for order_sort, image in enumerate(shared_images, start=2)
        )
        image_values: list[dict[str, Any]] = []
        for order_sort, image_url in gallery:
            image_values.append({
                "componentCode": "img",
                "inputType": "multiText",
                "properties": [
                    property_item("colorId", color_id),
                    property_item("imgUrl", image_url),
                    property_item("imgRefId", color_id),
                    property_item("orderSort", str(order_sort)),
                ],
            })
        position_update_count += len(image_values)
        component = {
            "componentCode": "WareSkuImg",
            "inputType": "multiText",
            "value": image_values,
        }
        patch_operations.append({
            "path": "product",
            "value": json.dumps(component, ensure_ascii=False, separators=(",", ":")),
        })
    body = {
        "applyId": str(product_id),
        "opType": 3,
        "scene": "pop",
        "productInfo": {
            "productId": product_id,
            "categoryDetail": {"lastCategoryId": int(manifest["category"]["id"])},
        },
        "productApplyDTO": {"id": str(product_id)},
        "patchOperationList": patch_operations,
    }
    return body, {
        "styleCount": len(style_rows),
        "sharedImageCount": len(shared_images),
        "patchOperationCount": len(patch_operations),
        "positionUpdateCount": position_update_count,
        "targetPositions": list(range(1, len(shared_images) + 2)),
        "preservesCurrentFirstImage": True,
    }


def command_build_shared_image_update(args: argparse.Namespace) -> int:
    manifest = load_json(args.input)
    detail = get(
        "jdo-product-update",
        "/rest/sp-product/v0/products/{productId}",
        {"productId": args.product_id, "scene": "pop"},
    ).get("data") or {}
    body, summary = build_shared_image_update_payload(manifest, detail, args.product_id)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"ok": True, **summary, "output": str(args.output)}, ensure_ascii=False, indent=2))
    return 0


def command_apply_product_update(args: argparse.Namespace) -> int:
    if args.confirm != "UPDATE_PRODUCT_IMAGES":
        raise JdoError("真实修改商品图片必须传 --confirm UPDATE_PRODUCT_IMAGES")
    response = run_jdo_large(
        url="/rest/sp-product/v0/product-applies/{applyId}",
        method="PATCH",
        body_path=args.body,
        params={"applyId": str(args.product_id)},
        skill_id="jdo-product-update",
        yes=True,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "data": response.get("data"), "output": str(args.output)}, ensure_ascii=False, indent=2))
    return 0


def shared_image_audit(manifest: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
    shared_items = [
        item
        for item in ordered_images(manifest.get("images") or [], "spu_main")
        if int(item.get("order") or 0) > 1
    ]
    compare_urls = all(str((item.get("upload") or {}).get("imgUrl") or "").strip() for item in shared_items)
    expected_urls = [uploaded_image_url(item) for item in shared_items] if compare_urls else []
    style_aliases = {
        normalized_sale_alias(str(sku.get("styleAlias") or ""))
        for sku in manifest.get("skus") or []
    }
    online_ids = online_style_color_ids(detail, style_sale_attribute_id(manifest))
    groups = {
        str(group.get("uuid")): group.get("imageInfoList") or []
        for group in (detail.get("material") or {}).get("mainImages") or []
    }
    errors: list[str] = []
    mismatches: list[dict[str, Any]] = []
    image_count_distribution: Counter[int] = Counter()
    for alias in sorted(style_aliases):
        color_id = online_ids.get(alias)
        if not color_id:
            errors.append(f"线上缺少款式颜色ID：{alias}")
            continue
        images = groups.get(color_id)
        if images is None:
            errors.append(f"线上缺少款式图片组：{alias} ({color_id})")
            continue
        image_count_distribution[len(images)] += 1
        positions = {int(image.get("orderSort") or 0): str(image.get("imgUrl") or "") for image in images}
        for position in range(2, len(shared_items) + 2):
            actual_url = positions.get(position)
            if not actual_url:
                mismatches.append({
                    "style": alias,
                    "position": position,
                    "expected": expected_urls[position - 2] if compare_urls else "存在公共主图",
                    "actual": actual_url,
                })
            elif compare_urls and actual_url != expected_urls[position - 2]:
                mismatches.append({
                    "style": alias,
                    "position": position,
                    "expected": expected_urls[position - 2],
                    "actual": actual_url,
                })
        if 1 not in positions:
            errors.append(f"款式缺少专属首图：{alias}")
        # 2026-10-09: after the full edit (rep@1 + shared@2..N per style), the
        # platform appends one trailing slot whose imgUrl duplicates the first
        # image (verified on 100165442873 and anchor 10036254103035: submitted
        # 5 -> online 6, submitted 9 -> online 10). Accept that server-filled
        # tail; any other extra or missing image is still an error.
        server_filled_tail = False
        if len(images) == len(shared_items) + 2:
            ordered_online = sorted(images, key=lambda x: int(x.get("orderSort") or 0))
            first_url = str(ordered_online[0].get("imgUrl") or "")
            last_url = str(ordered_online[-1].get("imgUrl") or "")
            server_filled_tail = bool(first_url) and first_url == last_url
        if not server_filled_tail and len(images) != len(shared_items) + 1:
            errors.append(f"款式图片数量不正确：{alias} 当前{len(images)}张")
    if mismatches:
        errors.append(f"{len(mismatches)}个款式公共图片位置不一致")
    return {
        "ok": not errors,
        "styleCount": len(style_aliases),
        "mode": "multi_set",
        "sharedImageCount": len(shared_items),
        "expectedImagesPerStyle": len(shared_items) + 1,
        "urlComparisonPerformed": compare_urls,
        "imageCountDistribution": dict(image_count_distribution),
        "serverFilledTailStyles": sum(
            1 for alias in sorted(style_aliases)
            if len(groups.get(online_ids.get(alias) or "", []) or []) == len(shared_items) + 2
        ),
        "mismatchCount": len(mismatches),
        "mismatches": mismatches[:20],
        "errors": errors[:50],
    }


def command_verify_shared_images(args: argparse.Namespace) -> int:
    manifest = load_json(args.input)
    apply_detail = get(
        "jdo-product-update",
        "/rest/sp-product/v0/product-apply/{applyId}",
        {"applyId": str(args.product_id), "scene": "pop"},
    ).get("data") or {}
    product_detail = get(
        "jdo-product-update",
        "/rest/sp-product/v0/products/{productId}",
        {"productId": args.product_id, "scene": "pop"},
    ).get("data") or {}
    pending = shared_image_audit(manifest, apply_detail)
    online = shared_image_audit(manifest, product_detail)
    result = {
        "ok": pending["ok"] and online["ok"],
        "productId": args.product_id,
        "applyInfo": apply_detail.get("applyInfo") or {},
        "pending": pending,
        "online": online,
        "verifiedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 2


def command_verify_product(args: argparse.Namespace) -> int:
    manifest = load_json(args.input)
    include_size_sale_attribute = bool(
        (manifest.get("product") or {}).get("includeSizeSaleAttribute", True)
    )
    sale_definitions = (manifest.get("product") or {}).get("saleAttributeComponents") or {
        "style": {"componentCode": "sale-prop-1001080021"},
        "size": {"componentCode": "sale-prop-1001080022"},
    }
    style_attr_id = str((sale_definitions.get("style") or {}).get("componentCode") or "").removeprefix("sale-prop-")
    size_attr_id = str((sale_definitions.get("size") or {}).get("componentCode") or "").removeprefix("sale-prop-")
    expected = {
        (
            normalized_sale_alias(str(sku["styleAlias"])),
            *(
                [normalized_sale_alias(str(sku["sizeAlias"]))]
                if include_size_sale_attribute else []
            ),
        ): sku
        for sku in manifest.get("skus") or []
    }
    detail = get(
        "jdo-product-status",
        "/rest/sp-product/v0/products/{productId}",
        {"productId": args.product_id, "scene": "pop"},
    ).get("data") or {}
    product_info = detail.get("productInfo") or {}
    actual_skus = detail.get("skuList") or []

    errors: list[str] = []
    warnings: list[str] = []
    if len(actual_skus) != len(expected):
        errors.append(f"SKU总数不一致：京东{len(actual_skus)}，预期{len(expected)}")
    actual_by_combination: dict[tuple[str, ...], dict[str, Any]] = {}
    for item in actual_skus:
        aliases = sale_aliases(item)
        combination = (
            normalized_sale_alias(aliases.get(style_attr_id, "")),
            *(
                [normalized_sale_alias(aliases.get(size_attr_id, ""))]
                if include_size_sale_attribute else []
            ),
        )
        actual_by_combination[combination] = item
    missing = sorted(set(expected) - set(actual_by_combination))
    unexpected = sorted(set(actual_by_combination) - set(expected))
    if missing:
        errors.append(f"京东缺少{len(missing)}个规格组合")
    if unexpected:
        errors.append(f"京东多出{len(unexpected)}个规格组合")
    price_mismatches = []
    for combination in sorted(set(expected) & set(actual_by_combination)):
        expected_price = round(float(expected[combination]["jdPrice"]), 2)
        actual_price = round(float((actual_by_combination[combination].get("priceInfo") or {}).get("jdPrice") or 0), 2)
        if expected_price != actual_price:
            price_mismatches.append({"combination": combination, "expected": expected_price, "actual": actual_price})
    if price_mismatches:
        errors.append(f"{len(price_mismatches)}个SKU价格不一致")
    vendor_sku_mismatches = []
    if any(str(sku.get("vendorSku") or "").strip() for sku in manifest.get("skus") or []):
        for combination in sorted(set(expected) & set(actual_by_combination)):
            expected_vendor_sku = resolved_vendor_sku(manifest, expected[combination])
            actual_vendor_sku = str(actual_by_combination[combination].get("outerId") or "").strip()
            if expected_vendor_sku != actual_vendor_sku:
                vendor_sku_mismatches.append({
                    "combination": combination,
                    "expected": expected_vendor_sku,
                    "actual": actual_vendor_sku,
                })
        if vendor_sku_mismatches:
            errors.append(f"{len(vendor_sku_mismatches)}个SKU商家编码不一致")
    status_counts = Counter(
        int((item.get("skuStatus") or {}).get("onOffShelfStatus") or 0)
        for item in actual_skus
    )
    if set(status_counts) != {1}:
        errors.append(f"SKU并非全部处于上架状态：{dict(status_counts)}")
    enable_counts = Counter(int(item.get("skuEnableStatus") or 0) for item in actual_skus)
    if set(enable_counts) != {1}:
        errors.append(f"SKU并非全部启用：{dict(enable_counts)}")
    stock_rows = query_sku_stocks([int(item["skuId"]) for item in actual_skus])
    stock_counts = Counter(int(item.get("stockNum") or 0) for item in stock_rows)
    if len(stock_rows) != len(actual_skus):
        errors.append(f"库存接口返回SKU数量不一致：{len(stock_rows)}，预期{len(actual_skus)}")
    if set(stock_counts) != {10000}:
        errors.append(f"SKU库存并非全部为10000：{dict(stock_counts)}")
    product_status = product_status_code(product_info)
    if product_status not in (1, 103):
        errors.append(f"商品未处于POP上架状态：{product_status}")
    detail_image_count = str((product_info.get("productDetailDesc") or {}).get("desc") or "").count("<img")
    expected_detail_count = sum(item.get("role") == "detail" for item in manifest.get("images") or [])
    if detail_image_count != expected_detail_count:
        errors.append(f"详情图数量不一致：京东{detail_image_count}，预期{expected_detail_count}")
    main_image_audit = shared_image_audit(manifest, detail)
    if not main_image_audit["ok"]:
        errors.append("线上多套主图校验未通过：" + "; ".join(main_image_audit["errors"][:5]))
    pricing = (manifest.get("source") or {}).get("pricing") or {}
    pricing_formula_audit = {
        "status": "verified",
        "scope": "逐SKU反推京东价",
        "plannedNationalSubsidyRate": pricing.get("nationalSubsidyRate"),
        "plannedActivityDiscountRate": pricing.get("activityDiscountRate"),
        "plannedCoupon": pricing.get("coupon"),
        "discountExecution": pricing.get("discountExecution"),
        "actualArrivalPriceVerificationRequired": bool(pricing.get("requiresPostPromotionVerification", False)),
    }
    if component_mode(pricing):
        formula_rows = []
        for combination in sorted(set(expected) & set(actual_by_combination)):
            expected_sku = expected[combination]
            actual_sku = actual_by_combination[combination]
            try:
                check = component_source_audit(
                    expected_sku["sourcePrice"],
                    (actual_sku.get("priceInfo") or {}).get("jdPrice"), pricing,
                )
            except (KeyError, InvalidOperation, TypeError, ValueError) as error:
                check = {"ok": False, "error": str(error)}
            formula_rows.append({"skuId": actual_sku.get("skuId"), "combination": combination, **check})
        formula_ok = (
            bool(formula_rows) and len(formula_rows) == len(expected) == len(actual_skus)
            and all(row["ok"] for row in formula_rows)
        )
        pricing_formula_audit.update({
            "status": "verified" if formula_ok else "failed",
            "scope": "独立读取京东价后逐SKU复算约定到手价",
            "roundingMode": "component", "modeledArrivalOnly": True, "rows": formula_rows,
        })
        if not formula_ok:
            errors.append("独立回读的逐SKU到手价未全部符合逐项取整定价策略")
    if any(
        str(sku.get("styleAlias") or "") != normalized_sale_alias(str(sku.get("styleAlias") or ""))
        for sku in manifest.get("skus") or []
    ):
        warnings.append("源款式名中的ASCII方括号被京东销售属性语法归一化，不影响SKU规格匹配")
    result = {
        "ok": not errors,
        "productId": args.product_id,
        "productName": product_info.get("productName"),
        "productStatus": product_status,
        "expectedSkuCount": len(expected),
        "actualSkuCount": len(actual_skus),
        "combinationCount": len(actual_by_combination),
        "styleCount": len({combination[0] for combination in actual_by_combination}),
        "sizeCount": (
            len({combination[1] for combination in actual_by_combination})
            if include_size_sale_attribute else 0
        ),
        "skuStatusCounts": dict(status_counts),
        "skuEnableCounts": dict(enable_counts),
        "stockCounts": dict(stock_counts),
        "detailImageCount": detail_image_count,
        "mainImageMode": "multi_set",
        "mainImageAudit": main_image_audit,
        "priceMismatchCount": len(price_mismatches),
        "pricingFormulaAudit": pricing_formula_audit,
        "vendorSkuMismatchCount": len(vendor_sku_mismatches),
        "missingCombinations": missing[:20],
        "unexpectedCombinations": unexpected[:20],
        "errors": errors,
        "warnings": warnings,
        "verifiedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not errors else 2


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    refresh = commands.add_parser("refresh-reference")
    refresh.add_argument("--profile", required=True)
    refresh.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    refresh.add_argument("--output", type=Path)
    refresh.add_argument("--category-id", type=int, help="本商品的末级类目 ID")
    refresh.add_argument("--category-name", default="")
    refresh.add_argument("--timeout-seconds", type=float, default=45)
    refresh.add_argument("--term", action="append", default=[], help="按商品事实查询授权类目，可重复")
    refresh.add_argument("--brand-category-id", type=int)
    refresh.set_defaults(handler=command_refresh, requires_jdo=True)
    preflight = commands.add_parser("preflight")
    preflight.add_argument("--input", type=Path, required=True)
    preflight.add_argument("--reference", type=Path, default=REFERENCE)
    preflight.set_defaults(handler=command_preflight)
    upload_images = commands.add_parser("upload-images")
    upload_images.add_argument("--profile", required=True)
    upload_images.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    upload_images.add_argument("--input", type=Path, required=True)
    upload_images.add_argument("--reference", type=Path, default=REFERENCE)
    upload_images.add_argument("--output", type=Path)
    upload_images.add_argument("--confirm", default="")
    upload_images.set_defaults(handler=command_upload, requires_jdo=True)
    build_payload = commands.add_parser("build-payload")
    build_payload.add_argument("--input", type=Path, required=True)
    build_payload.add_argument("--output-dir", type=Path, required=True)
    build_payload.set_defaults(handler=command_build_payload)
    validate_jd = commands.add_parser("validate-jd")
    validate_jd.add_argument("--profile", required=True)
    validate_jd.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    validate_jd.add_argument("--body", type=Path, required=True)
    validate_jd.add_argument("--output", type=Path, required=True)
    validate_jd.set_defaults(handler=command_validate_jd, requires_jdo=True)
    publish = commands.add_parser("publish")
    publish.add_argument("--profile", required=True)
    publish.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    publish.add_argument("--body", type=Path, required=True)
    publish.add_argument("--output", type=Path, required=True)
    publish.add_argument("--confirm", default="")
    publish.set_defaults(handler=command_publish, requires_jdo=True)
    edit_product = commands.add_parser("edit-product")
    edit_product.add_argument("--profile", required=True)
    edit_product.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    edit_product.add_argument("--body", type=Path, required=True)
    edit_product.add_argument("--product-id", type=int, required=True)
    edit_product.add_argument("--output", type=Path, required=True)
    edit_product.add_argument("--confirm", default="")
    edit_product.add_argument("--confirm-sku-rebuild", default="", metavar="FINGERPRINT")
    edit_product.set_defaults(handler=command_edit_product, requires_jdo=True)
    build_shared_image_update = commands.add_parser("build-shared-image-update")
    build_shared_image_update.add_argument("--profile", required=True)
    build_shared_image_update.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    build_shared_image_update.add_argument("--input", type=Path, required=True)
    build_shared_image_update.add_argument("--product-id", type=int, required=True)
    build_shared_image_update.add_argument("--output", type=Path, required=True)
    build_shared_image_update.set_defaults(handler=command_build_shared_image_update, requires_jdo=True)
    apply_product_update = commands.add_parser("apply-product-update")
    apply_product_update.add_argument("--profile", required=True)
    apply_product_update.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    apply_product_update.add_argument("--body", type=Path, required=True)
    apply_product_update.add_argument("--product-id", type=int, required=True)
    apply_product_update.add_argument("--output", type=Path, required=True)
    apply_product_update.add_argument("--confirm", default="")
    apply_product_update.set_defaults(handler=command_apply_product_update, requires_jdo=True)
    verify_shared_images = commands.add_parser("verify-shared-images")
    verify_shared_images.add_argument("--profile", required=True)
    verify_shared_images.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    verify_shared_images.add_argument("--input", type=Path, required=True)
    verify_shared_images.add_argument("--product-id", type=int, required=True)
    verify_shared_images.add_argument("--output", type=Path, required=True)
    verify_shared_images.set_defaults(handler=command_verify_shared_images, requires_jdo=True)
    verify_product = commands.add_parser("verify-product")
    verify_product.add_argument("--profile", required=True)
    verify_product.add_argument("--store-config", type=Path, default=STORE_CONFIG)
    verify_product.add_argument("--input", type=Path, required=True)
    verify_product.add_argument("--product-id", type=int, required=True)
    verify_product.add_argument("--output", type=Path, required=True)
    verify_product.set_defaults(handler=command_verify_product, requires_jdo=True)
    args = parser.parse_args()
    try:
        if args.command == "refresh-reference":
            from listing_eligibility_entry import read_budget
            with read_budget(args.timeout_seconds):
                verify_configured_store_identity(args.store_config, args.profile)
                return args.handler(args)
        if getattr(args, "requires_jdo", False):
            verify_configured_store_identity(args.store_config, args.profile)
        return args.handler(args)
    except (JdoError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
