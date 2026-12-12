"""Exercise owned-shop migration through the normal CLI using a read-only synthetic platform."""
import argparse
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch


# Each tuple is one physical specification in the source's display order.
# Source and target assign independent SKU IDs. Neither numbering nor label order is the display order.
AXES = (("Finish", 51, ("Walnut", "Ash")), ("Bundle", 62, ("Twin", "Solo")))
ITEMS = (
    (907, 808, "Walnut", "Twin", "SHARED", "18.61", 0),
    (104, 806, "Walnut", "Solo", "", "27.42", 8),
    (706, 801, "Ash", "Twin", "SHARED", "46.13", 3),
    (305, 809, "Ash", "Solo", "0008", "13.24", 19),
)
SOURCE_ENUM = (3, 0, 2, 1)
TARGET_ENUM = (2, 1, 3, 0)
CODES = ("WareTitle WareItemnum WareBrand WareSkuImg WareEditor SKUS SKU SkuVendorSku "
         "SkuJdprice SkuStockNum SkuEnableStatus SkuMainImage VenderCategoryValue sale-prop-51 sale-prop-62 "
         "WareLength WareWide WareHeight WareWeight WareSevenDayReturn PayMethodLimit")


def image_path(finish, slot):
    return f"jfs/order-fixture/{finish}/{slot}.jpg"


def product(source, case):
    product_id, shop = (701, 11) if source else (802, 12)
    rows = []
    for i in (SOURCE_ENUM if source else TARGET_ENUM):
        src, tgt, finish, bundle, code, price, stock = ITEMS[i]
        sid = src if source else tgt
        attrs = []
        for dim, ((name, aid, choices), label) in enumerate(zip(AXES, (finish, bundle)), 1):
            pos = choices.index(label)
            seq = (11, 25)[pos]
            if not source and case == "swapped" and dim == 1:
                seq = (25, 11)[pos]
            attr = {"dim": dim, "attrName": name, "attrId": aid, "attrValueAlias": label,
                    "attrValues": f"{shop}-{aid}-{pos}", "attrValuesSeqNo": seq}
            if ((not source and case == "missing-order") or (source and case == "source-missing-order")) and dim == 1 and pos == 0:
                del attr["attrValuesSeqNo"]
            attrs.append(attr)
        if not source and ((case == "missing-value" and finish == "Walnut") or (case == "missing-sku" and i == 0)):
            continue
        rows.append({"productId": product_id, "skuId": sid, "outerId": code, "priceInfo": {"jdPrice": price},
                     "stockNum": stock, "saleAttrs": attrs, "logo": image_path(finish, 1), "goodsAttrInfos": [],
                     "skuEnableStatus": 1, "upcCode": "", "logistics": {"promiseId": None}})
    groups = [{"uuid": f"{shop}-51-{n}", "imageInfoList": [
        {"imgUrl": image_path(finish, k), "orderSort": k} for k in (1, 2)]}
        for n, finish in enumerate(AXES[0][2])]
    return {"productInfo": {"productName": "Fixture shelf", "productId": product_id, "shopId": shop,
                            "venderId": shop + 100, "itemNum": "SHELF", "brandId": 75,
                            "length": 10, "wide": 10, "height": 10, "weight": "0.8",
                            "logisticsInfo": {"promiseId": None, "transportId": None},
                            "features": [{"key": "is7ToReturn", "value": "1"}, {"key": "isPayFirst", "value": "1"}],
                            "categoryDetail": {"lastCategoryId": 31}, "goodsAttrInfos": [], "packSpecification": "",
                            "productDetailDesc": {"desc": "", "mobileDesc": ""}, "productStatusNew": 103},
            "skuList": rows, "material": {"mainImages": groups, "rectangleImages": [], "ggtImages": []}}


