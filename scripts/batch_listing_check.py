"""Check normalized listing rows offline. Neither images nor shop services are accessed.

history=clear records a completed lookup with no match. writeStatus=none records
that no write was attempted. An existing ID always takes precedence over either.
"""
from collections import Counter
from decimal import Decimal
import re


def _text(value):
    return value if isinstance(value, str) and value and value.strip() == value else None


def _spec(row):
    values = row.get("spec")
    if isinstance(values, dict) and values and all(_text(k) and _text(v) for k, v in values.items()):
        return tuple(sorted(values.items()))
    return None


def _price_ok(value):
    text = str(value)
    return bool(re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", text)) and Decimal(text) > 0


def _history_checks(row, block):
    # Follow deferred_publish_batch: recover the original application or product,
    # never infer that a timed-out creation can be retried from a list miss.
    if row.get("applyId") not in (None, "") or row.get("history") == "application":
        block("prior_application", "回查原申请编号、审核状态和对应商品，保留原申请。")
    if row.get("productId") not in (None, "") or row.get("history") == "existing":
        block("existing_product", "回查已有商品详情，核对本店货号和完整规格。")
    if row.get("history") not in ("clear", "application", "existing"):
        block("history_unverified", "按本店货号回查完整历史记录，核对商品和原申请。")
    if row.get("writeStatus") != "none":
        block("write_unknown", "回查原请求、申请与线上商品，结果未核清前禁止重新提交。")


def check_batch(payload):
    """Report every row and all blockers. A checked group still requires platform validation."""
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError("rows 须为非空商品行列表，每行须为对象。")
    identity = {key: _text(payload.get(key)) for key in ("shopId", "venderId")}
    skus = Counter(_text(row.get("skuId")) for row in rows)
    grouped = {}
    for number, row in enumerate(rows, 1):
        # Without an item number there is no evidence that two rows belong together.
        key = _text(row.get("itemNo")) or number
        grouped.setdefault(key, []).append((number, row))

    groups = []
    for records in grouped.values():
        item = _text(records[0][1].get("itemNo"))
        specs = Counter(_spec(row) for _, row in records)
        dimensions = {tuple(k for k, _ in spec) for spec in specs if spec}
        categories = {_text(row.get("categoryId")) for _, row in records} - {None}
        issues = []
        variants = []
        for number, row in records:
            def block(code, action):
                issues.append({"row": number, "code": code, "nextAction": action})

            sku = _text(row.get("skuId"))
            spec = _spec(row)
            variants.append({"row": number, "skuId": sku, "spec": dict(row["spec"]) if spec else None})
            if not all(identity.values()):
                block("missing_shop_identity", "补齐经核实的店铺和商家文本编号。")
            if any(k in row and row[k] != v for k, v in identity.items()):
                block("shop_mismatch", "先核实原店铺和商家身份，拆开不同店铺的数据。")
            _history_checks(row, block)
            if not item:
                block("missing_item_no", "补齐店内货号并核对同款归属。")
            if not sku:
                block("missing_sku", "补齐 SKU 文本编号，保留前导零。")
            elif skus[sku] > 1:
                block("duplicate_sku", "核对同店重复 SKU 的货号和原始行，保留全部记录。")
            if not spec:
                block("missing_spec", "补齐每一销售维度的名称和值。")
            elif specs[spec] > 1:
                block("duplicate_spec", "核实同一货号内重复的规格组合和对应 SKU。")
            if len(dimensions) > 1:
                block("inconsistent_spec", "核对该货号下所有 SKU 的完整销售维度。")
            if not _text(row.get("title")):
                block("missing_title", "补齐商品标题。")
            category = _text(row.get("categoryId"))
            if not category or not re.fullmatch(r"0*[1-9][0-9]*", category):
                block("invalid_category", "补齐有效的末级类目文本编号。")
            if len(categories) > 1:
                block("inconsistent_category", "核实同一货号对应的唯一末级类目。")
            if not _price_ok(row.get("price")):
                block("invalid_price", "核实该 SKU 的正数京东价，精确到分。")
            if type(row.get("stock")) is not int or row["stock"] < 0:
                block("invalid_stock", "明确填写非负整数库存，零库存请填 0。")
            images = row.get("images")
            if not isinstance(images, list) or not images or not all(_text(img) for img in images):
                block("missing_images", "补齐该规格的图片引用并核对图位。")
        action = "核对本店类目、品牌授权和平台模板，继续只读核查。"
        if issues:
            action = "按行补齐资料并重新预检。"
            if any(b["code"] in {"history_unverified", "prior_application", "existing_product",
                                "write_unknown"} for b in issues):
                action = "先回查原申请、商品与请求回执，禁止重复提交。"
        groups.append({"itemNo": item, "status": "blocked" if issues else "checked",
                       "rows": variants, "blockers": issues, "nextAction": action})
    blocked = sum(g["status"] == "blocked" for g in groups)
    return {**identity, "status": "blocked" if blocked else "checked", "readOnly": True,
            "writeAllowed": False, "rowCount": len(rows), "groupCount": len(groups),
            "blockedGroupCount": blocked, "groups": groups}
