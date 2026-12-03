"""Exercise a scoped, read-only comparison through the installed shop-copy entry."""
import argparse
import csv
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch


def fixture_cli():
    args = sys.argv[1:]
    def flag(name):
        return args[args.index(name) + 1]

    tool = Path(sys.argv[0]).resolve().parent
    path, method, profile = flag("--url"), flag("--method"), flag("--profile")
    params = json.loads(flag("--params"))
    with (tool / "calls.jsonl").open("a", encoding="utf8") as log:
        log.write(json.dumps([method, path, profile, params]) + "\n")
    assert method == "GET" and profile in ("fixture-source", "fixture-target")
    sample = json.loads((tool / "case.json").read_text(encoding="utf8"))[profile]
    if path.endswith("/venderinfo"):
        owner = sample["shop"]
        data = {"venderId": owner["venderId"], "shopBaseInfo": {**owner, "type": 0, "status": 1}}
    elif path.endswith("/products/{productId}"):
        assert params["productId"] == sample["selected"]
        data = sample["detail"]
    elif path.endswith("/sku-stocks"):
        assert set(params["skuIdList"]) <= {r["skuId"] for r in sample["detail"]["skuList"]}
        if sample.get("failedStockSku") in params["skuIdList"]:
            print(json.dumps({"success": False, "errorList": [{"code": "fixture-stock-unavailable"}]}))
            return
        data = [r for r in sample["service"] if r["skuId"] in params["skuIdList"]]
    else:
        raise AssertionError(path)
    response = {"success": True, "data": data}
    if path.endswith("/sku-stocks") and sample.get("partialStock"):
        response["paginationData"] = {"pageNum": 1, "totalItems": len(data) + 2}
    print(json.dumps(response))


