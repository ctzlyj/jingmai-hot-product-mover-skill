"""Offline, rendered Jingmai UI fixture: the background and add dialog both contain product-code filters."""
import argparse
from contextlib import redirect_stdout
from io import StringIO
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
if (ROOT / 'scripts/merchant.py').is_file():
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / 'mature/listing/scripts'))
    from heideng_merchant import series_membership as series
    from heideng_merchant.state import FileLock
else:
    from pop_copy import series_membership as series
    from pop_copy.shop_copy_command import FileLock

SHOP = {'shopId': '11', 'venderId': '111', 'profile': 'fixture', 'shopName': 'Fixture store'}
ORIGINAL = {'701': 'Existing A', '702': 'Existing B'}
PAGE = r"""<!doctype html><meta charset="utf-8"><header>Fixture store</header>
<section id="tool"><article><strong>搭配购</strong><button>立即使用</button></article>
<article><strong>商品系列管理</strong><button onclick="showList()">立即使用</button></article></section>
<section id="list" hidden><span>系列编码</span><input id="background" placeholder="请输入商品编码">
<table><tr><td>系列ID：840</td><td><button onclick="edit()">编辑</button></td></tr></table></section>
<div role="dialog" id="editor" hidden><h2>编辑系列</h2><button onclick="picker()">添加商品</button>
<table id="members"></table><button onclick="commit()">提交</button></div>
<div role="dialog" id="picker" hidden><h2>选择商品</h2><label>商品编码
<input id="pickCode" placeholder="多个用“,”分隔，支持Excel粘贴"></label>
<button onclick="query()">查询</button><table id="choices"></table><button onclick="choose()">确定</button></div>
<script>
const el = name => document.getElementById(name);
const key = 'fixture-series';
let saved = JSON.parse(localStorage.getItem(key) || '{"701":"Existing A","702":"Existing B"}');
let staged = {};
function showList() {el('tool').hidden = true; el('list').hidden = false;}
function edit() {staged = {...saved}; render(); el('editor').hidden = false;}
function render() {
  const table = el('members');table.replaceChildren();
  for (const [id,display] of Object.entries(staged)) {
    const row=table.insertRow();row.insertCell().textContent='商品编码：'+id;
    const input=document.createElement('textarea');input.value=display;input.oninput=()=>{staged[id]=input.value;};
    row.insertCell().append(input);
  }
}
function picker() {el('picker').hidden = false;el('choices').replaceChildren();}
function query() {
  el('choices').innerHTML = el('pickCode').value === '703'
      ? '<tr><td>商品编码：7039</td><td><input type="checkbox"></td></tr><tr><td>商品编码：703</td><td><input id="selected" type="checkbox"></td></tr>'
      : '';
}
function choose() {
 if(el('selected')?.checked) staged['703']='';
 render();el('picker').hidden=true;
}
function commit() {
 if(!staged['703']) throw Error('Missing display label');
 saved={...staged}; localStorage.setItem(key,JSON.stringify(saved));
 localStorage.setItem('submits',String(Number(localStorage.getItem('submits')||0)+1));el('editor').hidden=true;
}
</script>"""


def detail(pid, series_id=None):
    info = {'productId': int(pid), 'shopId': 11, 'venderId': 111}
    if series_id is not None:
        info['features'] = [{'key': 'seriesId', 'value': series_id}]
    return {'productInfo': info, 'skuList': [{'productId': int(pid), 'skuId': int(pid + '1')}]}


class FixtureOps:
    FileLock = staticmethod(FileLock)
    api = type('Client', (), {'recheck_verified_jdo_store': staticmethod(lambda: dict(SHOP))})

    def __init__(self, state, page=None):
        self.state = state
        self.page = page

    def verify(self, config, profile):
        if profile != SHOP['profile']:
            raise ValueError('wrong fixture shop')
        return dict(SHOP)

    def read_owned_detail(self, pid):
        return detail(str(pid), '840' if pid == 701 else None)

    def merchant_home(self):
        return self.state

    @contextmanager
    def authorized_workbench_page(self, args, shop, purpose):
        if not self.page or shop != SHOP or purpose != 'series-management':
            raise ValueError('unverified session')
        yield self.page


class SeriesTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        parser = argparse.ArgumentParser()
        series.register(parser.add_subparsers(dest='action', required=True))
        self.parse = lambda *extra: parser.parse_args(['series-membership', '--config', 'fixture.json', '--profile', 'fixture',
                '--source-product-id', '701', '--target-product-id', '703', '--task-dir', str(self.state), *extra])

    def test_missing_feature_is_unknown_and_conflicting_series_is_never_applied(self):
        self.assertEqual(series.series_status(self.state, SHOP, detail('701'), detail('703'))['status'], 'needs-evidence')
        self.assertEqual(series.series_status(self.state, SHOP, detail('701', '0'), detail('703'))['status'], 'not-applicable')
        self.assertEqual(series.series_status(self.state, SHOP, detail('701', '0'), detail('703', '99'))['status'], 'different')
        ops = FixtureOps(self.state)
        with patch.object(ops, 'read_owned_detail', side_effect=lambda pid: detail(str(pid), '0' if pid == 701 else '99')):
            result = series.run(self.parse(), ops)
            self.assertEqual((result['status'], result['ok'], result['platformWrites']), ('different', False, 0))
        self.assertEqual(series.run(self.parse(), FixtureOps(self.state))['status'], 'needs-evidence')
        with self.assertRaises(ValueError):
            series.run(self.parse('--series-id', '999', '--confirm', 'ADD_SERIES_MEMBER', '--display-name', 'Lamp'), FixtureOps(self.state))
        with self.assertRaises(ValueError):
            series.run(self.parse('--buyer-sku-id', '96001'), FixtureOps(self.state))

    def _page(self):
        from playwright.sync_api import sync_playwright
        manager = self.enterContext(sync_playwright())
        executable = os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE')
        if not executable:
            executable = next((str(p) for p in [Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'),
                                                Path('C:/Program Files/Google/Chrome/Application/chrome.exe')] if p.is_file()), None)
            executable = executable or shutil.which('chromium') or shutil.which('google-chrome')
        browser = manager.chromium.launch(headless=True, **({'executable_path': executable} if executable else {}))
        self.addCleanup(browser.close)
        context = browser.new_context()
        page = context.new_page()
        context.route('**/*', lambda route: route.fulfill(content_type='text/html',
                      body=PAGE if route.request.url.startswith('https://ware.shop.jd.com/') else
                      '<meta charset=utf-8><main><div><b>系列品</b><button>Lamp configuration C</button></div></main>'))
        page.goto('https://ware.shop.jd.com/rest/shop/tools/manage')
        return page

    def test_real_dialog_uses_exact_product_row_and_reads_back_originals_and_buyer_separately(self):
        page = self._page()
        ops = FixtureOps(self.state, page)
        trial = series.run(self.parse(), ops)
        self.assertEqual(trial['status'], 'absent', trial)
        page.reload()
        args = self.parse('--display-name', 'Lamp configuration C', '--confirm', 'ADD_SERIES_MEMBER', '--buyer-sku-id', '7031')
        if series.__package__ == 'heideng_merchant':
            from heideng_merchant import shop_copy_command as commands
            from heideng_merchant import shop_copy_router as router
        else:
            from pop_copy import shop_copy_command as commands, shop_copy_router as router
        out = StringIO()
        # The real dispatcher parses the normal command. Only official shop reads/browser acquisition are fixtures.
        with patch.object(commands, 'verify', ops.verify), patch.object(commands, 'read_owned_detail', ops.read_owned_detail), \
                patch.object(commands, 'authorized_workbench_page', ops.authorized_workbench_page, create=True), \
                patch.object(commands.api, 'recheck_verified_jdo_store', return_value=SHOP), redirect_stdout(out):
            code = router.main(['series-membership', '--config', 'fixture.json', '--profile', 'fixture',
                                '--source-product-id', '701', '--target-product-id', '703', '--task-dir', str(self.state),
                                '--display-name', 'Lamp configuration C', '--confirm', 'ADD_SERIES_MEMBER', '--buyer-sku-id', '7031'])
        saved = json.loads(out.getvalue())
        self.assertEqual(code, 0, saved)
        self.assertEqual(saved['status'], 'verified', saved)
        self.assertEqual(saved['observedMembers'], {**ORIGINAL, '703': 'Lamp configuration C'})
        self.assertEqual(saved['buyerStatus'], 'visible')
        self.assertEqual(saved['platformWrites'], 1)
        self.assertEqual(page.locator('#background').input_value(), '')
        page.reload()
        again = series.run(args, ops)
        self.assertEqual((again['status'], again['platformWrites']), ('verified', 0))
        self.assertEqual(page.evaluate("localStorage.getItem('submits')"), '1')
        self.assertEqual(series.series_status(self.state, SHOP, detail('701', '840'), detail('703'))['status'], 'verified')

    def test_unknown_submit_does_not_send_again(self):
        page = self._page()
        ops = FixtureOps(self.state, page)
        args = self.parse('--display-name', 'Lamp configuration C', '--confirm', 'ADD_SERIES_MEMBER')
        with patch.object(series.SeriesUI, 'submit', side_effect=TimeoutError('connection lost')):
            result = series.run(args, ops)
        self.assertEqual(result['status'], 'pending-readback', result)
        self.assertIsNone(result['platformWrites'])
        page.reload()
        again = series.run(args, ops)
        self.assertEqual((again['status'], again['platformWrites']), ('pending-readback', 0), again)
        self.assertIsNone(page.evaluate("localStorage.getItem('submits')"))


if __name__ == '__main__':
    unittest.main()