def fixture_cli():
    args = sys.argv[1:]

    def flag(key):
        return args[args.index(key) + 1]

    directory = Path(sys.argv[0]).resolve().parent
    path, method, profile = flag("--url"), flag("--method"), flag("--profile")
    with (directory / "calls.jsonl").open("a", encoding="utf8") as log:
        log.write(json.dumps([method, path]) + "\n")
    assert method == "GET" and profile in ("fixture-source", "fixture-target"), (method, path, profile)
    params = json.loads(flag("--params")) if "--params" in args else {}
    source = profile == "fixture-source"
    shop = 11 if source else 12
    case = (directory / "case").read_text(encoding="utf8")
    detail = product(source, case)
    result = {"success": True}
    if path.endswith("/venderinfo"):
        data = {"venderId": shop + 100, "shopBaseInfo": {"shopId": shop, "shopName": profile, "type": 0, "status": 1}}
    elif path.endswith("/products/{productId}"):
        assert params["productId"] == detail["productInfo"]["productId"]
        data = detail
        if case.startswith("receipt-"):
            data["applyInfo"] = {"applyId": 900 if case == "receipt-live" else 901,
                                 "draftComputeStatus": 2, "violationCount": 0}
    elif path.endswith("/product-apply/{applyId}"):
        assert not source and params["applyId"] == "900"
        data = detail
        data["applyInfo"] = {"applyId": 900, "draftComputeStatus": 2, "violationCount": 0}
        if case == "receipt-pending":
            data["applyInfo"]["draftComputeStatus"] = 1
        elif case == "receipt-wrong":
            data["applyInfo"]["applyId"] = 901
        elif case == "receipt-no-id":
            del data["applyInfo"]["applyId"]
        elif case == "receipt-other-product":
            data["productInfo"]["productId"] = 803
    elif path.endswith("/sku-stocks"):
        requested = set(params["skuIdList"])
        data = [{k: r[k] for k in ("productId", "skuId", "stockNum")} for r in detail["skuList"] if r["skuId"] in requested]
    elif path.endswith("/sku-materials"):
        data = [{"skuId": sid, "materials": []} for sid in params["skuIds"]]
    elif path.endswith("/product-schemas"):
        data = [{"componentList": [{"componentCode": code} for code in CODES.split()]}]
    elif path.endswith("/vender-categories"):
        data = [{"categoryId": cid, "parentCategoryId": parent, "categoryLevel": level, "categoryName": f"Category {level}",
                 "leafFlag": level == 3, "selectableFlag": level == 3}
                for level, cid, parent in ((1, 11, 0), (2, 21, 11), (3, 31, 21))]
    elif path.endswith("/vender-brands"):
        data = [{"brandId": 75, "brandName": "Fixture brand"}]
        result["paginationData"] = {"currentPage": 1, "pageSize": 20, "totalItems": 1}
    else:
        raise AssertionError(path)
    print(json.dumps(dict(result, data=data)))


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")


def assert_draft(rows):
    observed = [int(r["sourceSkuId"]) for r in rows]
    expected = [item[0] for item in ITEMS]
    assert observed == expected, f"local draft SKU order: observed {observed}; source display order {expected}"
    for row, (sid, _, finish, bundle, code, price, stock) in zip(rows, ITEMS):
        assert int(row["sourceSkuId"]) == sid
        assert [p["value"] for p in row["specifications"]] == [finish, bundle]
        assert (row["merchantSku"], Decimal(row["price"]), row["stock"]) == (code, Decimal(price), stock)
        assert row["mainImages"] == [image_path(finish, 1), image_path(finish, 2)]
        assert row["logo"] == [image_path(finish, 1)]


def assert_schema(schema):
    rows = next(c["value"] for c in schema if c["componentCode"] == "SKUS")
    assert len(rows) == len(ITEMS)
    for row, (_, _, finish, bundle, code, price, stock) in zip(rows, ITEMS):
        parts = {c["componentCode"]: c["value"] for c in row["value"]}
        props = [{v["key"]: v["value"] for v in a["properties"]} for a in parts["VenderCategoryValue"]]
        assert [p["attrValueAlias"] for p in props] == [f"[{finish}]", f"[{bundle}]"], props
        assert [int(p["attrValuesSeqNo"]) for p in props] == [((11, 25)[axis[2].index(label)])
                                                              for axis, label in zip(AXES, (finish, bundle))]
        assert (parts["SkuVendorSku"], Decimal(parts["SkuJdprice"]), int(parts["SkuStockNum"])) == (code, Decimal(price), stock)
        images = [{p["key"]: p["value"] for p in img["properties"]} for img in parts["SkuMainImage"]]
        assert [p["imgUrl"] for p in images] == [image_path(finish, k) for k in (1, 2)]


