"""Corroborate candidate-only results using the original application's saved target readback."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from . import pop_copy_pairing as pairing
from .read_only_alias_evidence import EvidenceGap, _folder, _require, _same_shop
from .safety import SafetyError, read_json, safe_join
from .shop_copy_history import _accepted_publication


def _read_application(root, report):
    target = str(report['targetProductId'])
    source = str(report['sourceProductId'])
    history = report.get('aliasEvidence') or {}
    _require(history.get('status') == 'verified', '原对账没有已核的发布正文')
    source_config = read_json(safe_join(root, 'source.shop.json'), {})
    _require(_same_shop(source_config.get('store'), report['sourceShop']), '原任务的源店不符')
    relative = f'raw/{target}.json'
    raw_bytes = safe_join(root, relative).read_bytes()
    raw = json.loads(raw_bytes.decode('utf-8-sig'))
    if 'data' in raw:
        _require(raw.get('success') is True and not raw.get('errorList'), '历史目标申请查询没有成功回执')
        raw = raw['data']
    info = raw['applyInfo']
    _require(pairing._product_id(report['targetShop'], raw) == target and str(info.get('draftComputeStatus')) == '2',
             '历史读回缺少所选目标商品或有效的申请状态')
    for ref in history.get('receipts', []):
        if str(ref['applyId']) != str(info['applyId']):
            continue
        state_file = safe_join(root, ref['stateFile'])
        state = read_json(state_file, {})
        _require(str(state.get('sourceSpu')) == source and str(state.get('applyId')) == str(info['applyId'])
                 and _same_shop(state.get('store'), report['targetShop'])
                 and state.get('payloadSha256') == ref['payloadSha256'], '历史申请与已核两店发布任务不符')
        member = _folder(root, state_file, state, source)
        listing = read_json(safe_join(member, 'listing.json'))
        publication = safe_join(member, '.pipeline/publish')
        _require(safe_join(root, ref['bodyFile']) == publication / 'publish-body.json'
                 and safe_join(root, ref['responseFile']) == publication / 'publish-response.json'
                 and _accepted_publication(publication, state, target, listing['product']['title'],
                                           str(listing['category']['id']), str(listing['product']['itemNumber'])),
                 '发布正文哈希、平台受理或商品身份无法复核')
        receipt = {**ref, 'applicationReadback': relative, 'readbackSha256': sha256(raw_bytes).hexdigest(),
                   'dataVersion': info.get('dataVersion'), 'draftComputeStatus': info['draftComputeStatus']}
        return pairing.sku_rows(raw, target), receipt
    raise EvidenceGap('历史读回没有对应到原报告的已受理申请')


def _coordinate(axes, values):
    if not axes or set(values) != {a['attrId'] for a in axes} or len(values) != len(axes):
        return None
    result = []
    for axis in axes:
        shape = pairing._spec_signature([{**axis, 'value': ''}])
        value = values[axis['attrId']]
        if shape is None or not isinstance(value, str) or not value:
            return None
        result.append((axis['dimension'], axis['attrId'], shape, value))
    return tuple(sorted(result))


def _target_coordinate(attrs, field):
    axes = pairing._specs({'saleAttrs': attrs})
    if not axes:
        return None
    values = {str(a['attrId']): str(a[field]) for a in attrs if a.get(field) not in (None, '')}
    return _coordinate(axes, values)


def _corroborate(report, confirmed, older):
    source_rows = {r['sourceSkuId']: r for r in report['rows']}
    current = report['targetSkuSpecifications']
    sent = {}
    for sid, row in source_rows.items():
        values = {a['attrId']: a['value'] for a in row.get('submittedDisplayValues', [])}
        sent[sid] = _coordinate(row.get('specifications'), values)
    multiplicity = Counter(sent.values())
    old_index = defaultdict(list)
    for tid, row in older.items():
        old_index[_target_coordinate(row.get('saleAttrs'), 'attrValueAlias')].append(tid)

    now_index = defaultdict(list)
    now_coordinates = {}
    for tid, attrs in current.items():
        point = _target_coordinate(attrs, 'attrValues')
        now_coordinates[tid] = point
        now_index[point].append(tid)

    # Links are per value on a specific axis. Two source values may never borrow one target ID.
    links, reverse = defaultdict(set), defaultdict(set)
    def note(axis, source_value, target_value_id):
        links[axis, source_value].add(target_value_id)
        reverse[axis, target_value_id].add(source_value)

    for check in report.get('checks', []):
        field = check.get('field', '').split('.')
        if len(field) != 3 or field[0] != 'saleValueOrder':
            continue
        axis = (int(field[1]), field[2])
        for mapping in check.get('valueMapping', []):
            if mapping.get('basis') in ('exact-display-and-structure', 'official-structured-value-rendering',
                                        'verified-historical-submitted-alias') and mapping.get('targetValueId'):
                note(axis, mapping['source'], str(mapping['targetValueId']))

    result, replaced = {}, {}
    for sid, candidate in confirmed.items():
        key = sent.get(sid)
        old = old_index.get(key, [])
        if key is None or multiplicity[key] != 1 or len(old) != 1:
            continue
        previous = old[0]
        if previous not in current:
            replaced[sid] = previous
            continue
        if previous != candidate:
            result[sid] = {'targetSkuId': previous, 'historicalTargetSkuId': previous,
                           'basis': 'conflicting-stable-target-id'}
            continue
        result[sid] = {'targetSkuId': candidate, 'historicalTargetSkuId': previous, 'basis': 'stable-target-id'}
        point = now_coordinates[candidate]
        if point:
            current_ids = {(dim, aid, shape): vid for dim, aid, shape, vid in point}
            for axis in source_rows[sid]['specifications']:
                ident = (axis['dimension'], axis['attrId'])
                target_value = current_ids.get((*ident, pairing._spec_signature([{**axis, 'value': ''}])))
                if target_value is not None:
                    note(ident, axis['value'], target_value)

    for sid, previous in replaced.items():
        axes = source_rows[sid]['specifications']
        values = {}
        for a in axes:
            axis = (a['dimension'], a['attrId'])
            ids = links[axis, a['value']]
            if len(ids) == 1:
                value_id, = ids
                if reverse[axis, value_id] == {a['value']}:
                    values[a['attrId']] = value_id
        point = _coordinate(axes, values)
        tid = confirmed[sid]
        if point is not None and now_index[point] == [tid] and tid not in older:
            result[sid] = {'targetSkuId': tid, 'historicalTargetSkuId': previous, 'basis': 'rebuilt-target-value-axes'}
    return result


def corroborate_candidates(report, confirmed_rows, history_dir):
    out = {'status': 'not-provided' if history_dir is None else 'needs-evidence', 'rows': {}, 'receipts': []}
    if history_dir is None:
        return out
    try:
        older, receipt = _read_application(Path(history_dir).absolute(), report)
        confirmed = {r['sourceSkuId']: r['targetSkuId'] for r in confirmed_rows}
        rows = _corroborate(report, confirmed, older)
        out.update(status='readback-checked', rows=rows, receipts=[receipt])
    except (EvidenceGap, SafetyError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        out['reason'] = str(error) if isinstance(error, EvidenceGap) else '原目标读回、发布回执或规格格式无法核实'
    return out
