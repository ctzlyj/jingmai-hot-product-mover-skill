"""Drive configure-details through the normal CLI. All products and the editor are synthetic."""
from contextlib import contextmanager, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import top_sku_aggregation as agg
import top_sku_draft_details as editor
from test_top_sku_aggregation import FakeJm, make_source, write_workspace


class DraftTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        products = {'101': make_source(101), '102': make_source(102, price='29.90')}
        self.root, self.cfg = write_workspace(folder.name, products, prices=['19.90', '29.90'])
        self.config = self.root / 'task_config.json'
        self.values = {}
        rows = []
        for i, item in enumerate(self.cfg['topSkus']):
            sid = [902, 403][i]
            detail = {'desc': f'<p>PC-{sid}</p>', 'mobileDesc': f'<p>MB-{sid}</p>'}
            self.values[sid] = detail
            products[str(item['pid'])]['skuList'][0]['productDetailDesc'] = detail
            rows.insert(0, {'skuId': sid, 'saleAttrs': [{'attrName': '颜色', 'attrValueAlias': item['spec']}],
                            'priceInfo': {'jdPrice': item['price']}, 'productDetailDesc': {}})
        agg._atomic_json(self.root / 'source_applies.json', products)
        result = agg.build(self.config)
        self.digest = result['checklistHash']
        manifest_path = self.root / 'aggregate_manifest.json'
        manifest = agg._read_json(manifest_path)
        manifest['applyId'] = '854'
        agg._atomic_json(manifest_path, manifest)
        agg.save_state(self.root, {'state': 'CREATED', 'applyId': '854', 'checklistHash': self.digest,
                                   'venderId': self.cfg['venderId']})
        self.rows = rows
        self.jm = FakeJm(apply_detail={'productInfo': {'productId': 678}, 'skuList': rows,
                                      'material': {'mainImages': [{'imageInfoList': [{}]*5}]}},
                         products=[{'productId': 678, 'productStatus': 105}])
        old_get = self.jm.get
        def get(skill, url, params):
            value = old_get(skill, url, params)
            if 'venderinfo' in url:
                value['data']['shopBaseInfo']['shopId'] = 13
            return value
        self.jm.get = get
        self.jm.mark_jdo_store_verified = lambda *args: None
        self.jm.recheck_verified_jdo_store = lambda: {'shopId': 13}
        self.mock = patch.object(agg, 'load_mover', return_value=self.jm)
        self.mock.start()
        self.addCleanup(self.mock.stop)

    def command(self, confirm=True):
        args = ['configure-details', '--config', str(self.config)]
        if confirm:
            args += ['--confirm', self.digest]
        output = io.StringIO()
        with redirect_stdout(output):
            code = agg.main(args)
        return code, json.loads(output.getvalue())

    def test_swapped_equal_length_and_missing_mobile(self):
        for row in self.rows:
            other = 902 if row['skuId'] == 403 else 403
            row['productDetailDesc'] = dict(self.values[other])
        self.assertFalse(agg.verify(self.config)['checks']['skuDetailPerSku'])
        self.assertEqual({r['pc'] for r in agg.verify(self.config)['skuDetailRows']}, {'different'})
        for row in self.rows:
            row['productDetailDesc'] = {'desc': self.values[row['skuId']]['desc']}
        self.assertEqual({r['mobile'] for r in agg.verify(self.config)['skuDetailRows']}, {'missing'})
        self.assertEqual(self.command(False)[1]['status'], 'pending-details')
        self.jm.products[0]['productStatus'] = 103
        self.assertEqual(self.command()[1]['status'], 'needs-evidence')

    def test_exact_content_and_unknown_save_are_idempotent(self):
        calls = []
        @contextmanager
        def page(*args, **kwargs):
            yield object()
        def edit(_, args, jobs, save):
            self.assertEqual(args.apply_id, '854')
            self.assertEqual({int(j['skuId']): {'desc': j['pc'], 'mobileDesc': j['mobile']} for j in jobs}, self.values)
            save()
            calls.append('save')
            raise TimeoutError()
        with patch.object(editor, 'authorized_page', page), patch.object(editor, '_edit', edit):
            self.assertEqual(self.command()[1]['status'], 'awaiting-readback')
            self.assertEqual(self.command()[1]['draftSaves'], 0)
            for row in self.rows:
                row['productDetailDesc'] = self.values[row['skuId']]
            self.assertEqual(self.command(), (0, {'applyId': '854', 'status': 'verified', 'draftSaves': 0}))
        self.assertEqual(calls, ['save'])

    def test_concurrent_unrelated_change_or_wrong_application_blocks_save(self):
        @contextmanager
        def page(*args, **kwargs):
            yield object()
        def edit(_, args, jobs, save):
            self.rows[0]['stockInfo'] = {'stockNum': 999}
            save()
        with patch.object(editor, 'authorized_page', page), patch.object(editor, '_edit', edit):
            self.assertEqual(self.command()[1]['draftSaves'], 0)
        self.assertFalse((self.root / 'configure-details-state.json').exists())
        self.jm.apply_detail['applyInfo'] = {'applyId': 77}
        self.assertEqual(self.command()[1]['status'], 'needs-evidence')

    def test_visible_editor_in_local_browser(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest('Playwright optional for the authorized editor')
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(channel='chrome', headless=True)
            # The isolated Playwright context closes on test exit.
            page = browser.new_page()
            rows = ''.join(f'<tr><td>{r["saleAttrs"][0]["attrValueAlias"]}</td>'
                           f'<td>{self.rows[1-i]["saleAttrs"][0]["attrValueAlias"]}</td>'
                           f'<td>{r["skuId"]}</td><td><button onclick="edit({r["skuId"]})">去修改</button></td></tr>'
                           for i, r in enumerate(self.rows))
            html = """<meta charset=utf-8><a class=wares-pop-publish-to-setting onclick="panel.hidden=false">去设置</a>
              <section class=jd-overlay id=panel hidden><label class=jd-checkbox><input type=checkbox>商品描述</label>
              <button onclick="panel.hidden=true;listing.hidden=false">保存</button></section>
              <table id=listing hidden><thead><tr><th>颜色</th><th>短标题</th><th>SKU编号</th><th>商品描述</th></tr></thead><tbody>""" + rows + """</tbody></table><div class="jd-drawer open" id=drawer hidden>
              <button onclick="tab('pc')">电脑端</button><button onclick="tab('mobile')">手机端</button>
              <button>代码编辑</button><textarea id=content></textarea><button onclick="commit()">确定</button></div>
              <div class=btn-box-content><button onclick="sendSaved(data)">保存</button>
              <button onclick="throw Error('unexpected publish')">提交并上架</button></div>
              <script>let data={},sid,mode; function edit(s){sid=s;data[s]||={};mode='pc';drawer.hidden=false;content.value=''}
              function tab(m){data[sid][mode]=content.value;mode=m;content.value=data[sid][m]||''}
              function commit(){data[sid][mode]=content.value;drawer.hidden=true}</script>"""
            page.route('**/*', lambda route: route.fulfill(body=html, content_type='text/html; charset=utf-8'))
            saves = []
            def save(data):
                saves.append(data)
                for row in self.rows:
                    content = data[str(row['skuId'])]
                    row['productDetailDesc'] = {'desc': content['pc'], 'mobileDesc': content['mobile']}
            page.expose_function('sendSaved', save)
            @contextmanager
            def provider(args, shop, purpose):
                self.assertEqual((shop['shopId'], purpose), (13, 'product-edit'))
                page.goto(args.expected_editor_url)
                yield page
            self.jm.authorized_workbench_page = provider
            self.assertEqual(self.command()[1]['status'], 'verified')
            self.assertEqual(len(saves), 1)
            self.assertEqual(self.command()[1]['draftSaves'], 0)
            browser.close()