def run(root, prefix=None, merchant_root=None):
    import pop_copy_contract as support

    with tempfile.TemporaryDirectory(prefix="pop-sku-order-") as tmp:
        state = Path(tmp)
        tool = state / "tools/fixture"
        tool.mkdir(parents=True)
        with patch.object(support, "__file__", str(Path(__file__).resolve())):
            cli = support.cli_double(tool)
        save(state / "tools/official.json", {"root": "tools/fixture", "executable": cli.name,
                                            "executableSha256": sha256(cli.read_bytes()).hexdigest()})
        env = {**os.environ, "HEIDENG_POP_HOME": tmp, "HEIDENG_MERCHANT_HOME": tmp, "JDO_CLI_PATH": str(cli),
               "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        if merchant_root:
            installed = state / "skills"
            subprocess.run([sys.executable, str(merchant_root / "install.py"), "--state", tmp, "--skills-dir", str(installed),
                            "--offline", "--no-auto-update"], env=env, capture_output=True, check=True, timeout=180)
            prefix = [sys.executable, str(installed / "heideng-ops-agent-merchant/scripts/merchant.py"),
                      "--state", tmp, "run", "shop-copy", "--"]
        elif prefix:
            prefix = [tmp if arg == "{state}" else arg for arg in prefix]
        else:
            prefix = [sys.executable, str(root / "scripts/jd_product_pipeline.py"), "shop-copy"]

        def call(action, *args):
            result = subprocess.run([*prefix, action, *map(str, args)], env=env, capture_output=True, text=True,
                                    encoding="utf8", errors="replace", timeout=120)
            try:
                return json.loads(result.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError) as exc:
                raise AssertionError((action, result.returncode, result.stdout[-600:], result.stderr[-600:])) from exc

        flags = {}
        stores = {}
        for side, shop in (("source", 11), ("target", 12)):
            profile = "fixture-" + side
            stores[side] = {"profile": profile, "shopName": profile, "shopId": str(shop), "venderId": str(shop + 100)}
            config = state / (side + ".json")
            save(config, {"store": stores[side]})
            flags[side] = [f"--{side}-config", config, f"--{side}-profile", profile]

        case_file = tool / "case"
        case_file.write_text("match", encoding="utf8")
        frozen = call("freeze", *flags["source"], *flags["target"], "--product-id", "701")
        assert frozen.get("status") == "local-plan", frozen
        task = ["--task", frozen["taskId"]]
        draft = call("prepare", *task, "--intent", "local-draft")
        assert draft.get("status") == "local-draft-ready", draft
        path = Path(draft["draftFile"])
        assert_draft(json.loads(path.read_text(encoding="utf8"))["skuRows"])

        # Supply only synthetic, hash-bound media receipts. Never upload files or submit a product.
        evidence = {"sourceShop": stores["source"], "targetShop": stores["target"], "sourceProductId": "701", "images": []}
        for finish in AXES[0][2]:
            for slot in (1, 2):
                url = image_path(finish, slot)
                media = state / f"{finish}-{slot}.bin"
                media.write_bytes(url.encode())
                digest = sha256(media.read_bytes()).hexdigest()
                evidence["images"].append({"sourceFile": str(media), "sourceSha256": digest, "sourceUrl": url,
                                           "uploadReceipt": {"imgUrl": url, "status": "accepted", "sha256": digest,
                                                             "shopIdentity": stores["target"]}})
        save(path.parent / "media.json", evidence)
        delivery = {}
        for side, store in stores.items():
            delivery[side] = {"shop": store, "defaultFreight": {"complete": True, "receipt": side + "/freight",
                              "rules": {"payer": "seller", "zones": [{"regions": ["fixture region"]}]}},
                              "defaultPromise": {"complete": True, "receipt": side + "/dispatch",
                                                 "rules": {"commitment": "24 hours"}}}
        freight = state / "delivery.json"
        save(freight, delivery)
        candidate = call("prepare", *task, *flags["target"], "--intent", "publish-one", "--delivery-evidence", freight)
        prepared_path = path.parent / "prepared.json"
        assert prepared_path.exists(), candidate
        prepared = json.loads(prepared_path.read_text(encoding="utf8"))
        assert candidate["status"] == "pilot-prepared", prepared["missing"]
        pilot = json.loads((path.parent / "pilot.json").read_text(encoding="utf8"))
        assert_schema(json.loads(pilot["body"]["schema"]))

        outcomes = {}
        for case in ("match", "swapped", "missing-order", "missing-value", "missing-sku"):
            case_file.write_text(case, encoding="utf8")
            result = call("compare", *task, *flags["target"], "--product-id", "802")
            assert "reportFile" in result, result
            report = json.loads(Path(result["reportFile"]).read_text(encoding="utf8"))
            orders = {c["field"]: c for c in report["checks"] if c["field"].startswith("saleValueOrder.")}
            finish = orders["saleValueOrder.1.51"]
            assert finish["source"] == list(AXES[0][2]), finish
            if case == "missing-sku":
                assert not result["ok"] and len(report["skuPairs"]) < len(ITEMS), (case, result)
            elif case == "match":
                assert result["ok"], result
                assert result["skuLinkOrder"]["status"] == "source-sale-value-order", result
                assert finish["status"] == "verified" and finish["target"] == list(AXES[0][2]), finish
                assert orders["saleValueOrder.2.62"]["status"] == "verified", orders
                assert report["skuPairs"] == {str(r[0]): str(r[1]) for r in ITEMS}
                assert [(link["sourceSkuId"], link["targetSkuId"], link["targetUrl"]) for link in report["skuLinks"]] == [
                    (str(r[0]), str(r[1]), f"https://item.jd.com/{r[1]}.html") for r in ITEMS]
            else:
                assert finish["status"] in ("different", "needs-evidence") and not result["ok"], (case, finish, result)
            outcomes[case] = {"finishOrder": finish["status"], "productMatches": result["ok"]}

        # A newer application on the live target is not evidence for our original submission.
        publication = path.parents[2] / "publication"
        assert publication.resolve().is_relative_to(state.resolve())
        publication.mkdir(exist_ok=True)
        receipt = publication / "result.json"
        assert not receipt.exists()
        save(receipt, {"success": True, "data": {"productId": 802, "applyId": "900"}})
        for case, expected in (("receipt-pending", "submitted"), ("receipt-approved", "audit-passed"),
                               ("receipt-wrong", "unknown"), ("receipt-no-id", "unknown"),
                               ("receipt-other-product", "unknown"), ("receipt-live", "online-effective")):
            case_file.write_text(case, encoding="utf8")
            result = call("compare", *task, *flags["target"], "--product-id", "802")
            report = json.loads(Path(result["reportFile"]).read_text(encoding="utf8"))
            assert report["applicationStage"] == expected, (case, report["applicationStage"])
            assert result["applicationStage"] == expected, case
            assert result["applicationStatus"] == report["applicationStatus"]
            assert result["saleState"] == "on-sale" and result["status"] == "compared-fields-match"
            if expected == "unknown":
                assert result["applicationStatus"] == {"lookupId": "900"}
            else:
                assert str(result["applicationStatus"]["applyId"]) == "900"
            outcomes[case] = {"applicationStage": result["applicationStage"]}
        receipt.unlink()
        case_file.write_text("source-missing-order", encoding="utf8")
        changed = call("freeze", *flags["source"], *flags["target"], "--product-id", "701")
        assert changed["revision"] != frozen["revision"]
        missing_source = call("compare", "--task", changed["taskId"], *flags["target"], "--product-id", "802")
        assert not missing_source["ok"] and missing_source["skuLinkOrder"]["status"] == "needs-evidence", missing_source
        assert missing_source["matchedSkuCount"] == len(ITEMS), missing_source
        outcomes["source-missing-order"] = {"linkOrder": "needs-evidence", "productMatches": False}
        calls = [json.loads(line) for line in (tool / "calls.jsonl").read_text(encoding="utf8").splitlines()]
        assert calls and all(method == "GET" for method, _ in calls)
        print(json.dumps({"skuCount": len(ITEMS), "sourceDisplay": [item[0] for item in ITEMS],
                          "readback": outcomes, "platformWrites": 0}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["invoke"]:
        fixture_cli()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--entry-json", type=json.loads, help="Normal shop-copy command prefix as a JSON array")
        parser.add_argument("--merchant-root", type=Path, help="Clean offline install of the merchant entry")
        options = parser.parse_args()
        root = Path(__file__).resolve().parents[1]
        merchant_root = options.merchant_root
        if not options.entry_json and not merchant_root and (root / "scripts/merchant.py").is_file():
            merchant_root = root
        run(root, options.entry_json, merchant_root)