def sample(case):
    from pop_copy_sku_order_contract import product

    profiles = {}
    for source in (True, False):
        side = "source" if source else "target"
        profile = "fixture-" + side
        shop, pid = (11, 701) if source else (12, 802)
        detail = product(source, case)
        if not source:
            for group in detail["material"]["mainImages"]:
                group["imageInfoList"][0]["imgUrl"] = "jfs/target-only/" + group["uuid"] + ".jpg"
                if case == "target-image-change" and group["uuid"] == "12-51-0":
                    group["imageInfoList"][0]["imgUrl"] = "jfs/updated/first.jpg"
        for row in detail["skuList"]:
            if case == "alias-rewritten":
                attr = row["saleAttrs"][0]
                attr["templateSkuProps"] = [{"id": "finish", "value": attr["attrValueAlias"]}]
                if not source and attr["attrValueAlias"] == "Walnut":
                    attr["attrValueAlias"] = "Walnut (display alias)"
            if not source:
                row["logo"] = "jfs/target-edited/" + str(row["skuId"]) + ".jpg"
                if case == "target-image-change" and row["skuId"] == 801:
                    row["logo"] = "jfs/updated/logo.jpg"
                if case == "match" and row["skuId"] == 806:
                    row["outerId"] = "updated"
                    row["priceInfo"]["jdPrice"] = "32.00"
            if case == "ambiguous" and not source and row["skuId"] == 801:
                extra = deepcopy(row)
                extra["skuId"] = 888
                detail["skuList"].append(extra)
        if case in ("sparse", "sparse-blocked"):
            points = [(41, 0, 2), (18, 1, 1), (96, 1, 0), (57, 0, 0)] if case == "sparse" else [(31, 0, 1), (21, 1, 0)]
            template = detail["skuList"][0]
            detail["skuList"] = []
            for num, x, y in points:
                row = deepcopy(template)
                row["skuId"] = num if source else 100 + num
                for dim, rank in enumerate((x, y)):
                    row["saleAttrs"][dim].update(attrValueAlias=f"Choice {rank}", attrValues=f"{shop}-{dim}-{rank}",
                                                 attrValuesSeqNo=10 + rank)
                detail["skuList"].append(row)
        if case in ("before-addition", "after-addition", "missing-interior", "grouped", "unclassified", "stock-chunk"):
            template = detail["skuList"][0]
            detail["skuList"] = []
            for n in reversed(range(32)):
                if not source and case == "before-addition" and n >= 6:
                    continue
                if not source and case == "missing-interior" and n in (4, 11):
                    continue
                row = deepcopy(template)
                row["skuId"] = (1000 if source else 2000) + n
                row["outerId"] = "" if n % 2 else "SHARED"
                row["stockNum"] = 5 if case == "after-addition" and 6 <= n < 24 and source else 0
                # Install one axis with source value ranks independent of enumeration and lexical sort.
                attr = row["saleAttrs"][0]
                row["saleAttrs"] = [{**attr, "attrValueAlias": f"Finish {n}", "attrValues": str(n + shop * 100),
                                     "attrValuesSeqNo": n * 3 + 1}]
                detail["skuList"].append(row)
        service = [{"skuId": r["skuId"], "productId": pid, "warehouseId": 0, "stockNum": r["stockNum"]} for r in detail["skuList"]]
        if case == "stock-locations":
            # Cross-shop location IDs have independent meanings. Two warehouses can even return a negative stock.
            sku = 907 if source else 808
            seed = next(r for r in service if r["skuId"] == sku)
            seed.update(warehouseId=7 if source else 29, stockNum=-3, reserveNum=2, orderBookingNum=1)
            service.append({**seed, "warehouseId": 8 if source else 35, "stockNum": 7})
            duplicate = next(r for r in service if r["skuId"] == (104 if source else 806))
            service.append({**duplicate, "stockNum": -2})
            negative = next(r for r in service if r["skuId"] == (706 if source else 801))
            negative["stockNum"] = -2 if source else -4
            detail_row = next(r for r in detail["skuList"] if r["skuId"] == negative["skuId"])
            detail_row["stockNum"] = -5 if source else -3
            store = next(r for r in service if r["skuId"] == (305 if source else 809))
            del store["warehouseId"]
            store["storeId"] = 29 if source else 7
        if not source and case == "after-addition":
            service = [r for r in service if r["skuId"] < 2006]
        if not source and case == "wrong-product":
            detail["productInfo"]["productId"] = 804
        if not source and case == "other-shop":
            detail["productInfo"]["shopId"] = 13
        if not source and case == "wrong-scope-stock":
            service[0]["productId"] = 804
        profiles[profile] = {"shop": {"shopId": shop, "venderId": shop + 100, "shopName": profile},
                             "selected": pid, "detail": detail, "service": service}
        if not source and case == "stock-chunk":
            profiles[profile]["failedStockSku"] = 2031
        if not source and case == "stock-page":
            profiles[profile]["partialStock"] = True
    return profiles


