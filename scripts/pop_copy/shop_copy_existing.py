"""Read the two explicitly selected live products without acquiring or advancing a copy task."""
import csv
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from uuid import uuid4

from . import pop_copy_pairing as pairing
from .safety import SafetyError, atomic_json, read_json, safe_join
from .sale_value_order import compare_orders, observed_order, publication_rows
from .state import merchant_home


def register(subs):
    parser = subs.add_parser('compare-existing', help='只读核对指定两店已有商品，导出按源规格排序的全部 SKU')
    for side in ('source', 'target'):
        parser.add_argument(f'--{side}-config', type=Path, required=True)
        parser.add_argument(f'--{side}-profile', required=True)
        parser.add_argument(f'--{side}-product-id', action='append', required=True, metavar='SPU')
        parser.add_argument(f'--{side}-sku-id', help='原交办给出的链接 SKU，核对其属于所选商品')
    parser.add_argument('--csv', type=Path, help='保存到指定的新 CSV 文件，默认随 JSON 回执保存')
    parser.add_argument('--grouping-file', type=Path, help='本次商家指定的目标规格分组 JSON')


def _id(value):
    return re.fullmatch('[1-9][0-9]*', str(value)) is not None


def _selection(ids, sku):
    if len(ids) != 1 or not _id(ids[0]) or (sku is not None and not _id(sku)):
        raise ValueError('每侧须指定唯一一个已确认的商品编号，链接 SKU 须来自本次交办')
    return ids[0]


def _read_side(entry, config, profile, product_id, selected_sku):
    shop = entry.verify(config, profile)
    detail = entry.read_owned_detail(int(product_id))
    rows = pairing.sku_rows(detail, product_id)
    if not all(_id(sid) for sid in rows) or selected_sku and selected_sku not in rows:
        raise ValueError('商品回读与本次选择的链接 SKU 不符，请重新定位商品')
    stocks = {}
    try:
        service = entry.api.query_sku_stocks([int(sid) for sid in rows])
    except entry.api.JdoError:
        service = []
    for item in service:
        sid = str(item['skuId'])
        if sid not in rows or sid in stocks or str(item.get('productId', product_id)) != product_id:
            raise ValueError('库存服务回执包含重复或所选商品范围外的 SKU')
        stocks[sid] = pairing._number(item.get('stockNum'), True)
    entry.api.recheck_verified_jdo_store()
    return shop, detail, rows, stocks


def _source_order(rows):
    try:
        ids = publication_rows(rows)
        _, coordinates, _ = observed_order(rows)
        points = [tuple(sorted(point.items())) for point in coordinates.values()]
        if len(set(points)) < len(points):
            raise ValueError('多个源 SKU 占用相同销售维度坐标，无法核定逐行位次')
    except ValueError as error:
        # Provide an inventory, with no ordinal, even when the original editor order cannot be proved.
        return sorted(rows, key=int), {'status': 'needs-evidence', 'reasons': [str(error)]}
    return ids, {'status': 'source-sale-value-order', 'scope': 'all-source-skus'}


def _axis_checks(source, target):
    checks = compare_orders(source, target)
    for check in checks:
        check['comparisonBasis'] = 'exact-observed-display-values'
        left, right = check['source'], check['target']
        if not isinstance(left, list) or not isinstance(right, list) or check['status'] == 'needs-evidence':
            check['commonRelativeOrder'] = 'needs-evidence'
            continue
        lset, rset = set(left), set(right)
        common_source = [v for v in left if v in rset]
        common_target = [v for v in right if v in lset]
        check.update(missingFromTarget=[v for v in left if v not in rset], extraInTarget=[v for v in right if v not in lset],
                     commonSourceOrder=common_source, commonTargetOrder=common_target,
                     commonRelativeOrder=('needs-evidence' if len(common_source) < 2 else
                                          'verified' if common_source == common_target else 'different'))
    return checks


def _fields(row, service_stock):
    return {'MerchantSku': str(row['outerId']) if row.get('outerId') is not None else None,
            'Price': pairing._number((row.get('priceInfo') or {}).get('jdPrice')),
            'DetailStock': pairing._number(row.get('stockNum'), True), 'ServiceStock': service_stock,
            'Logo': row.get('logo')}


def _first_images(detail, rows):
    groups = pairing._groups(detail.get('material') or {}, 'mainImages')
    if groups is None:
        return {}
    images = {}
    for sid, row in rows.items():
        key = pairing._gallery_key(row, sid, groups)
        if groups.get(key):
            images[sid] = groups[key][0]
    return images


def _status(left, right):
    if left is None or right is None:
        return 'needs-evidence'
    return 'verified' if left == right else 'different'


def _row(sid, ordinal, source, source_stocks, target, target_stocks, pairs):
    tid = pairs['pairs'].get(sid)
    left = _fields(source[sid], source_stocks.get(sid))
    right = _fields(target[tid] if tid else {}, target_stocks.get(tid))
    specs = pairing._specs(source[sid])
    result = {'sourceOrder': ordinal, 'sourceSkuId': sid, 'sourceUrl': f'https://item.jd.com/{sid}.html',
              'specifications': specs, 'targetSkuId': tid, 'targetUrl': f'https://item.jd.com/{tid}.html' if tid else None,
              'pairReason': pairs['matchedBy'].get(sid) or pairs['reasons'][sid]}
    for side, values in (('source', left), ('target', right)):
        result.update({side + key: value for key, value in values.items()})
    for field, label in (('MerchantSku', 'merchantSku'), ('Price', 'price'), ('DetailStock', 'detailStock'),
                         ('ServiceStock', 'stockService')):
        result[label + 'Status'] = _status(left[field], right[field]) if tid else 'unpaired'
    return result


