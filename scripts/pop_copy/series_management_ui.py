"""Operate visible Jingmai series controls within the authorized seller workspace."""
import re
import time
from urllib.parse import urlsplit

from .workbench_ui import official_workbench, WorkbenchUnavailable


DIALOG = "ancestor::*[@role='dialog' or @aria-modal='true' or contains(concat(' ',normalize-space(@class),' '),' jd-dialog ') or contains(concat(' ',normalize-space(@class),' '),' jd-drawer ')][1]"
PRODUCT_CODE = re.compile(r'商品编码\s*[：:]\s*([0-9]+)(?![0-9])')


def _one(locator, reason):
    if locator.count() != 1 or not locator.first.is_visible():
        raise WorkbenchUnavailable(reason)
    return locator.first


def _control(scope, text):
    # Some Jingmai controls expose a span instead of a button role. Both locators remain in scope.
    button = scope.get_by_role('button', name=text, exact=True)
    if button.count() == 1 and button.first.is_visible():
        return button.first
    return _one(scope.get_by_text(text, exact=True).locator('visible=true'), '页面未唯一显示“' + text + '”')


def _wait(get, timeout=8):
    until = time.monotonic() + timeout
    while True:
        value = get()
        if value is not None:
            return value
        if time.monotonic() >= until:
            raise WorkbenchUnavailable('等待原页面控件或回读结果超时')
        time.sleep(.1)


def _product_row(scope, identifier):
    rx = re.compile(r'商品编码\s*[：:]\s*' + re.escape(identifier) + r'(?![0-9])')
    rows = scope.get_by_role('row').filter(has_text=rx)
    visible = [row for row in rows.all() if row.is_visible() and PRODUCT_CODE.findall(row.inner_text()) == [identifier]]
    if len(visible) > 1:
        raise WorkbenchUnavailable('商品编辑区出现重复的目标商品行')
    return visible[0] if visible else None


def _dialog(control, description):
    return _one(control.locator('xpath=' + DIALOG), '无法将“' + description + '”定位到唯一可见弹窗')