def run(root, prefix=None, merchant_root=None, *, contract=None):
    import pop_copy_contract as support
    from pop_copy_sku_order_contract import ITEMS, save

    with tempfile.TemporaryDirectory(prefix="pop-existing-pair-") as tmp:
        state = Path(tmp)
        tool = state / "tools/fixture"
        tool.mkdir(parents=True)
        with patch.object(support, "__file__", str(Path(__file__).resolve())):
            cli = support.cli_double(tool)
        save(state / "tools/official.json", {"root": "tools/fixture", "executable": cli.name,
                                            "executableSha256": sha256(cli.read_bytes()).hexdigest()})
        env = {**os.environ, "HEIDENG_POP_HOME": tmp, "HEIDENG_MERCHANT_HOME": tmp, "JDO_CLI_PATH": str(cli),
               "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf8"}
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
        flags = []
        for side, shop, pid in (("source", 11, 701), ("target", 12, 802)):
            profile = "fixture-" + side
            config = state / (side + ".json")
            save(config, {"store": {"profile": profile, "shopName": profile, "shopId": str(shop), "venderId": str(shop + 100)}})
            flags += [f"--{side}-config", str(config), f"--{side}-profile", profile, f"--{side}-product-id", str(pid)]
        # An existing batch authorization remains historical, even if the operator asks to check the whole batch.
        history = state / "work/shop-copy-batches/synthetic"
        history.mkdir(parents=True)
        save(history / "phase.json", {"phase": "bulk"})
        save(history / "scope.json", {"sourceProductIds": [str(n) for n in range(701, 709)]})
        before = {p.name: p.read_bytes() for p in history.iterdir()}

        def compare(case, extra=(), payload=None):
            save(tool / "case.json", sample(case) if payload is None else payload)
            dest = state / (case + ".csv")
            call_log = tool / "calls.jsonl"
            offset = call_log.stat().st_size if call_log.exists() else 0
            result = subprocess.run([*prefix, "compare-existing", *flags, "--csv", str(dest), *extra], env=env,
                                    capture_output=True, encoding="utf8", errors="replace", timeout=150)
            try:
                receipt = json.loads(result.stdout.strip().splitlines()[-1])
            except (IndexError, ValueError) as exc:
                raise AssertionError((case, result.returncode, result.stdout[-700:], result.stderr[-900:])) from exc
            if case in ("wrong-product", "other-shop", "wrong-scope-stock", "repeat-selection", "wrong-link", "wrong-baseline"):
                assert not receipt["ok"] and not dest.exists(), (case, receipt)
                return
            assert receipt.get("platformWrites") == 0 and receipt.get("reportFile"), (case, receipt)
            with call_log.open("rb") as stream:
                stream.seek(offset)
                one_run = [json.loads(line) for line in stream]
            detail_reads = [(profile, p["productId"]) for _, url, profile, p in one_run if url.endswith("/products/{productId}")]
            assert detail_reads == [("fixture-source", 701), ("fixture-target", 802)], (case, detail_reads)
            report = json.loads(Path(receipt["reportFile"]).read_text(encoding="utf8"))
            assert (report["sourceProductId"], report["targetProductId"]) == ("701", "802")
            assert report["consumerPageStatus"] == "unchecked"
            if "--target-image-baseline" not in extra:
                assert report["targetImageBaseline"] == "not-provided"
            assert Path(receipt["csvFile"]) == dest
            with dest.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            assert [r["sourceSkuId"] for r in report["rows"]] == [r["sourceSkuId"] for r in rows]
            return report, rows

        if contract is not None:
            contract(compare, state, tool)
            assert {p.name: p.read_bytes() for p in history.iterdir()} == before
            return
        warehouses, rows = compare("stock-locations")
        assert warehouses["matchedSkuCount"] == 4 and len(rows) == 4
        multi, duplicate, negative, store = rows
        targets = json.loads(multi["targetServiceRows"])
        assert [(x["warehouseId"], x["stockNum"], x["reserveNum"], x["orderBookingNum"]) for x in targets] == [
            (29, -3, 2, 1), (35, 7, 2, 1)]
        assert multi["targetServiceStock"] == "" and multi["stockServiceStatus"] == "needs-evidence"
        assert multi["priceStatus"] == "verified" and multi["targetServiceBasis"] == "location-rows-only"
        assert duplicate["targetServiceBasis"] == "conflicting-location" and not duplicate["targetServiceStock"]
        assert (negative["sourceServiceStock"], negative["targetServiceStock"], negative["stockServiceStatus"]) == ("-2", "-4", "different")
        assert (negative["sourceDetailStock"], negative["targetDetailStock"], negative["detailStockStatus"]) == ("-5", "-3", "different")
        assert json.loads(store["targetServiceRows"])[0]["storeId"] == 7 and store["stockServiceStatus"] == "needs-evidence"
        page, rows = compare("stock-page")
        assert all(r["targetServiceBasis"] == "partial-response" and not r["targetServiceStock"] and
                   json.loads(r["targetServiceRows"]) for r in rows)
        assert page["stockServiceRequests"]["target"][0]["paginationData"]["totalItems"] == 6
        chunks, rows = compare("stock-chunk")
        assert len(rows) == 32 and sum(r["targetServiceBasis"] == "request-failed" for r in rows) == 20
        assert sum(r["stockServiceStatus"] == "verified" for r in rows) == 12
        assert [r["status"] for r in chunks["stockServiceRequests"]["target"]] == ["request-failed", "received"]
        match, csvrows = compare("match")
        assert [(r["sourceSkuId"], r["targetSkuId"]) for r in csvrows] == [(str(x[0]), str(x[1])) for x in ITEMS]
        assert csvrows[1]["targetUrl"] == "https://item.jd.com/806.html"
        assert csvrows[1]["merchantSkuStatus"] == csvrows[1]["priceStatus"] == "different"
        assert all(r["stockServiceStatus"] == "verified" for r in csvrows)
        assert match["checks"][0]["source"] == ["Walnut", "Ash"]
        axes = match["targetSaleValues"]["axes"]
        assert [(a["dimension"], a["attrId"]) for a in axes] == [(1, "51"), (2, "62")]
        assert [(v["valueId"], v["displayName"]) for v in axes[0]["values"]] == [("12-51-0", "Walnut"), ("12-51-1", "Ash")]
        assert axes[0]["orderedValueIds"] == ["12-51-0", "12-51-1"] and match["merchantGrouping"]["status"] == "not-requested"
        unchanged, _ = compare("retained-target-images", ["--source-sku-id", "907", "--target-sku-id", "808"])
        assert unchanged["ok"] and unchanged["targetSelectedSkuId"] == "808"
        assert any(r["targetLogo"] != r["sourceLogo"] for r in unchanged["rows"])
        assert all(r["targetFirstImage"].startswith("jfs/target-only/") and r["sourceFirstImage"]
                   for r in unchanged["rows"])
        baseline = Path(unchanged["reportFile"])
        digest = sha256(baseline.read_bytes()).hexdigest()
        images, _ = compare("target-image-same", ["--target-image-baseline", str(baseline)])
        assert images["ok"] and images["targetImageBaseline"] == "verified"
        proof = images["targetImageComparison"]
        assert proof["baselineSha256"] == digest and proof["checkedAt"] == unchanged["checkedAt"]
        assert Path(proof["baselineFile"]) == baseline
        changed, _ = compare("target-image-change", ["--target-image-baseline", str(baseline)])
        assert not changed["ok"] and changed["targetImageBaseline"] == "different"
        slots = {r["targetSkuId"]: (r["logoStatus"], r["firstImageStatus"]) for r in changed["targetImageComparison"]["rows"]}
        assert slots == {"808": ("verified", "different"), "806": ("verified", "different"),
                         "801": ("different", "verified"), "809": ("verified", "verified")}
        # An independent synthetic comparison receipt for another product cannot stand in for this target.
        from uuid import uuid4
        wrong_file = baseline.parent.parent / uuid4().hex / "comparison.json"
        wrong_file.parent.mkdir()
        save(wrong_file, {**unchanged, "targetProductId": "899", "reportFile": str(wrong_file)})
        compare("wrong-baseline", ["--target-image-baseline", str(wrong_file)])
        assert sha256(baseline.read_bytes()).hexdigest() == digest
        swapped, _ = compare("swapped")
        assert swapped["checks"][0]["status"] == "different"
        ambiguous, rows = compare("ambiguous")
        row = next(r for r in rows if r["sourceSkuId"] == "706")
        assert ambiguous["matchedSkuCount"] == 3 and row["pairReason"] == "target-specifications-not-unique"
        assert not row["targetSkuId"] and not row["targetUrl"]
        missing, rows = compare("before-addition")
        assert missing["matchedSkuCount"] == 6 and len(rows) == 32
        assert missing["skuCountShortfall"] == missing["confirmedAbsentSourceSkuCount"] == 26
        assert [int(r["sourceSkuId"]) for r in rows] == list(range(1000, 1032))
        assert all(r["sourceUrl"] and not r["targetUrl"] and not r["targetSkuId"] for r in rows[6:])
        interior, _ = compare("missing-interior")
        axis = interior["checks"][0]
        assert axis["missingFromTarget"] == ["Finish 4", "Finish 11"] and not axis["extraInTarget"]
        assert len(axis["commonSourceOrder"]) == 30 and axis["commonRelativeOrder"] == "verified"
        after, rows = compare("after-addition", ["--target-image-baseline", missing["reportFile"]])
        assert after["matchedSkuCount"] == 32 and len(rows) == 32
        assert sum(r["detailStockStatus"] == "different" for r in rows[6:]) == 18
        assert all(r["targetDetailStock"] == "0" and r["targetServiceStock"] == "" and
                   r["stockServiceStatus"] == "needs-evidence" for r in rows[6:])
        assert all(r["targetLogoBaselineStatus"] == r["targetFirstImageBaselineStatus"] == "needs-evidence" for r in rows[6:])
        gap, rows = compare("source-missing-order")
        assert gap["skuLinkOrder"]["status"] == "needs-evidence" and all(not r["sourceOrder"] for r in rows)
        sparse, rows = compare("sparse")
        assert sparse["skuLinkOrder"]["status"] == "source-sale-value-order"
        assert [r["sourceSkuId"] for r in rows] == ["57", "96", "18", "41"]
        blocked, rows = compare("sparse-blocked")
        assert blocked["skuLinkOrder"]["status"] == "needs-evidence" and all(not r["sourceOrder"] for r in rows)
        renamed, rows = compare("alias-rewritten")
        assert renamed["status"] == "needs-evidence" and renamed["skuCountShortfall"] == renamed["confirmedAbsentSourceSkuCount"] == 0
        assert renamed["unmatchedSourceSkuCount"] == renamed["unmatchedTargetSkuCount"] == 2
        assert set(renamed["unmatchedTargetStocks"]) == set(renamed["unmatchedTargetSkuIds"])
        assert sum(r["pairStatus"] == "unverified" and not r["targetUrl"] for r in rows) == 2
        # One classification is continuous while another on the same axis is interleaved.
        def rule(name, key):
            groups = [{"label": str(label), "valueIds": [str(1200 + n) for n in range(32) if key(n) == label]}
                      for label in (0, 1)]
            return {"name": name, "dimension": 1, "attrId": "51", "groups": groups}
        grouping = {"targetShopId": "12", "targetVenderId": "112", "targetProductId": "802", "rules": [
            rule("pack", lambda n: n // 16), rule("family", lambda n: n % 2)]}
        grouping_file = state / "groups.json"
        save(grouping_file, grouping)
        grouped, _ = compare("grouped", ["--grouping-file", str(grouping_file)])
        assert not grouped["ok"] and grouped["checks"][0]["status"] == "verified"
        assert [r["status"] for r in grouped["merchantGrouping"]["rules"]] == ["verified", "different"]
        grouping["rules"].pop()
        grouping["rules"][0]["groups"][1]["valueIds"].pop()
        save(grouping_file, grouping)
        unclassified, _ = compare("unclassified", ["--grouping-file", str(grouping_file)])
        assert not unclassified["ok"] and unclassified["merchantGrouping"]["status"] == "needs-evidence"
        assert unclassified["merchantGrouping"]["classificationBasis"] == "declared-value-ids"
        for case in ("wrong-product", "other-shop", "wrong-scope-stock"):
            compare(case)
        compare("repeat-selection", ["--source-product-id", "702"])
        compare("wrong-link", ["--target-sku-id", "88888"])
        assert {p.name: p.read_bytes() for p in history.iterdir()} == before
        assert not (state / "work/shop-copies").exists()
        calls = [json.loads(line) for line in (tool / "calls.jsonl").read_text(encoding="utf8").splitlines()]
        assert calls and all(method == "GET" for method, _, _, _ in calls)
        assert {p["productId"] for _, url, _, p in calls if url.endswith("/products/{productId}")} == {701, 802}
        print(json.dumps({"readOnlyExisting": True, "fullSourceRows": 32, "matchedBefore": 6, "missingBefore": 26,
                          "matchedAfter": 32, "detailStockDifferences": 18, "serviceStockGaps": 26, "platformWrites": 0}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["invoke"]:
        fixture_cli()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--entry-json", type=json.loads)
        parser.add_argument("--merchant-root", type=Path)
        options = parser.parse_args()
        root = Path(__file__).resolve().parents[1]
        merchant = options.merchant_root
        if not options.entry_json and not merchant and (root / "scripts/merchant.py").is_file():
            merchant = root
        run(root, options.entry_json, merchant)
