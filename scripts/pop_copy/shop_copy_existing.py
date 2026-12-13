"""Read selected live products or warehouse stock without advancing a copy task."""
import csv
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from uuid import uuid4

from . import pop_copy_pairing as pairing
from .read_only_alias_evidence import load_read_only_alias_evidence
from .read_only_alias_pairs import amend_order_check, compare_read_only_aliases
from .safety import SafetyError, atomic_json, read_json, safe_join
from .sale_group_audit import audit_sale_groups, target_sale_values
from .sale_value_order import compare_orders, observed_order, publication_rows
from .state import merchant_home
from .target_image_baseline import compare_target_images


def register(subs):
    stock = subs.add_parser('warehouse-snapshot', help='只读核对本店指定 SKU 的分仓现存量')
    stock.add_argument('--config', type=Path, action='append', required=True)
    stock.add_argument('--profile', action='append', required=True)
    stock.add_argument('--product-id', action='append', required=True, metavar='SPU')
    stock.add_argument('--sku-id', action='append', required=True, metavar='SKU')
    parser = subs.add_parser('compare-existing', help='只读核对指定两店已有商品，导出按源规格排序的全部 SKU')
    for side in ('source', 'target'):
        parser.add_argument(f'--{side}-config', type=Path, required=True)
        parser.add_argument(f'--{side}-profile', required=True)
        parser.add_argument(f'--{side}-product-id', action='append', required=True, metavar='SPU')
        parser.add_argument(f'--{side}-sku-id', help='原交办给出的链接 SKU，核对其属于所选商品')
    parser.add_argument('--csv', type=Path, help='保存到指定的新 CSV 文件，默认随 JSON 回执保存')
    parser.add_argument('--grouping-file', type=Path, help='本次商家指定的目标规格分组 JSON')
    parser.add_argument('--history-dir', type=Path, help='原搬家工作目录，用已受理的发布体核对销售别名')
    parser.add_argument('--target-image-baseline', type=Path, help='同一安装内早先核对该目标商品的 comparison.json')


def _id(value):
    return re.fullmatch('[1-9][0-9]*', str(value)) is not None


def _selection(ids, sku):
    if len(ids) != 1 or not _id(ids[0]) or (sku is not None and not _id(sku)):
        raise ValueError('每侧须指定唯一一个已确认的商品编号，链接 SKU 须来自本次交办')
    return ids[0]


def _stock_number(value):
    # The stock service can report a negative balance. Zero and an absent field have different meanings.
    return int(value) if re.fullmatch(r'[+-]?[0-9]+', str(value)) else None


_STOCK_FIELDS = ('skuId', 'productId', 'warehouseId', 'storeId', 'stockNum', 'reserveNum',
                 'orderBookingNum', 'unpaidBookingNum', 'appBookingNum', 'notForSaleNum')


def _complete_stock_response(reply, count):
    meta = reply.get('paginationData')
    for obj in (reply, meta if isinstance(meta, dict) else {}):
        if any(str(obj.get(key, False)).lower() not in ('false', '0', 'none') for key in ('hasMore', 'hasNext', 'hasNextPage')):
            return False
    if 'paginationData' not in reply or meta is None:
        return True  # The stock-list contract uses skuIdList and does not require pagination parameters.
    return (isinstance(meta, dict) and _stock_number(meta.get('totalItems')) == count
            and _stock_number(meta.get('pageNum', meta.get('currentPage', 1))) == 1
            and _stock_number(meta.get('totalPages', 1)) in (0, 1))


def _stock_result(rows, gap):
    evidence = {'rows': rows, 'value': None}
    if gap or not rows:
        return {**evidence, 'basis': gap or 'no-stock-row'}
    by_location = {}
    for row in rows:
        location = tuple(str(row.get(k)) if row.get(k) is not None else None for k in ('warehouseId', 'storeId'))
        by_location.setdefault(location, []).append(row)
    for observations in by_location.values():
        if len(observations) > 1:
            reason = 'duplicate-location' if all(r == observations[0] for r in observations) else 'conflicting-location'
            return {**evidence, 'basis': reason}
    # Warehouse 0 is documented as unpartitioned. Other warehouse/store IDs are shop-local.
    if len(rows) == 1 and ('0', None) in by_location:
        value = _stock_number(rows[0].get('stockNum'))
        return {**evidence, 'value': value, 'basis': 'unpartitioned-warehouse' if value is not None else 'missing-stock-number'}
    return {**evidence, 'basis': 'location-rows-only' if (None, None) not in by_location else 'location-unreported'}


