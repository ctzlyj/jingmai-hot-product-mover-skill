"""Invoke the listing transport with synthetic output only."""
from pathlib import Path
import importlib
import os
import json
import sys
import unittest
from unittest.mock import patch
from subprocess import CompletedProcess

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'mature/listing' if (ROOT/'mature/listing').is_dir() else ROOT


class ListingReceipt(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.object(sys,"path",[str(BASE/'scripts'),*sys.path]))
        sys.modules.pop("jdo_listing_mvp",None)
        self.cli=importlib.import_module("jdo_listing_mvp")
        self.enterContext(patch.dict(os.environ,JDO_CLI_PATH=sys.executable))
        self.cli.configure_jdo_profile('fixture-read')

    def invoke(self, stdout, stderr=b"", code=0):
        reply=CompletedProcess([],code,stdout,stderr)
        with patch.object(self.cli.subprocess,'run',return_value=reply) as call:
            result=self.cli.get("jdo-product-status","/rest/sp-product/v0/products",{"keyword":'中文 "测试" & 空格'})
            args=call.call_args.args[0]
            self.assertFalse(call.call_args.kwargs.get("shell"))
            self.assertEqual(json.loads(args[args.index("--params")+1])["keyword"],'中文 "测试" & 空格')
            return result

    def test_unicode_receipts_and_diagnostic_stream(self):
        text='{"success":true,"data":{"name":"测试商品"}}'
        for charset in ("utf-8-sig","gb18030"):
            with self.subTest(charset=charset):
                self.assertEqual(self.invoke(text.encode(charset),b"Warning: synthetic")["data"]["name"],"测试商品")

    def test_ambiguous_envelopes_never_pass(self):
        for raw in ['[]','null','{"success":"false"}','{"success":true,"errorList":[{"code":"101000"}]}',
                    '{"success":false,"success":true}', '{"success":true,"data":{"n":NaN}}',
                    '{"success":true}{"success":false}', 'HTTP 503: {"success":true}']:
            with self.subTest(raw=raw), self.assertRaises(self.cli.JdoError):
                self.cli.parse_response(raw)
        for err,code in [(b'',1),(b'{"success":false}',0)]:
            with self.subTest(code=code), self.assertRaises(self.cli.JdoError):
                self.invoke(b'{"success":true}',err,code)

    def test_existing_rejection_preserves_code(self):
        with self.assertRaises(self.cli.JdoError) as caught:
            self.invoke(b'{"success":false,"errorList":[{"code":"1234567"}]}',code=1)
        self.assertEqual(caught.exception.platform_codes,["1234567"])
        with self.assertRaises(self.cli.JdoError) as unknown:
            self.cli.parse_response('HTTP 502: {"success":false,"errorList":[{"code":"1234567"}]}')
        self.assertFalse(getattr(unknown.exception,"no_partial_results",False))


if __name__=="__main__":
    unittest.main()
