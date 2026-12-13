"""Check listing eligibility through the real photo-listing CLI with a synthetic read-only shop."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch


def category(cid, parent, level, name, leaf=False):
    return {"categoryId":cid, "parentCategoryId":parent, "categoryLevel":level,
            "categoryName":name, "leafFlag":leaf, "selectableFlag":leaf}


def fake_official():
    args = sys.argv[1:]
    def argument(flag):
        return args[args.index(flag)+1]

    directory = Path(sys.argv[0]).resolve().parent
    case = (directory/"scenario").read_text(encoding="utf8")
    method, path = argument("--method"), argument("--url")
    params = json.loads(argument("--params")) if "--params" in args else {}
    with (directory/"calls.jsonl").open("a", encoding="utf8") as log:
        log.write(json.dumps({"method":method,"path":path,"params":params})+"\n")
    assert method == "GET" and argument("--profile") == "fixture-eligibility"
    response = {"success":True}
    if path.endswith("/venderinfo"):
        response["data"] = {"venderId":181, "shopBaseInfo":{"shopId":81, "shopName":"Fixture POP", "type":0, "status":1}}
    elif path.endswith("/vender-categories"):
        if case == "category-timeout":
            time.sleep(10)
        parents = params["categoryIdList"]
        assert isinstance(parents,list) and all(type(i) is int for i in parents), params
        if case != "parent-only":
            assert (params["sceneType"],parents) in [(3,[0]),(1,[41]),(1,[41,42])], params
        rows = [category(10,0,1,"通讯"), category(20,10,2,"移动设备"), category(30,20,3,"手机配件",True)]
        if case not in ("phone-only","specified-leaf-not-authorized"):
            rows += [category(11,0,1,"家庭用品"), category(21,11,2,"清洁用品"), category(31,21,3,"纸制品"),
                     category(41,31,4,"抽纸",True)]
        if case == "same-name":
            rows += [category(22,11,2,"旅行用品"), category(32,22,3,"便携纸制品"), category(42,32,4,"抽纸",True)]
        elif case == "parent-only":
            assert params["sceneType"] in (2,3) and all(i in (0,11,21,31) for i in parents), params
            rows = [r for r in rows if r["categoryId"] in (11,21,31,41) and r["parentCategoryId"] in parents]
        if params["sceneType"] == 1:
            if case == "batch":
                rows.append(category(42,31,4,"便携抽纸",True))
            rows = [r for r in rows if r['categoryId'] in parents]
        response["data"] = rows
        if case == "category-error":
            response = {"success":False,"errorList":[{"errorCode":"503","message":"fixture unavailable"}]}
        elif case == "schema-error":
            response["data"] = {"unrecognizedResultShape":rows}
        elif case == "partial-tree":
            response["paginationData"] = {"totalItems":len(rows)+10,"hasNextPage":True}
    elif path.endswith("/vender-brands"):
        assert int(params["categoryId"]) == 31, params
        query, page = int(params["queryType"]), int(params.get("page",1))
        assert int(params.get("pageSize",20)) <= 20, params
        target = {"brandId":766, "brandName":"合成牌", "brandZhName":"合成牌"}
        rows = []
        if case in ("authorized","parent-only","last-page-failed","batch") or (case == "optional-only" and query == 2):
            # Distinct near matches keep the exact requested brand on page two.
            rows = [{"brandId":660+i, "brandName":"合成牌"+str(i)} for i in range(20)] + [target]
        elif case.startswith("brandless-") and query == 2:
            rows = [{"brandId":-1,"brandName":"无品牌"}]
        count = len(rows)
        size = int(params.get("pageSize",20))
        response.update(data=rows[(page-1)*size:page*size],
                        paginationData={"currentPage":page,"pageSize":size,"totalItems":count})
        if case == "last-page-failed" and page >= 2:
            response = {"success":False,"errorList":[{"errorCode":"503","message":"fixture interrupted"}]}
    elif path.endswith("/product-schemas"):
        assert case.startswith("brandless-") and int(params["lastCategoryId"]) == 41, (case,params)
        options = [{"value":"-1","label":"无品牌"}] if case == "brandless-allowed" else []
        schema = {"componentList":[{"componentCode":"WareBrand","optionsValueList":options}]}
        response["data"] = [json.dumps(schema,ensure_ascii=False)]
    else:
        raise AssertionError(f"Unexpected platform route {method} {path}")
    print(json.dumps(response))


def run(root, prefix=None):
    import pop_copy_contract

    with tempfile.TemporaryDirectory(prefix="pop-eligibility-") as directory:
        state = Path(directory).resolve()
        tool = state/"tools/fixture"
        tool.mkdir(parents=True)
        with patch.object(pop_copy_contract,"__file__",str(Path(__file__).resolve())):
            cli = pop_copy_contract.cli_double(tool)
        official = {"root":"tools/fixture","executable":cli.name,"executableSha256":sha256(cli.read_bytes()).hexdigest()}
        (state/"tools/official.json").write_text(json.dumps(official),encoding="utf8")
        env = {**os.environ,"HEIDENG_MERCHANT_HOME":str(state),"HEIDENG_POP_HOME":str(state),
               "JDO_CLI_PATH":str(cli),"PYTHONUTF8":"1","PYTHONIOENCODING":"utf-8"}
        if (root/"scripts/merchant.py").is_file():
            skills = state/"skills"
            subprocess.run([sys.executable,str(root/"install.py"),"--skills-dir",str(skills),"--state",str(state),
                            "--offline","--no-auto-update"],env=env,capture_output=True,check=True,timeout=180)
            prefix = [sys.executable,str(skills/"heideng-ops-agent-merchant/scripts/merchant.py"),
                      "--state",str(state),"run","photo-listing","--"]
        elif prefix is None:
            prefix = [sys.executable,str(root/"scripts/photo_listing.py")]
        config = state/"shop.json"
        config.write_text(json.dumps({"store":{"profile":"fixture-eligibility","shopName":"Fixture POP",
                                               "venderId":181,"shopId":81}}),encoding="utf8")
        args = ["eligibility","--profile","fixture-eligibility","--store-config",str(config)]
        outcomes = []

        def check(case, expected, *flags):
            (tool/"scenario").write_text(case,encoding="utf8")
            log = tool/"calls.jsonl"
            log.unlink(missing_ok=True)
            result = subprocess.run([*prefix,*args,*flags],env=env,capture_output=True,text=True,
                                    encoding="utf8",errors="replace",timeout=120)
            try:
                receipt = json.loads(result.stdout)
            except ValueError as exc:
                raise AssertionError((case,result.returncode,result.stdout[-1000:],result.stderr[-1000:])) from exc
            assert receipt["status"] == expected, (case,receipt)
            assert receipt["platformWrites"] == 0, (case,receipt)
            calls = [json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
            assert calls and all(c["method"] == "GET" for c in calls), (case,calls)
            categories = [c for c in calls if c["path"].endswith("/vender-categories")]
            if case == "parent-only":
                visited = [i for req in categories for i in req["params"]["categoryIdList"]]
                assert visited == [0,11,21,31], (case,calls)
            else:
                assert len(categories) == 1, (case,calls)
            outcomes.append(case)
            return receipt, [c["params"] for c in calls if c["path"].endswith("/vender-brands")]

        # A host may supply product-evidence terms. No particular store, product or synonym is built into the tool.
        found, calls = check("authorized","category-brand-verified","--term","面巾纸","--term","抽纸","--brand","合成牌")
        assert found["category"]["status"] == "authorized-leaf" and found["brand"]["status"] == "authorized-brand"
        assert any(int(q["queryType"]) == 1 and int(q["page"]) == 2 for q in calls), calls
        subtree, _ = check("parent-only","category-brand-verified","--term","抽纸","--brand","合成牌")
        assert int(subtree["category"]["selected"]["categoryId"]) == 41 and int(subtree["brand"]["thirdCategoryId"]) == 31
        for case,result in (("phone-only","no-matching-authorized-leaf"),("category-error","category-unverified"),
                            ("schema-error","category-unverified"),("partial-tree","category-unverified"),
                            ("same-name","category-candidates")):
            category_receipt, brands = check(case,result,"--term","抽纸","--brand","合成牌")
            assert not brands, (case,brands)
            if case == "phone-only":
                assert category_receipt["handoff"]["kind"] == "category-scope-check", category_receipt
            if case == "same-name":
                paths = {tuple(step["categoryId"] for step in leaf["path"]) for leaf in category_receipt["category"]["candidates"]}
                assert paths == {(11,21,31,41),(11,22,32,42)}, category_receipt
        specific, brands = check("specified-leaf-not-authorized","category-unverified","--category-id","41")
        assert not brands and specific["handoff"]["kind"] == "lookup-retry", specific
        batch=state/'batch.json'
        batch.write_text(json.dumps(dict(shopId="81",venderId="181",rows=[
            dict(categoryId=cid,brandName="合成牌") for cid in [41,42,41,42]])),encoding='utf-8')
        group,calls=check("batch","batch-checked","--batch-json",str(batch))
        assert group["shopRechecked"] and len(group["results"]) == 4 and len(calls) == 2, group
        assert group["lookupRequests"] == {"categoryChecks":1,"authorizedBrandPages":2}, group
        timeout, brands = check("category-timeout","category-unverified","--term","抽纸","--brand","合成牌",
                                "--timeout-seconds","2.5")
        assert not brands and timeout.get("reason") == "read-timeout", timeout
        no_brand_claim, brands = check("no-brand-input","authorized-leaf","--category-id","41")
        assert not brands and no_brand_claim["brand"]["status"] == "not-requested", no_brand_claim
        pending, calls = check("optional-only","brand-authorization-required","--category-id","41",
                               "--brand","合成牌","--application-id","fixture-original")
        assert pending.get("handoff") and "fixture-original" in json.dumps(pending["handoff"]), pending
        assert {int(q["queryType"]) for q in calls} == {1,2}, calls
        missing, _ = check("unseen","brand-not-found-in-shop-scope","--category-id","41","--brand","合成牌")
        assert missing["handoff"]["kind"] == "brand-directory-check", missing
        unknown, _ = check("last-page-failed","brand-unverified","--category-id","41","--brand","合成牌")
        assert unknown["brand"]["status"] == "brand-unverified", unknown
        for case, expected in (("brandless-allowed","brandless-option-verified"),
                               ("brandless-unsupported","brandless-option-unverified")):
            status = "category-brand-verified" if case == "brandless-allowed" else expected
            brandless, _ = check(case,status,"--category-id","41","--brand","无品牌")
            assert brandless["brand"]["status"] == expected, brandless
        print(json.dumps({"cases":outcomes,"platformWrites":0}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["invoke"]:
        fake_official()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[1])
        parser.add_argument("--entry-json",type=json.loads)
        options = parser.parse_args()
        run(options.root.resolve(),options.entry_json)
