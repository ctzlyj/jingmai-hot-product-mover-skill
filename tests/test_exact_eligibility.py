"""Synthetic POP reads only. Never consult the user's profile or the network."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str((ROOT/'mature/listing' if (ROOT/'mature').exists() else ROOT)/'scripts'))
import listing_eligibility as le

SHOP = dict(shopId="81", venderId="181", profile="fixture")
def cat(cid, parent, level, leaf=True, enabled=True, **extra):
    return dict(categoryId=cid, parentCategoryId=parent, categoryName="类目"+str(cid), categoryLevel=level,
                leafFlag=leaf, selectableFlag=enabled, **extra)

def response(rows, **kw):
    return dict(success=True, data=rows, **kw)


class ExactEligibility(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def get(self, skill, path, p):
        self.assertEqual(skill, le.SKILL)
        self.calls.append((path, p))
        if path == le.CATEGORIES:
            if p["sceneType"] == 3:
                return response([cat(11,0,1,False,subCategories=[
                    cat(22,11,2,False,subCategories=[cat(33,0,3,False,subCategories=[
                        cat(44,0,4,subCategories=None)])])])])
            self.assertEqual(p["sceneType"], 1)
            return response([cat(cid,33,4,enabled=cid!=45) for cid in p["categoryIdList"] if cid!=99])
        self.assertEqual(path, le.BRANDS)
        self.assertEqual(p["categoryId"],33)
        rows=[dict(brandId=77,brandName="演示",authStatus=2)] if p["queryType"] == 1 else []
        return response(rows,paginationData=dict(totalItems=len(rows),currentPage=1))

    def test_supplement_leaf_missing_in_root(self):
        r=le.evaluate(self.get,SHOP,category_id=46,brand_id=77)
        self.assertEqual(r["status"],"category-brand-verified")
        self.assertEqual(self.calls[0][1],dict(sceneType=1,categoryIdList=[46]))
        self.assertEqual(len(self.calls),2)

    def test_nested_official_subcategories(self):
        r=le.evaluate(self.get,SHOP,terms=["类目44"],brand_id=77)
        self.assertEqual(r["status"],"category-brand-verified")
        self.assertEqual([s["categoryId"] for s in r["category"]["selected"]["path"]],[11,22,33,44])
        self.assertEqual(len(self.calls),2)

    def test_absent_not_denied(self):
        r=le.evaluate(self.get,SHOP,category_id=99,brand_id=77)
        self.assertEqual((r["status"],r["handoff"]["kind"]),("category-unverified","lookup-retry"))
        self.assertEqual(len(self.calls),1)

    def test_nonleaf_is_not_a_denial(self):
        def query(*args):
            self.assertEqual(args[1],le.CATEGORIES)
            return response([cat(33,22,3,False,False)])
        result=le.evaluate(query,SHOP,category_id=33,brand_id=77)
        self.assertEqual(result["status"],"category-not-leaf")
        self.assertEqual(result["handoff"]["kind"],"select-category")

    def test_bad_brand_paging(self):
        for meta in [dict(partial=True),dict(totalPages=2),dict(complete=False)]:
            def read(*args):
                result=self.get(*args)
                if args[1]==le.BRANDS:
                    result["paginationData"].update(meta)
                return result
            self.assertEqual(le.evaluate(read,SHOP,category_id=44,brand_id=77)["status"],"brand-unverified")

    def test_scope_and_duplicates(self):
        items=[dict(categoryId=44,brandId=77,applicationId="a"),
               dict(categoryId=46,brandId=77),dict(categoryId=44,brandId=77,applicationId="b"),
               dict(categoryId=45,brandId=77),dict(categoryId=99,brandId=77)]
        r=le.evaluate_batch(self.get,SHOP,dict(shopId="81",venderId="181",rows=items))
        self.assertEqual(r["status"],"batch-needs-evidence")
        self.assertEqual([x["status"] for x in r["results"]],
                         ["category-brand-verified"]*3+["category-not-selectable","category-unverified"])
        self.assertEqual(r["results"][2]["handoff"]["applicationId"],"b")
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.calls[0][1]["categoryIdList"],[44,46,45,99])
        self.assertEqual(r["platformWrites"],0)

    def test_bad_inputs_stop_before_requests(self):
        for rows in ([],[dict(categoryId=1,shopId="999")],[dict(categoryId=True)], [dict(categoryId=1,brandId="abc")]):
            with self.assertRaises(ValueError):
                le.evaluate_batch(self.get,SHOP,dict(shopId="81",venderId="181",rows=rows))
        self.assertFalse(self.calls)

    def test_conflicting_tree_or_partial_brand(self):
        for reply in [response([cat(44,33,4)],hasNext=True),
                      response([cat(44,33,4)],paginationData=dict(totalItems=1,pageNum=2)),
                      response([cat(44,33,4),cat(44,34,4)]),
                      response([cat(33,22,3,False,subCategories=[cat(44,32,4)])])]:
            self.assertEqual(le.evaluate(lambda *a:reply,SHOP,category_id=44)["status"],"category-unverified")
        def partial(skill,path,p):
            ans=self.get(skill,path,p)
            if path==le.BRANDS:
                ans["hasMore"]=True
            return ans
        self.assertEqual(le.evaluate(partial,SHOP,category_id=44,brand_id=77)["status"],"brand-unverified")


if __name__=="__main__":
    unittest.main()