class SeriesUI:
    def __init__(self, page):
        self.page = page

    def _frame_with(self, label):
        found = []
        for frame in self.page.frames:
            if not official_workbench(frame.url):
                continue
            if any(node.is_visible() for node in frame.get_by_text(label, exact=True).all()):
                found.append(frame)
        if len(found) > 1:
            raise WorkbenchUnavailable('多个工作台区域同时包含该控件，无法唯一定位')
        return found[0] if found else None

    def _series_list(self):
        def surface():
            manager = self._frame_with('系列编码')
            if manager is not None:
                return manager, False
            toolbox = self._frame_with('商品系列管理')
            return (toolbox, True) if toolbox is not None else None
        frame, toolbox = _wait(surface)
        if toolbox:
            card = _one(frame.get_by_text('商品系列管理', exact=True), '商品系列管理工具卡片不唯一')
            # Select the action only in the titled card; never choose by visual position.
            for _ in range(5):
                card = card.locator('..')
                buttons = card.get_by_text('立即使用', exact=True)
                if buttons.count() > 1:
                    break
                if buttons.count() == 1 and buttons.first.is_visible():
                    buttons.first.click(timeout=5000)
                    return _wait(lambda: self._frame_with('系列编码'))
            raise WorkbenchUnavailable('商品系列管理卡片中没有唯一的“立即使用”')
        return frame

    def open_editor(self, series_id):
        frame = self._series_list()
        pattern = re.compile(r'系列(?:ID|编码)\s*[：:]\s*' + series_id + r'(?![0-9])', re.I)
        row = frame.get_by_role('row').filter(has_text=pattern)
        if not row.count():
            field = frame.get_by_label('系列编码', exact=True)
            if field.count() != 1:
                field = frame.get_by_placeholder('请输入系列编码', exact=True)
            field = _one(field, '系列列表未显示该编号，也无法定位系列编码筛选栏')
            field.fill(series_id)
            _control(frame, '查询').click(timeout=5000)
            _wait(lambda: row if row.count() else None)
        _control(_one(row, '系列编号不唯一或未出现'), '编辑').click(timeout=5000)
        def editor():
            actions = frame.get_by_text('添加商品', exact=True)
            for action in actions.all():
                if action.is_visible():
                    return _dialog(action, '添加商品')
            return None
        return _wait(editor)

    def members(self, editor):
        items = {}
        for row in editor.get_by_role('row').all():
            if not row.is_visible():
                continue
            identifiers = PRODUCT_CODE.findall(row.inner_text())
            if not identifiers:
                continue
            if len(identifiers) != 1 or identifiers[0] in items:
                raise WorkbenchUnavailable('系列成员行中出现不明确的商品编号')
            textarea = _one(row.locator('textarea:visible'), '未取得成员行的前台展示名称')
            items[identifiers[0]] = textarea.input_value().strip()
        text = editor.inner_text()
        totals = {int(n) for n in re.findall(r'共\s*(\d+)\s*条', text)}
        rowcounts = {int(t.get_attribute('aria-rowcount')) for t in editor.locator('[aria-rowcount]').all()
                     if (t.get_attribute('aria-rowcount') or '').isdigit()}
        has_pages = editor.locator('[aria-label*="下一页"]:visible, .jd-pagination:visible, [class*="virtual-scroll"]:visible').count()
        if not items or (totals and totals != {len(items)}) or (rowcounts and rowcounts != {len(items)}) or (has_pages and not totals):
            raise WorkbenchUnavailable('系列成员表未完整展示，请核对全部成员行')
        return items

    def stage_member(self, editor, target, display_name):
        _control(editor, '添加商品').click(timeout=5000)
        # The background list has a separate 商品编码 input. Only the picker has this placeholder.
        found = None
        for frame in self.page.frames:
            if not official_workbench(frame.url):
                continue
            for item in frame.locator('input[placeholder*="支持Excel粘贴"]:visible').all():
                if found is not None:
                    raise WorkbenchUnavailable('添加商品对话框的商品编码筛选不唯一')
                found = item
        if found is None:
            # An asynchronously mounted picker may need a short wait.
            found = _wait(lambda: next((p for frame in self.page.frames if official_workbench(frame.url)
                                        for p in frame.locator('input[placeholder*="支持Excel粘贴"]:visible').all()), None))
        picker = _dialog(found, '添加商品的编码筛选')
        if picker.get_by_text('提交', exact=True).count() or picker.locator('input[placeholder*="支持Excel粘贴"]:visible').count() != 1:
            raise WorkbenchUnavailable('添加商品筛选未绑定独立对话框')
        found.fill(target)
        _control(picker, '查询').click(timeout=5000)
        row = _wait(lambda: _product_row(picker, target))
        choice = _one(row.get_by_role('checkbox'), '目标商品行没有唯一选择框')
        choice.check(timeout=5000)
        if not choice.is_checked():
            raise WorkbenchUnavailable('目标商品复选框未回读为已勾选')
        _control(picker, '确定').click(timeout=5000)
        picker.wait_for(state='hidden', timeout=5000)
        row = _wait(lambda: _product_row(editor, target))
        name = _one(row.locator('textarea:visible'), '前台展示名称输入框不属于新增商品')
        name.fill(display_name)
        if name.input_value() != display_name:
            raise WorkbenchUnavailable('前台展示名称未回读为本次所选文案')

    def submit(self, editor):
        _control(editor, '提交').click(timeout=5000)
        editor.wait_for(state='hidden', timeout=8000)

    def refresh_members(self, series_id):
        self.page.reload(wait_until='domcontentloaded', timeout=15000)
        return self.members(self.open_editor(series_id))

    def buyer(self, sku, display):
        page = self.page.context.new_page()
        try:
            page.goto('https://item.jd.com/' + sku + '.html', wait_until='domcontentloaded', timeout=15000)
            location = urlsplit(page.url)
            if location.scheme != 'https' or location.hostname != 'item.jd.com' or location.path != '/' + sku + '.html':
                return 'needs-evidence'
            labels = page.get_by_text('系列品', exact=True)
            if labels.count() != 1 or not labels.first.is_visible():
                return 'needs-evidence'
            box = labels.first.locator('..')
            names = box.get_by_text(display, exact=True)
            return 'visible' if names.count() == 1 and names.first.is_visible() else 'needs-evidence'
        finally:
            page.close()
