"""Set confirmed SKU descriptions in an existing aggregate draft and verify through JDO."""
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if (Path(__file__).resolve().parent / 'pop_copy').is_dir():
    from pop_copy.state import FileLock
    from pop_copy.workbench_ui import authorized_page, WorkbenchUnavailable
else:
    from heideng_merchant.state import FileLock
    from heideng_merchant.workbench_ui import authorized_page, WorkbenchUnavailable


def _single(locator, name):
    locator.first.wait_for(state='visible', timeout=4500)
    if locator.count() != 1 or not locator.is_visible():
        raise WorkbenchUnavailable('无法唯一确认草稿控件：' + name)
    return locator


def _same_editor(page, args):
    parsed = urlsplit(page.url)
    return (parsed.scheme == 'https' and parsed.netloc == 'wares-jdm.jd.com'
            and parsed.path.rstrip('/') == '/popPublish'
            and parse_qs(parsed.query) == parse_qs(urlsplit(args.expected_editor_url).query))


def _edit(page, args, jobs, before_save):
    def guard():
        if not _same_editor(page, args):
            raise WorkbenchUnavailable('编辑页与本次草稿不符')
    guard()
    # This option edits display settings in the draft. Only touch 商品描述.
    header = page.get_by_role('columnheader', name='商品描述', exact=True)
    table = page.locator('table:visible').filter(has=header)
    if table.count() == 0:
        _single(page.locator('a.wares-pop-publish-to-setting:visible'), '去设置').click()
        panel = _single(page.locator('.jd-overlay:visible').filter(has=page.get_by_text('商品描述', exact=True)), '商品描述设置')
        label = _single(panel.locator('.jd-checkbox').filter(has_text=re.compile(r'^\s*商品描述\s*$')), '商品描述')
        box = label.locator('input[type=checkbox]')
        if box.count() == 1:
            checked = box.is_checked()
        elif label.get_attribute('aria-checked') in ('true', 'false'):
            checked = label.get_attribute('aria-checked') == 'true'
        else:
            raise WorkbenchUnavailable('商品描述勾选状态未显示')
        if not checked:
            label.click()
        _single(panel.get_by_role('button', name='保存', exact=True), '保存设置').click()
    for job in jobs:
        guard()
        names = [h.inner_text().strip().rstrip('*').strip() for h in table.get_by_role('columnheader').all()]
        spec_columns = [i for i, name in enumerate(names) if name in ('颜色', '规格', '销售属性', '销售规格')]
        id_columns = [i for i, name in enumerate(names) if name.upper() in ('SKU', 'SKU ID', 'SKUID', 'SKU编码', 'SKU编号')]
        if len(spec_columns) != 1 or names.count('商品描述') != 1:
            raise WorkbenchUnavailable('无法唯一确认规格列和商品描述列')
        matches = []
        for row in table.locator('tbody tr:visible').all():
            cells = row.get_by_role('cell')
            if cells.count() != len(names) or cells.nth(spec_columns[0]).inner_text().strip() != job['spec']:
                continue
            shown = [row.get_attribute('data-sku-id')] + [cells.nth(i).inner_text().strip() for i in id_columns]
            if any(sid and sid != job['skuId'] for sid in shown):
                raise WorkbenchUnavailable('编辑行 SKU 与草稿接口回读不一致')
            matches.append(cells.nth(names.index('商品描述')))
        if len(matches) != 1:
            raise WorkbenchUnavailable('未找到唯一的目标规格行：' + job['spec'])
        _single(matches[0].get_by_text('去修改', exact=True), '商品描述／去修改').click()
        drawer = _single(page.locator('.jd-drawer.open:visible'), '详情编辑器')
        tabs = {}
        for mode, labels in (('pc', ('电脑端', 'PC端')), ('mobile', ('手机端', '移动端'))):
            options = drawer.get_by_text(re.compile('^(?:' + '|'.join(labels) + ')$'))
            if options.count() == 1 and options.is_visible():
                tabs[mode] = options
        if len(tabs) != 2 and (tabs or job['pc'] != job['mobile']):
            raise WorkbenchUnavailable('工作台未提供可核对的双端编辑控件')
        for mode in (('pc', 'mobile') if tabs else ('pc',)):
            if tabs:
                tabs[mode].click()
            _single(drawer.get_by_text('代码编辑', exact=True), '代码编辑').click()
            _single(drawer.locator('textarea:visible'), '详情代码输入框').fill(job[mode])
        _single(drawer.get_by_role('button', name='确定', exact=True), '确认本规格详情').click()
    guard()
    save = _single(page.locator('div.btn-box-content:visible').get_by_role('button', name='保存', exact=True), '仅保存草稿')
    before_save()
    save.click()
    dialog = page.locator('.jd-dialog:visible, [role=dialog]:visible').filter(
        has_text=re.compile(r'仅保存草稿|保存为草稿|确认保存草稿'))
    if dialog.count() == 1:
        _single(dialog.get_by_role('button', name='确定', exact=True), '确认保存草稿').click()


