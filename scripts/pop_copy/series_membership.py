"""Inspect or add one existing product to a verified same-shop product series."""
from datetime import datetime, timezone
from pathlib import Path
import re

from . import pop_copy_pairing as pairing
from .safety import atomic_json, read_json, safe_join
from .series_management_ui import SeriesUI
from .workbench_ui import authorized_page


def register(subs):
    p = subs.add_parser('series-membership', help='在本店商品系列管理核对或加入一件已有商品')
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--profile', required=True)
    p.add_argument('--target-product-id', required=True)
    p.add_argument('--source-product-id')
    p.add_argument('--series-id')
    p.add_argument('--display-name', help='新增商品在系列中显示的名称（最多30字）')
    p.add_argument('--confirm', choices=['ADD_SERIES_MEMBER'])
    p.add_argument('--buyer-sku-id', help='单独在这个已核属于目标商品的买家 SKU 页查看系列选项')
    p.add_argument('--task-dir', type=Path, help='同店复刻的原任务目录，独立操作可省略')
    p.add_argument('--endpoint', help='采销现有工作台的本机浏览器端点；商家沿用已登记的专用浏览器')


def _id(value):
    if not re.fullmatch(r'[1-9][0-9]*', str(value)):
        raise ValueError('需要明确的商品、SKU 或系列编号')
    return str(value)


def _series_values(detail):
    product = (detail or {}).get('productInfo') or {}
    values = [product['seriesId']] if 'seriesId' in product else []
    extra = product.get('features', [])
    if isinstance(extra, list):
        values += [row.get('value') for row in extra if isinstance(row, dict) and row.get('key') == 'seriesId']
    elif isinstance(extra, dict) and 'seriesId' in extra:
        values.append(extra['seriesId'])
    return {str(value) for value in values}


def source_series_id(detail):
    values = _series_values(detail)
    if not values or values == {'0'} or values == {''} or values == {'None'}:
        return None
    if len(values) != 1:
        raise ValueError('商品详情的系列编号互相冲突')
    return _id(values.pop())


def _scope(shop, source, target):
    return {'shopId': str(shop['shopId']), 'venderId': str(shop['venderId']), 'profile': str(shop['profile']),
            'sourceProductId': str(source['productInfo']['productId']) if source else None,
            'targetProductId': str(target['productInfo']['productId']) if target else None}


def _validated_receipt(directory, scope):
    path = safe_join(Path(directory), 'series-membership.json')
    saved = read_json(path)
    if saved is None:
        return {}, path
    if not isinstance(saved, dict) or saved.get('scope') != scope:
        raise ValueError('原系列核对回执属于其他店铺或商品')
    if saved.get('fingerprint') != pairing._digest({k: v for k, v in saved.items() if k != 'fingerprint'}):
        raise ValueError('原系列回执内容已改变')
    return saved, path


def _save(path, scope, series, **facts):
    value = {**facts, 'scope': scope, 'seriesId': series, 'checkedAt': datetime.now(timezone.utc).isoformat(),
             'receiptFile': str(path)}
    value['fingerprint'] = pairing._digest(value)
    atomic_json(path, value)
    return value


def series_status(task_dir, shop, source_detail, target_detail):
    expected = source_series_id(source_detail)
    result = {'status': 'needs-evidence', 'seriesId': expected, 'buyerStatus': 'unchecked',
              'nextAction': 'shop-copy series-membership'}
    if _series_values(source_detail) == {'0'} and source_series_id(target_detail):
        return {**result, 'status': 'different', 'reason': '源商品明确无系列，目标商品已有关联；未变更成员'}
    if target_detail and task_dir:
        saved, _ = _validated_receipt(task_dir, _scope(shop, source_detail, target_detail))
        if saved:
            actual = source_series_id(target_detail)
            if (expected and expected != saved['seriesId']) or (actual and actual != saved['seriesId']):
                return {**result, 'reason': '商品系列关系与原回执不一致'}
            return {k: saved[k] for k in ('status','seriesId','buyerStatus','receiptFile','checkedAt') if k in saved}
    if _series_values(source_detail) == {'0'}:
        result.update(status='not-applicable', reason='源商品明确回读 seriesId=0')
    return result


def _resume_args(args, target, series):
    values = ['series-membership', '--config', str(args.config), '--profile', args.profile, '--target-product-id', target]
    for flag, val in [('--source-product-id', args.source_product_id), ('--series-id', series), ('--display-name', args.display_name),
                      ('--task-dir', args.task_dir), ('--buyer-sku-id', args.buyer_sku_id)]:
        if val:
            values.extend([flag, str(val)])
    return values


def _buyer(ui, sku, name):
    if not sku or not name:
        return 'unchecked'
    try:
        return ui.buyer(sku, name)
    except Exception:
        # Buyer evidence is independent of the already verified seller membership.
        return 'needs-evidence'


