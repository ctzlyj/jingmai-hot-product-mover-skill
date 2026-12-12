import io
import json
import random
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import jdo_listing_mvp as listing
from pop_copy.original_application import application_stage, read_rejection


PRODUCT = {"productId": 551, "categoryDTO": {"lastCategoryId": 123}, "saveActionType": 0}
STORE = {"profile": "fixture-shop", "venderId": 1, "shopName": "fixture", "shopId": 2}
POST = {"url": "/rest/sp-product/v0/product-applies", "method": "POST", "skill_id": "jdo-product-publish", "yes": True}


def body(*, identity=True, mapping="42", sku_id=225):
    fields = [{"componentCode": "SkuId", "value": sku_id}] if identity else []
    if identity:
        fields.append({"componentCode": "SkuUUid", "value": str(sku_id)})
    fields.append({"componentCode": "VenderCategoryValue", "value": [{
        "componentCode": "sale-prop-1", "properties": [{"key": "mappingId", "value": mapping}],
    }]})
    return {"productApplyDTO": PRODUCT, "schema": [{"componentCode": "SKUS", "value": [{"value": fields}]}]}


class EditGuardTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(listing, "_VERIFIED_JDO_STORE", STORE))
        self.enterContext(patch.object(listing, "_ACTIVE_JDO_PROFILE", STORE["profile"]))
        self.enterContext(patch.object(listing, "recheck_verified_jdo_store"))
        self.invoke = self.enterContext(patch.object(listing, "_invoke_with_official_cli"))
        self.get = self.enterContext(patch.object(listing, "get"))
        self.detail = {"data": {"productInfo": {"productId": 551, "categoryDetail": {"lastCategoryId": 100}},
                                "skuList": [{"skuId": 225}]}}
        self.template = {"data": [json.dumps(body()["schema"])]}

    def test_exact_existing_ids_and_nonempty_mapping_are_required(self):
        for mapping in ("", None, False):
            with self.subTest(mapping=mapping), self.assertRaisesRegex(listing.JdoError, "mappingId"):
                listing.run_jdo_large(body_text=json.dumps(body(mapping=mapping)), **POST)
        self.get.side_effect = [self.detail, self.template]
        with self.assertRaisesRegex(listing.JdoError, "不属于原商品"):
            listing.run_jdo_large(body_text=json.dumps(body(sku_id=444)), **POST)
        self.invoke.assert_not_called()

    def test_missing_template_id_needs_second_confirmation_bound_to_body(self):
        self.get.side_effect = lambda _skill, url, _: (
            {"data": [json.dumps(body(identity=False)["schema"])]} if "product-schemas" in url else self.detail
        )
        request = json.dumps(body())
        with self.assertRaises(listing.JdoError) as stopped:
            listing.run_jdo_large(body_text=request, **POST)
        code = re.search(r"--confirm-sku-rebuild ([a-f0-9]{64})", str(stopped.exception))[1]
        with self.assertRaisesRegex(listing.JdoError, "二次"):
            listing.run_jdo_large(body_text=request + " ", confirm_sku_rebuild=code, **POST)
        self.invoke.assert_not_called()
        listing.run_jdo_large(body_text=request, confirm_sku_rebuild=code, **POST)
        self.assertEqual(self.invoke.call_args.kwargs["body"], request)

    def test_guard_failure_does_not_reserve_the_only_dispatch(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "edit.json"
            source.write_text(json.dumps(body(mapping="")), encoding="utf-8")
            with self.assertRaisesRegex(listing.JdoError, "mappingId"):
                listing.submit_product_once(source, source.with_name("accepted.json"))
            self.assertFalse(source.with_name("edit.submit-state.json").exists())
        self.invoke.assert_not_called()


class ReceiptAndUploadTests(unittest.TestCase):
    def test_audit_and_live_status_require_their_own_evidence(self):
        self.assertEqual(application_stage({"applyId": "34", "draftComputeStatus": 1}), "submitted")
        self.assertEqual(application_stage({"draftComputeStatus": 2}, online_verified=True), "audit-passed")
        self.assertEqual(application_stage({"draftComputeStatus": 2, "violationCount": 0}), "audit-passed")
        self.assertEqual(application_stage({"draftComputeStatus": 2, "violationCount": "0"}, online_verified=True),
                         "online-effective")
        self.assertEqual(application_stage({"draftComputeStatus": 3}, online_verified=True), "rejected")
        for product in ({"productStatusNew": "103"}, {"productStatus": 103},
                        {"productStatus": {"productStatusNew": "103"}}):
            self.assertEqual(listing.product_status_code(product), 103)
        self.assertEqual(listing.product_status_code({"productStatusNew": 105, "productStatus": 103}), 105)

    def test_rejection_scope_keeps_pop_compliance_parameters(self):
        detail = {"productInfo": {"productId": 551}, "applyInfo": {"applyId": "123", "draftComputeStatus": 3}}
        with patch.object(listing, "get", return_value={"data": []}) as call:
            result = read_rejection(551, apply_id=123, detail=detail)
        self.assertEqual(result["applyId"], "123")
        self.assertEqual(call.call_args.args[2]["queryScene"], "pop")
        self.assertEqual(call.call_args.args[2]["sourceLabel"], 1001)

    def test_rejection_requires_both_product_and_application_identity(self):
        for pid, fields in ((551, {}), (551, {"applyId": None}), (551, {"applyId": ""}),
                            (551, {"applyId": 456}), (552, {"applyId": 123})):
            detail = {"productInfo": {"productId": pid}, "applyInfo": {"draftComputeStatus": 3, **fields}}
            with self.subTest(pid=pid, fields=fields), patch.object(listing, "get", return_value={"data": []}) as get:
                self.assertIsNone(read_rejection(551, apply_id="123", detail=detail))
                get.assert_not_called()

    def test_product_only_rejection_keeps_unbound_reason_separate(self):
        detail = {"productInfo": {"productId": 551}, "applyInfo": {"draftComputeStatus": 3, "auditReason": "fixture"}}
        with patch.object(listing, "get", return_value={"data": []}):
            result = read_rejection(551, detail=detail)
        self.assertNotIn("applyId", result)
        self.assertNotIn("auditReason", result)
        self.assertEqual(result["latestProductReview"]["auditReason"], "fixture")
        self.assertFalse(result["latestProductReview"]["originalApplicationVerified"])

    def test_oversized_opaque_upload_preserves_geometry_and_original(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "search.png"
            size = 1200, 1600
            Image.frombytes("RGB", size, random.Random(42).randbytes(size[0] * size[1] * 3)).save(path)
            original = path.read_bytes()
            self.assertGreater(len(original), listing.MAX_IMAGE_BYTES)
            self.assertEqual(listing.validate_image({"role": "search_main"}, path)[0], [])
            name, result = listing.prepare_upload_image(path)
            self.assertEqual(name, "search.jpg")
            self.assertLess(len(result), listing.MAX_IMAGE_BYTES)
            with Image.open(io.BytesIO(result)) as ready:
                self.assertEqual(ready.size, size)
                self.assertEqual(ready.format, "JPEG")
            self.assertEqual(path.read_bytes(), original)

    def test_optimized_transparent_upload_does_not_flatten_alpha(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "transparent.png"
            image = Image.new("RGBA", (512, 512), (90, 40, 70, 118))
            image.save(path, compress_level=0)
            with patch.object(listing, "MAX_IMAGE_BYTES", 100_000):
                name, result = listing.prepare_upload_image(path)
            self.assertEqual(name, path.name)
            with Image.open(io.BytesIO(result)) as ready:
                self.assertEqual(ready.getpixel((0, 0)), (90, 40, 70, 118))