def _check_owner(record, shop):
    if any(key in record and str(record[key]) != str(shop[key]) for key in ('shopId', 'venderId')):
        raise ValueError('分仓库存与本次核验的店铺身份不匹配')


def _read_stocks(api, product_id, sku_rows, *, expected_shop=None):
    ids = list(sku_rows)
    observations = {}
    requests = []
    for offset in range(0, len(ids), 20):
        chunk = ids[offset:offset + 20]
        by_sku = {sid: [] for sid in chunk}
        gap = None
        pagination = None
        try:
            reply = api.get('jdo-product-status', '/rest/sp-product/v0/sku-stocks',
                            {'skuIdList': [int(sid) for sid in chunk], 'venderScene': 1})
            if expected_shop is not None:
                if not isinstance(reply, dict) or reply.get('success') is not True or reply.get('errorList'):
                    raise ValueError('库存服务没有返回明确成功的回执，请复核本店原查询')
                _check_owner(reply, expected_shop)
            rows = reply.get('data')
            pagination = reply.get('paginationData')
            if not isinstance(rows, list):
                rows, gap = [], 'unreadable-response'
            elif not _complete_stock_response(reply, len(rows)):
                gap = 'partial-response'
            elif expected_shop is not None:
                for meta in (reply, pagination or {}):
                    if (meta.get('complete', True) is not True or meta.get('partial') or meta.get('truncated')
                            or meta.get('ok', True) is not True or meta.get('success', True) is not True
                            or meta.get('errorList')):
                        gap = 'partial-response'
                        break
                    if (any(_stock_number(meta[k]) != 1 for k in ('pageNum', 'currentPage', 'totalPages') if k in meta)
                            or ('totalItems' in meta and _stock_number(meta['totalItems']) != len(rows))):
                        gap = 'partial-response'
            for item in rows:
                if not isinstance(item, dict):
                    gap = 'unreadable-response'
                    continue
                if expected_shop is not None:
                    _check_owner(item, expected_shop)
                sid = str(item.get('skuId'))
                if sid not in by_sku or str(item.get('productId', product_id)) != product_id:
                    raise ValueError('库存服务回执包含本次商品或查询范围外的 SKU')
                by_sku[sid].append({k: item[k] for k in _STOCK_FIELDS if k in item})
        except api.JdoError:
            gap = 'request-failed'
        observations.update({sid: _stock_result(rows, gap) for sid, rows in by_sku.items()})
        requests.append({'skuIds': chunk, 'returnedRows': sum(map(len, by_sku.values())),
                         'status': gap or 'received', 'paginationData': pagination})
    return observations, requests


def _read_side(entry, config, profile, product_id, selected_sku, *, warehouse_only=False):
    shop = entry.verify(config, profile)
    detail = entry.read_owned_detail(int(product_id))
    rows = pairing.sku_rows(detail, product_id)
    if not all(_id(sid) for sid in rows) or selected_sku and selected_sku not in rows:
        raise ValueError('商品回读与本次选择的链接 SKU 不符，请重新定位商品')
    if warehouse_only:
        if shop.get('profile') != profile.strip().lower() or not all(_id(shop.get(k)) for k in ('shopId', 'venderId')):
            raise ValueError('请核实本店 Profile 与店铺身份')
        for record in (detail, detail['productInfo'], rows[selected_sku]):
            _check_owner(record, shop)
        stocks, requests = _read_stocks(entry.api, product_id, [selected_sku], expected_shop=shop)
    else:
        stocks, requests = _read_stocks(entry.api, product_id, rows)
    entry.api.recheck_verified_jdo_store()
    return shop, detail, rows, stocks, requests


def warehouse_snapshot(args, entry):
    """Return only the requested SKU's complete, partitioned, nonnegative stock."""
    if any(len(values) != 1 for values in (args.config, args.profile, args.product_id, args.sku_id)):
        raise ValueError('请仅指定一个店铺配置、Profile、商品和 SKU')
    sku = args.sku_id[0]
    product = _selection(args.product_id, sku)
    shop, _, _, stocks, _ = _read_side(entry, args.config[0], args.profile[0], product, sku,
                                       warehouse_only=True)
    evidence = stocks[sku]
    if evidence['basis'] != 'location-rows-only':
        raise ValueError('分仓现存量缺失、重复或不完整，请按本店 SKU 核对库存服务的完整分仓回执')
    warehouses = []
    seen = set()
    for row in evidence['rows']:
        warehouse = str(row.get('warehouseId'))
        if not _id(warehouse) or row.get('storeId') is not None or warehouse in seen:
            raise ValueError('请核实唯一非零仓号，门店库存与未分仓库存不能用作分仓现存量')
        stock = _stock_number(row.get('stockNum'))
        if stock is None or stock < 0:
            raise ValueError('分仓现存量缺失、为负或不是整件数，请核对原仓库存后再试')
        seen.add(warehouse)
        warehouses.append({'warehouseId': warehouse, 'onHand': stock})
    return {'ok': True, 'status': 'checked', 'readOnly': True, 'source': 'jdo-cli',
            'shopId': str(shop['shopId']), 'venderId': str(shop['venderId']),
            'productId': product, 'skuId': sku, 'asOf': datetime.now(timezone.utc).isoformat(),
            'warehouses': warehouses}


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


