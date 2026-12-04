"""Access a registered Jingmai workbench via visible controls; never read login state from browser storage."""
from contextlib import contextmanager
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlsplit


TOOLBOX = 'https://ware.shop.jd.com/rest/shop/tools/manage'


class WorkbenchUnavailable(ValueError):
    pass


def official_workbench(url):
    parsed = urlsplit(url)
    host = (parsed.hostname or '').lower()
    return (parsed.scheme == 'https' and not parsed.username and not parsed.password and parsed.port in (None, 443)
            and (host in ('shop.jd.com', 'jshop.jd.com', 'jingmai.jd.com', 'wares-jdm.jd.com')
                 or host.endswith('.shop.jd.com')))


def _visible_shop(page, shop):
    banner = page.locator('header:visible, [role=banner]:visible, [aria-label="当前店铺"]:visible, nav:visible')
    return len(banner.get_by_text(shop['shopName'], exact=True).all()) == 1


def _loopback(endpoint):
    try:
        url = urlsplit(endpoint)
        local = url.hostname == 'localhost' or ip_address(url.hostname).is_loopback
        if url.scheme == 'http' and local and url.port and not url.username and not url.password and url.path in ('', '/') and not url.query and not url.fragment:
            return endpoint
    except (ValueError, TypeError):
        pass
    raise WorkbenchUnavailable('仅可连接本机已获授权的京麦浏览器会话')


@contextmanager
def authorized_page(args, shop, ops, purpose, *, page_matches=None):
    """Host providers verify the session against their shop binding and own their created task page."""
    expected = getattr(args, 'expected_editor_url', None) if purpose == 'product-edit' else None
    def matches(page):
        if not official_workbench(page.url) or (page_matches and not page_matches(page)):
            return False
        if expected:
            actual, original = urlsplit(page.url), urlsplit(expected)
            return (official_workbench(expected) and (actual.hostname, actual.path) == (original.hostname, original.path)
                    and sorted(parse_qsl(actual.query, keep_blank_values=True)) == sorted(parse_qsl(original.query, keep_blank_values=True))
                    and actual.fragment == original.fragment)
        return True
    provider = getattr(ops, 'authorized_workbench_page', None) or getattr(getattr(ops, 'api', None), 'authorized_workbench_page', None)
    if provider:
        with provider(args, shop, purpose) as page:
            if not matches(page):
                raise WorkbenchUnavailable('当前页面未核实为本次任务的官方京麦页面')
            yield page
        return
    if __package__ == 'heideng_merchant':
        raise WorkbenchUnavailable('商家端须从本店已登记的工作台入口恢复')
    endpoint = getattr(args, 'endpoint', None)
    if not endpoint:
        raise WorkbenchUnavailable('请沿本店已授权的工作台会话继续；采销可指定已有会话的本机 --endpoint')
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(_loopback(endpoint), timeout=10000)
        contexts = [context for context in browser.contexts if any(
            official_workbench(p.url) and _visible_shop(p, shop) for p in context.pages)]
        if len(contexts) != 1:
            raise WorkbenchUnavailable('未唯一定位显示本店身份的京麦会话，请先在该店工作台核实身份')
        context = contexts[0]
        if purpose == 'series-management':
            destination = TOOLBOX
        elif expected and official_workbench(expected):
            destination = expected
        else:
            possible = [p.url for p in context.pages if matches(p) and _visible_shop(p, shop)]
            if len(possible) != 1:
                raise WorkbenchUnavailable('请指定唯一的官方草稿编辑页')
            destination = possible[0]
        page = context.new_page()
        try:
            page.goto(destination, wait_until='domcontentloaded', timeout=15000)
            if not matches(page):
                raise WorkbenchUnavailable('新任务页未停在所选的官方工作台地址')
            banner = page.locator('header:visible, [role=banner]:visible, [aria-label="当前店铺"]:visible, nav:visible')
            banner.get_by_text(shop['shopName'], exact=True).first.wait_for(state='visible', timeout=6000)
            if not _visible_shop(page, shop):
                raise WorkbenchUnavailable('新任务页尚未唯一回读到已核店铺身份')
            yield page
        finally:
            page.close()