def _csv_value(value):
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r', '\n')):
        return "'" + value
    return value


def run(args, entry):
    sid = _selection(args.source_product_id, args.source_sku_id)
    tid = _selection(args.target_product_id, args.target_sku_id)
    if sid == tid or args.source_profile.casefold() == args.target_profile.casefold():
        raise ValueError('请选择两家不同的已核验店铺及各自商品')
    try:
        grouping = read_json(args.grouping_file) if args.grouping_file else None
    except SafetyError as error:
        raise ValueError('分组清单未能读为有效 JSON') from error
    if args.grouping_file and not isinstance(grouping, dict):
        raise ValueError('请提供目标商品的明确分组规则 JSON 对象')
    if args.csv and (args.csv.suffix.lower() != '.csv' or args.csv.exists()):
        raise ValueError('请为本次对照选择一个尚未使用的 CSV 文件名')
    source_shop, left, source, source_stocks = _read_side(entry, args.source_config, args.source_profile, sid, args.source_sku_id)
    target_shop, right, target, target_stocks = _read_side(entry, args.target_config, args.target_profile, tid, args.target_sku_id)
    frozen = pairing.freeze_copy(source_shop, target_shop, left)  # In memory only; no revision, task, or grant.
    pairs = pairing.pair_frozen_target_skus(frozen, right)
    source_ids, order = _source_order(source)
    rows = [_row(s, n if order['status'] == 'source-sale-value-order' else None, source, source_stocks, target,
                 target_stocks, pairs) for n, s in enumerate(source_ids, 1)]
    source_images = _first_images(left, source)
    target_images = _first_images(right, target)
    unmatched_targets = sorted(set(target) - set(pairs['pairs'].values()), key=int)
    for row in rows:
        row.update(sourceProductId=sid, targetProductId=tid, sourceFirstImage=source_images.get(row['sourceSkuId']),
                   targetFirstImage=target_images.get(row['targetSkuId']))
        if row['targetSkuId']:
            row['pairStatus'] = 'matched'
        elif not unmatched_targets and row['pairReason'] == 'no-exact-target-specifications':
            row['pairStatus'] = 'absent-from-target-readback'
        else:
            row['pairStatus'] = 'unverified'
    checks = _axis_checks(source, target)
    counts = {field: dict(Counter(row[field] for row in rows)) for field in
              ('merchantSkuStatus', 'priceStatus', 'detailStockStatus', 'stockServiceStatus')}
    matched = len(pairs['pairs'])
    statuses = {c['status'] for c in checks} | {state for totals in counts.values() for state in totals}
    if order['status'] == 'needs-evidence':
        statuses.add('needs-evidence')
    if matched != len(source) or matched != len(target):
        statuses.add('different')
    if any(row['pairStatus'] == 'unverified' for row in rows):
        statuses.add('needs-evidence')
    grouping_report = {'status': 'not-requested'}
    if grouping is not None:
        from .sale_group_audit import audit_sale_groups
        grouping_report = audit_sale_groups(grouping, target_shop, tid, right)
        statuses.add(grouping_report['status'])
    status = ('needs-evidence' if 'needs-evidence' in statuses else
              'differences-observed' if 'different' in statuses else 'existing-skus-match')
    report = {'ok': status == 'existing-skus-match', 'status': status, 'scope': 'selected-product-pair',
              'checkedAt': datetime.now(timezone.utc).isoformat(), 'platformWrites': 0,
              'sourceShop': source_shop, 'targetShop': target_shop, 'sourceProductId': sid, 'targetProductId': tid,
              'sourceProductName': left['productInfo'].get('productName'), 'targetProductName': right['productInfo'].get('productName'),
              'sourceSelectedSkuId': args.source_sku_id, 'targetSelectedSkuId': args.target_sku_id,
              'sourceSkuCount': len(source), 'targetSkuCount': len(target), 'matchedSkuCount': matched,
              'skuCountShortfall': max(0, len(source) - len(target)),
              'confirmedAbsentSourceSkuCount': sum(row['pairStatus'] == 'absent-from-target-readback' for row in rows),
              'unmatchedSourceSkuCount': len(source) - matched, 'unmatchedTargetSkuCount': len(target) - matched,
              'readbackView': 'seller-product-detail', 'consumerPageStatus': 'unchecked', 'buyerPurchaseStatus': 'unverified',
              'stockEvidence': {'detailStock': 'skuList[].stockNum', 'serviceStock': 'GET /rest/sp-product/v0/sku-stocks'},
              'targetImageBaseline': 'not-provided', 'imageEvidence': 'current-sku-logo-and-resolved-main-slot-1', 'skuLinkOrder': order,
              'fieldCounts': counts, 'checks': checks, 'merchantGrouping': grouping_report}
    out = safe_join(merchant_home(), 'work/shop-copy-comparisons/' + uuid4().hex)
    out.mkdir(parents=True)
    csv_file = (args.csv or out / 'sku-comparison.csv').absolute()
    with csv_file.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows({k: _csv_value(v) for k, v in row.items()} for row in rows)
    report_file = out / 'comparison.json'
    report.update(csvFile=str(csv_file), reportFile=str(report_file))
    atomic_json(report_file, {**report, 'rows': rows, 'unmatchedTargetSkuIds': unmatched_targets})
    return report