def _axis_checks(source, target, mapping, possible):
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
        _, dim, aid = check['field'].split('.', 2)
        amend_order_check(check, (int(dim), aid), mapping, possible)
    return checks


def _fields(row, service_stock):
    service = service_stock or {'value': None, 'basis': 'unpaired', 'rows': []}
    return {'MerchantSku': str(row['outerId']) if row.get('outerId') is not None else None,
            'Price': pairing._number((row.get('priceInfo') or {}).get('jdPrice')),
            'DetailStock': _stock_number(row.get('stockNum')), 'ServiceStock': service['value'],
            'ServiceBasis': service['basis'], 'ServiceRows': service['rows'],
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
    result.update(targetSpecifications=pairing._specs(target[tid]) if tid else None,
                  candidateTargetSkuIds=pairs['candidateTargetSkuIds'].get(sid, []))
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
    source_shop, left, source, source_stocks, source_requests = _read_side(
        entry, args.source_config, args.source_profile, sid, args.source_sku_id)
    target_shop, right, target, target_stocks, target_requests = _read_side(
        entry, args.target_config, args.target_profile, tid, args.target_sku_id)
    frozen = pairing.freeze_copy(source_shop, target_shop, left)  # In memory only; no revision, task, or grant.
    strict = pairing.pair_frozen_target_skus(frozen, right)
    history = load_read_only_alias_evidence(args.history_dir, frozen, right)
    source_category = (left['productInfo'].get('categoryDetail') or {}).get('lastCategoryId')
    target_category = (right['productInfo'].get('categoryDetail') or {}).get('lastCategoryId')
    if _id(source_category) and str(source_category) == str(target_category):
        pairs, mapping, possible = compare_read_only_aliases(source, target, strict, history)
    else:
        pairs = {**strict, 'assessments': {s: 'exact' for s in strict['pairs']}, 'candidateTargetSkuIds': {}}
        mapping, possible = {}, {}
    source_ids, order = _source_order(source)
    rows = [_row(s, n if order['status'] == 'source-sale-value-order' else None, source, source_stocks, target,
                 target_stocks, pairs) for n, s in enumerate(source_ids, 1)]
    source_images = _first_images(left, source)
    target_images = _first_images(right, target)
    observations = [{'targetSkuId': sku, 'logo': data.get('logo'), 'firstImage': target_images.get(sku)}
                    for sku, data in target.items()]
    image_comparison = compare_target_images(args.target_image_baseline, target_shop, tid, observations, merchant_home())
    image_checks = {r['targetSkuId']: r for r in image_comparison['rows']}
    unmatched_targets = sorted(set(target) - set(pairs['pairs'].values()), key=int)
    codes = [{s: str(r['outerId']) for s, r in side.items()
              if r.get('outerId') is not None and str(r['outerId']).strip()} for side in (source, target)]
    source_code_counts, target_code_counts = (Counter(side.values()) for side in codes)
    for row in rows:
        row.update(sourceProductId=sid, targetProductId=tid, sourceFirstImage=source_images.get(row['sourceSkuId']),
                   targetFirstImage=target_images.get(row['targetSkuId']))
        image = image_checks.get(row['targetSkuId'], {})
        fallback = 'not-provided' if row['targetSkuId'] else 'unpaired'
        row.update(targetLogoBaselineStatus=image.get('logoStatus', fallback),
                   targetFirstImageBaselineStatus=image.get('firstImageStatus', fallback))
        if row['targetSkuId']:
            row['pairStatus'] = 'matched'
        elif not unmatched_targets and row['pairReason'] == 'no-exact-target-specifications' and not row['candidateTargetSkuIds']:
            row['pairStatus'] = 'absent-from-target-readback'
        else:
            row['pairStatus'] = 'unverified'
        row['pairAssessment'] = pairs['assessments'].get(row['sourceSkuId'], row['pairStatus'])
        submitted = history['rows'].get(row['sourceSkuId'], {}).get('values', {})
        row['submittedDisplayValues'] = [{'attrId': k, 'value': v} for k, v in submitted.items()]
        if row['pairAssessment'] == 'unverified' and row['pairReason'] in ('source-specifications-not-unique', 'target-specifications-not-unique'):
            row['pairAssessment'] = 'ambiguous'
        row['candidateCorroboration'] = None
        candidates = row['candidateTargetSkuIds']
        if row['pairAssessment'] == 'candidate-only' and len(candidates) == 1:
            code = codes[0].get(row['sourceSkuId'])
            if code and code == codes[1].get(candidates[0]) and source_code_counts[code] == target_code_counts[code] == 1:
                row['candidateCorroboration'] = 'unique-merchant-code'
    checks = _axis_checks(source, target, mapping, possible)
    counts = {field: dict(Counter(row[field] for row in rows)) for field in
              ('merchantSkuStatus', 'priceStatus', 'detailStockStatus', 'stockServiceStatus')}
    matched = len(pairs['pairs'])
    statuses = {c['status'] for c in checks} | {state for totals in counts.values() for state in totals}
    if order['status'] == 'needs-evidence':
        statuses.add('needs-evidence')
    if args.target_image_baseline:
        statuses.add(image_comparison['status'])
    if matched != len(source) or matched != len(target):
        statuses.add('different')
    if any(row['pairStatus'] == 'unverified' for row in rows):
        statuses.add('needs-evidence')
    if any(row['pairAssessment'] == 'evidenced-display-rewrite' for row in rows):
        statuses.add('different')  # Pair identity does not make the displayed labels identical.
    grouping_report = {'status': 'not-requested'}
    if grouping is not None:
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
              'aliasEvidence': {k: v for k, v in history.items() if k != 'rows'},
              'pairingScope': 'read-only-comparison', 'pairAssessments': dict(Counter(r['pairAssessment'] for r in rows)),
              'candidateCorroborationCount': sum(bool(r['candidateCorroboration']) for r in rows),
              'skuCountShortfall': max(0, len(source) - len(target)),
              'confirmedAbsentSourceSkuCount': sum(row['pairStatus'] == 'absent-from-target-readback' for row in rows),
              'unmatchedSourceSkuCount': len(source) - matched, 'unmatchedTargetSkuCount': len(target) - matched,
              'readbackView': 'seller-product-detail', 'consumerPageStatus': 'unchecked', 'buyerPurchaseStatus': 'unverified',
              'stockEvidence': {'detailStock': 'skuList[].stockNum', 'serviceStock': 'GET /rest/sp-product/v0/sku-stocks',
                                'venderScene': 1, 'comparableServiceStock': 'single-unpartitioned-warehouse-only'},
              'targetImageBaseline': image_comparison['status'], 'imageEvidence': 'current-sku-logo-and-resolved-main-slot-1',
              'targetImageComparison': {k: v for k, v in image_comparison.items() if k != 'rows'}, 'skuLinkOrder': order,
              'fieldCounts': counts, 'checks': checks, 'targetSaleValues': target_sale_values(right, tid),
              'merchantGrouping': grouping_report}
    out = safe_join(merchant_home(), 'work/shop-copy-comparisons/' + uuid4().hex)
    out.mkdir(parents=True)
    csv_file = (args.csv or out / 'sku-comparison.csv').absolute()
    with csv_file.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows({k: _csv_value(v) for k, v in row.items()} for row in rows)
    report_file = out / 'comparison.json'
    report.update(csvFile=str(csv_file), reportFile=str(report_file))
    target_specs = {t: [{k: a[k] for k in ('dim', 'indexId', 'attrId', 'attrName', 'attrValues', 'attrValueAlias',
                                            'attrValuesSeqNo', 'templateSkuProps') if k in a}
                        for a in target[t].get('saleAttrs') or []] if isinstance(target[t].get('saleAttrs'), list) else None
                    for t in target}
    atomic_json(report_file, {**report, 'rows': rows, 'unmatchedTargetSkuIds': unmatched_targets,
                              'aliasValueMappings': [{'dimension': dim, 'attrId': aid,
                                                      'values': [{'source': s, **v} for s, v in items.items()]}
                                                     for (dim, aid), items in sorted(mapping.items())],
                              'targetSkuSpecifications': target_specs,
                              'targetImageObservations': observations, 'targetImageComparison': image_comparison,
                              'unmatchedTargetStocks': {s: target_stocks[s] for s in unmatched_targets},
                              'stockServiceRequests': {'source': source_requests, 'target': target_requests}})
    return report