def _jobs(agg, cfg, root, manifest, report):
    items = manifest['skus']
    confirmed = {'manifest_skus': items, 'top1': manifest['top1'], 'consistency': manifest['consistency'],
                 'detail_review': manifest['detailReview']}
    if not all(x.get('pcHash') and x.get('mobileHash') for x in items):
        raise agg.SubmitBlocked('历史清单缺逐端内容指纹，仅可回读或人工核对已有草稿')
    if agg._sha256_text(agg._canonical(agg._checklist_payload(cfg, confirmed))) != manifest['checklistHash']:
        raise agg.SubmitBlocked('当前任务清单与原草稿确认内容不同')
    rows = {row['spec']: row for row in report['skuDetailRows']}
    jobs = []
    for item in items:
        row = rows[item['spec']]
        if row['pc'] == row['mobile'] == 'matched':
            continue
        if 'different' in (row['pc'], row['mobile']):
            raise agg.SubmitBlocked('草稿已有其他详情，请先核对规格 ' + item['spec'])
        job = {'spec': item['spec'], 'skuId': row['skuId']}
        for mode, key in (('pc', 'detailFile'), ('mobile', 'detailMobileFile')):
            path = (root / item[key]).resolve()
            if path.parent != root.resolve() or not path.is_file():
                raise agg.SubmitBlocked('缺少本次草稿的详情文件')
            job[mode] = path.read_text(encoding='utf-8')
            if agg.detail_hash(job[mode]) != item[mode + 'Hash']:
                raise agg.SubmitBlocked('详情文件与确认内容不同')
        jobs.append(job)
    return jobs


def configure(agg, args):
    cfg_path = Path(args.config)
    root = cfg_path.parent
    cfg = agg.validate_config(agg._read_json(cfg_path))
    with FileLock(root / '.configure-details.lock'):
        manifest = agg._read_json(root / 'aggregate_manifest.json')
        state = agg.load_state(root)
        apply_id = str((manifest or {}).get('applyId') or '')
        if (not apply_id.isdecimal() or state.get('state') != 'CREATED' or str(state.get('applyId')) != apply_id
                or not manifest.get('draftOnly') or manifest.get('saveActionType') != 0
                or state.get('checklistHash') != manifest.get('checklistHash')
                or str(state.get('venderId')) != str(cfg['venderId'])):
            raise agg.SubmitBlocked('缺少属于本店、本次确认清单的已创建草稿回执')
        report = agg.verify(cfg_path)
        def ready(result):
            return all(result['checks'].values()) and not result['problems']
        if ready(report):
            return {'status': 'verified', 'applyId': apply_id, 'draftSaves': 0}
        if report['problems'] or not all(v for k, v in report['checks'].items() if k != 'skuDetailPerSku'):
            return {'status': 'needs-evidence', 'applyId': apply_id, 'report': report, 'draftSaves': 0}
        jobs = _jobs(agg, cfg, root, manifest, report)
        if not args.confirm:
            return {'status': 'pending-details', 'applyId': apply_id, 'pending': [j['spec'] for j in jobs], 'draftSaves': 0}
        if not agg.confirm_matches(args.confirm, manifest['checklistHash']):
            raise agg.SubmitBlocked('草稿确认清单哈希不符')
        ledger = root / 'configure-details-state.json'
        prior = agg._read_json(ledger, {}) or {}
        if prior.get('applyId') == apply_id and prior.get('saveAttempted'):
            return {'status': 'awaiting-readback', 'applyId': apply_id, 'report': report, 'draftSaves': 0}
        jm = agg.load_mover()
        shop = agg.verify_store(jm, cfg)
        if not shop['shopId']:
            raise agg.SubmitBlocked('缺少官方回读的 shopId')
        args.apply_id, args.category_id = apply_id, str(cfg['categoryId'])
        args.expected_editor_url = (f'https://wares-jdm.jd.com/popPublish/?categoryId={args.category_id}'
                                    f'&productId={apply_id}&isPopApply=1&publishPageType=4')
        def before_save():
            jm.recheck_verified_jdo_store()
            current = agg.verify(cfg_path)
            if current['problems'] or not current['checks']['draftNotOnSale'] or current['draftRevision'] != report['draftRevision']:
                raise agg.SubmitBlocked('保存前草稿状态或逐 SKU 详情发生变化')
            agg._atomic_json(ledger, {'applyId': apply_id, 'saveAttempted': True})
        try:
            with authorized_page(args, shop, jm, 'product-edit', page_matches=lambda p: _same_editor(p, args)) as page:
                _edit(page, args, jobs, before_save)
        except Exception as exc:
            evidence = agg._read_json(ledger, {}) or {}
            if not evidence.get('saveAttempted'):
                return {'status': 'workbench-unavailable', 'reason': str(exc)[:250], 'applyId': apply_id, 'draftSaves': 0}
        after = agg.verify(cfg_path)
        return {'status': 'verified' if ready(after) else 'awaiting-readback',
                'applyId': apply_id, 'report': after, 'draftSaves': 1}
