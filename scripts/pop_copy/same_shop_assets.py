"""Copy verified existing material slots to independently paired SKUs in the same shop."""
from collections import Counter
from pathlib import Path

from . import pop_copy_pairing as copy
from . import shop_copy_materials as material
from .safety import atomic_json, read_json
from .state import FileLock


def _video(row, sid, pid):
    if str(row.get('productId', pid)) != pid:
        raise ValueError('video belongs to another product')
    values = row.get('materials')
    if values is None and set(row) <= {'skuId', 'productId'}:
        values = []
    if not isinstance(values, list) or len(values) > 1:
        raise ValueError('ambiguous video slots')
    if not values:
        return {'audit': 'empty'}
    item = values[0]
    if int(item['materialType']) != 42 or str(item.get('skuId', sid)) != sid or int(item['order']) != 1:
        raise ValueError('unexpected video slot')
    data = item['videoMaterial']
    if not isinstance(data, dict) or int(data['videoId']) <= 0:
        raise ValueError('missing video identity')
    keys = ('indexImage', 'videoFrom', 'videoId', 'jdVideoId', 'title', 'duration', 'tagOrder', 'tagId', 'tagName')
    content = {key: data[key] for key in keys if key in data}
    audit = {'3': 'pending', '4': 'approved', '5': 'rejected'}.get(str(item.get('status', item.get('relationStatus'))), 'unknown')
    return {'audit': audit, 'content': content}


def _videos(api, shop, pid, ids):
    result = {sid: {'audit': 'unreported'} for sid in ids}
    for start in range(0, len(ids), 50):
        batch = ids[start:start + 50]
        try:
            reply = api.get('jdo-product-material', material.READ,
                            {'skuIds': list(map(int, batch)), 'materialTypes': [42], 'scopeSet': [3]})
            if reply.get('success') is not True or reply.get('errorList') or not isinstance(reply.get('data'), list):
                continue
            rows = reply['data']
            returned = [str(row['skuId']) for row in rows]
            if len(returned) != len(set(returned)) or not set(returned) <= set(batch):
                continue
            for sid, row in zip(returned, rows):
                try:
                    result[sid] = _video(row, sid, pid)
                except (KeyError, TypeError, ValueError):
                    pass
        except (RuntimeError, OSError, KeyError, TypeError, ValueError):
            continue
    material._same_session(api, shop)
    return result


def capture(entry, shop, detail):
    shop = copy._shop(shop)
    pid = copy._product_id(shop, detail)
    rows = copy.sku_rows(detail, pid)
    ids = list(rows)
    snapshot, gaps, _ = material.snapshot(entry.api, pid, ids, shop)
    videos = _videos(entry.api, shop, pid, ids)
    status = 'needs-evidence' if any(gaps.values()) or any(v['audit'] in ('unknown', 'unreported') for v in videos.values()) else 'captured'
    return {'shop': shop, 'productId': pid, 'status': status,
            'specs': {sid: copy._specs(row) for sid, row in rows.items()},
            'materials': {sid: [{'type': kind, 'order': order, 'audit': value['audit'], 'content': value['content']}
                                for (kind, order), value in sorted(slots.items())]
                          for sid, slots in snapshot.items()},
            'gaps': {sid: sorted(int(kind) for kind in missing) for sid, missing in gaps.items()},
            'videos': videos}


def _material_view(snapshot):
    return ({sid: {(i['type'], i['order']): i for i in slots} for sid, slots in snapshot['materials'].items()},
            {sid: dict.fromkeys(kinds) for sid, kinds in snapshot['gaps'].items()}, {})


def _video_state(source, target):
    left = source['audit']
    right = target['audit']
    if left == 'empty':
        return 'source-empty' if right == 'empty' else 'target-' + ('unreported' if right == 'unreported' else 'only-preserved')
    if left != 'approved':
        return 'source-' + left
    if right == 'empty':
        content = source['content']
        required = ('videoId', 'jdVideoId', 'videoFrom', 'indexImage', 'title', 'duration', 'tagId', 'tagName', 'tagOrder')
        return 'target-missing' if all(content.get(k) not in (None, '') for k in required) else 'source-metadata-incomplete'
    if right == 'unreported':
        return 'target-unreported'
    if any(str(source['content'].get(k)) != str(target['content'].get(k)) for k in ('videoId', 'jdVideoId', 'tagId')):
        return 'different'
    return 'matched-approved' if right == 'approved' else 'target-' + right