def run(args, ops):
    target_id = _id(args.target_product_id)
    source_id = _id(args.source_product_id) if args.source_product_id else None
    explicit = _id(args.series_id) if args.series_id else None
    if not (source_id or explicit) or source_id == target_id:
        raise ValueError('请提供本店原系列商品或明确系列编号，以及另一件要核对的目标商品')
    name = (args.display_name or '').strip()
    if args.confirm and (not name or len(name) > 30 or any(ord(x) < 32 for x in name)):
        raise ValueError('加入系列时须给出本次前台展示名称（1–30字）')
    shop = ops.verify(args.config, args.profile)
    source = ops.read_owned_detail(int(source_id)) if source_id else None
    target = ops.read_owned_detail(int(target_id))
    if (pairing._product_id(shop, target) != target_id or
            (source_id and pairing._product_id(shop, source) != source_id)):
        raise ValueError('两件商品与本店所选范围不一致')
    sku = _id(args.buyer_sku_id) if args.buyer_sku_id else None
    if sku and sku not in pairing.sku_rows(target, target_id):
        raise ValueError('买家 SKU 不属于本次目标商品')
    from_source = source_series_id(source)
    if explicit and from_source and explicit != from_source:
        raise ValueError('交办系列编号与本店源商品系列不符')
    series = explicit or from_source
    scope = _scope(shop, source, target)
    if not series:
        result = series_status(None, shop, source, target)
        return {**result, 'ok': result['status'] == 'not-applicable', 'scope': scope,
                'platformWrites': 0, 'nextArguments': _resume_args(args, target_id, None)}
    actual = source_series_id(target)
    if actual and actual != series:
        raise ValueError('目标商品已属于其他系列，本次加入不能替代移出或换组授权')
    root = args.task_dir or safe_join(ops.merchant_home(), 'work/series-memberships/' + pairing._digest([scope, series])[:24])
    root = Path(root).absolute()
    root.mkdir(parents=True, exist_ok=True)
    next_args = _resume_args(args, target_id, series)
    with ops.FileLock(safe_join(root, 'series-membership.lock')):
        prior, path = _validated_receipt(root, scope)
        if prior and (prior['seriesId'] != series or (prior.get('status') != 'absent' and name and
                prior.get('expectedDisplayName') and prior['expectedDisplayName'] != name)):
            raise ValueError('原任务绑定了不同的系列或展示名称')
        try:
            with authorized_page(args, shop, ops, 'series-management') as page:
                ui = SeriesUI(page)
                editor = ui.open_editor(series)
                members = ui.members(editor)
                if source_id and source_id not in members:
                    raise ValueError('原商品未出现在所选系列的成员表内')
                baseline = prior.get('originalMembers', members)
                originals_ok = all(members.get(pid) == label for pid, label in baseline.items())
                intended_name = name or prior.get('expectedDisplayName')
                common = {'originalMembers': baseline, 'expectedDisplayName': intended_name, 'observedMembers': members,
                          'buyerStatus': 'unchecked', 'nextArguments': next_args}
                if target_id in members:
                    matched = originals_ok and (not intended_name or members[target_id] == intended_name)
                    if prior.get('status') in ('submit-intent', 'pending-readback') and intended_name:
                        matched = matched and members == {**baseline, target_id: intended_name}
                    return _save(path, scope, series, **{**common, 'buyerStatus': _buyer(ui, sku, members[target_id])},
                                 ok=matched, status='verified' if matched else 'membership-conflict', platformWrites=0)
                if prior.get('status') in ('submit-intent','pending-readback','verified','membership-conflict') or not originals_ok:
                    return _save(path, scope, series, **common, ok=False, status='pending-readback', platformWrites=0)
                if not args.confirm:
                    return _save(path, scope, series, **common, ok=True, status='absent', platformWrites=0)
                if not name:
                    raise ValueError('目标系列成员缺少展示名称')
                verified = ops.api.recheck_verified_jdo_store()
                if not isinstance(verified, dict) or any(str(verified.get(k)) != str(shop[k]) for k in ('venderId','shopId')):
                    raise ValueError('提交前的当前店铺身份不一致')
                ui.stage_member(editor, target_id, name)
                staged = ui.members(editor)
                if staged != {**members, target_id: name}:
                    raise ValueError('提交前系列成员与本次单商品增量不符')
                _save(path, scope, series, **common, ok=False, status='submit-intent', platformWrites=None)
                ui.submit(editor)
                after = ui.refresh_members(series)
                matched = after == {**members, target_id: name}
                return _save(path, scope, series, **{**common, 'observedMembers': after,
                                 'buyerStatus': _buyer(ui, sku, name) if matched else 'unchecked'},
                             ok=matched, status='verified' if matched else 'pending-readback', platformWrites=1)
        except Exception as exc:
            # An unconfirmed original intent is reconciled only through a fresh membership read.
            saved, _ = _validated_receipt(root, scope)
            uncertain = saved.get('status') in ('submit-intent','pending-readback')
            return {'ok': False, 'status': 'pending-readback' if uncertain else 'needs-evidence', 'seriesId': series,
                    'scope': scope, 'platformWrites': None if uncertain else 0, 'buyerStatus': 'unchecked',
                    'reason': str(exc)[:240] if isinstance(exc, ValueError) else '页面或平台回读未完成，请在原任务核查',
                    'nextArguments': next_args, 'receiptFile': str(path) if saved else None}