def _plan(source, target):
    pairing = copy.pair_copy_skus(*({sid: {'specifications': value} for sid, value in snap['specs'].items()}
                                     for snap in (source, target)))
    report, changes = material.compare_slots(_material_view(source), _material_view(target), pairing)
    videos = []
    requests = [('jdo-api-830', {'skuMaterials': rows}) for rows in material._request_rows(changes, target['productId'])]
    for sid, source_video in source['videos'].items():
        tid = pairing['pairs'].get(sid)
        state = _video_state(source_video, target['videos'][tid]) if tid else 'unpaired'
        videos.append({'sourceSkuId': sid, 'targetSkuId': tid, 'state': state})
        if state == 'target-missing':
            requests.append(('jdo-product-material', {'skuMaterials': [{'productId': int(target['productId']),
                'skuId': int(tid), 'materials': [{'materialType': 42, 'order': 1, 'videoMaterial': source_video['content']}]}]}))
    for row in report['checks']:
        for side in ('source', 'target'):
            row.pop(side, None)
    unpaired = bool(pairing['reasons'] or report['unpairedTarget'])
    def section(checks):
        counts = dict(Counter(row['state'] for row in checks))
        status = 'verified'
        if unpaired or set(counts) - {'matched-approved', 'source-empty'}:
            status = 'incomplete'
        elif not counts.get('matched-approved'):
            status = 'not-applicable'
        return {'status': status, 'counts': counts, 'checks': checks}
    return {'materials': section(report['checks']), 'video': section(videos), 'pairedSkuCount': len(pairing['pairs']),
            'missingSkuPairs': pairing['reasons'], 'unpairedTarget': report['unpairedTarget']}, requests


def reconcile(entry, shop, source_detail, target_detail, frozen_assets, task_dir, *, write=False):
    root = Path(task_dir) / 'same-shop-assets'
    root.mkdir(parents=True, exist_ok=True)
    with FileLock(root / 'assets.lock'):
        source = capture(entry, shop, source_detail)
        if source != frozen_assets:
            raise ValueError('源商品规格或素材自快照以来发生变化，请重新核对')
        target = capture(entry, shop, target_detail)
        if source['productId'] == target['productId'] or set(source['specs']) & set(target['specs']):
            raise ValueError('源目标商品或 SKU 身份重叠')
        report, requests = _plan(source, target)
        signature = entry.digest([source['shop'], source['productId'], target['productId']])
        ledger_path = root / (signature + '.json')
        ledger = read_json(ledger_path, {})
        writes = 0
        if write and not report['missingSkuPairs'] and not report['unpairedTarget']:
            for skill, body in requests:
                # Refresh only this batch. A target slot may have appeared since the first read.
                rows = body['skuMaterials']
                ids = [str(row['skuId']) for row in rows]
                if skill == 'jdo-product-material':
                    latest = _videos(entry.api, shop, target['productId'], ids)
                    if latest[ids[0]]['audit'] != 'empty':
                        continue
                else:
                    slots, gaps, _ = material.snapshot(entry.api, target['productId'], ids, shop)
                    for row in rows:
                        sid = str(row['skuId'])
                        row['materials'] = [i for i in row['materials'] if i['materialType'] not in gaps[sid]
                                            and (i['materialType'], i['order']) not in slots[sid]]
                for row in rows:
                    row['materials'] = [i for i in row['materials'] if
                        f"{row['skuId']}/{i['materialType']}/{i['order']}" not in ledger]
                body['skuMaterials'] = [row for row in rows if row['materials']]
                if not body['skuMaterials']:
                    continue
                keys = material._keys(body['skuMaterials'])
                body_path = root / (entry.digest(body) + '.json')
                atomic_json(body_path, body)
                material._same_session(entry.api, shop)
                ledger.update(dict.fromkeys(keys, 'outcome-unknown'))
                atomic_json(ledger_path, ledger)
                writes += 1
                try:
                    reply = entry.api.run_jdo_large(skill_id=skill, method='POST', url=material.WRITE,
                                                    body_path=body_path, yes=True)
                    outcome, _ = material._write_outcome(reply, body)
                    ledger.update(dict.fromkeys(keys, outcome))
                    atomic_json(ledger_path, ledger)
                except (OSError, RuntimeError):
                    break
                if outcome != 'response-received':
                    break
            if writes:
                target = capture(entry, shop, entry.read_owned_detail(target['productId']))
                report, _ = _plan(source, target)
        path = root / 'asset-report.json'
        report.update(platformWrites=writes, reportFile=str(path))
        atomic_json(path, report)
        return report
