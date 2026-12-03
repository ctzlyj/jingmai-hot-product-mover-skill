"""Verify that the read-only comparison can prove rendered labels using synthetic historical publications."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import re

import pop_copy_existing_contract as existing


def published_text(value):
    return ' '.join(re.sub(r'[^\u4e00-\u9fffA-Za-z0-9 ]', ' ', value).split())


def sample(case):
    ni, nj = (23, 13) if case.startswith('rack') else (17, 17) if case.startswith('kit') else (2, 2)
    payload, pairs = existing.sample('retained-target-images'), {}
    for source, profile in ((True, 'fixture-source'), (False, 'fixture-target')):
        blob = payload[profile]
        pid = blob['selected']
        rows = []
        for i in range(ni):
            for j in range(nj):
                n = i * nj + j
                source_id, target_id = 90001 + n * 3, 810000 - n * 7
                pairs[str(source_id)] = str(target_id)
                if case.startswith('rack'):
                    raw = [f'涂层{i + 1}【320克/M】', f'宽*高 {j + 1}.25-2.8m']
                    target = [published_text(raw[0]), raw[1].replace('*', ' ')]
                else:
                    raw = [f'面层{i + 1}【支架+底座】型：单件', f'{j + 1}.4m*8.6m（范围0.4-0.6m）']
                    target = [published_text(raw[0]), raw[1]]
                if case in ('collision', 'literal-collision'):
                    raw[0] = ['甲【宽】', '甲 宽' if case == 'literal-collision' else '甲：宽'][i]
                    target[0] = '甲 宽'
                elif case == 'semantic':
                    raw[0] = ['配件 1.5-2.5m', '型号 A-7+B'][i]
                    target[0] = published_text(raw[0])
                elif case == 'structured-official':
                    raw[0], target[0] = f'面层{i + 1}【单件】', f'面层{i + 1} 单件'
                elif case == 'drop-option':
                    target[0] = f'面层{i + 1} 支架'
                elif case == 'truncated-other' and i == 1:
                    target[0] = '新显示短名'
                attrs = []
                for dim, (left, right, rank) in enumerate(zip(raw, target, (i, j)), 1):
                    local = rank if source or dim != 1 or case not in ('collision', 'literal-collision') else 0
                    attr = {'dim': dim, 'attrId': str(50 + dim), 'attrName': ('表面', '规格')[dim - 1],
                            'attrValueAlias': left if source else right, 'attrValues': str((1000 if source else 5000) + dim * 100 + local),
                            'attrValuesSeqNo': (ni - rank if case == 'kit-reordered' and dim == 1 and not source else local + 1)}
                    if dim == 2 and not case.startswith('rack'):
                        attr['templateSkuProps'] = [{'id': 'length', 'value': str(j + 1) + '.4', 'unit': 'm'},
                                                    {'id': 'extra', 'value': '0.4-0.6m'}]
                    if dim == 1 and case == 'structured-official':
                        attr['templateSkuProps'] = [{'id': 'finish', 'value': f'面层{i + 1}'}, {'id': 'pack', 'value': '单件'}]
                    if dim == 2 and case == 'wrong-unit' and not source:
                        attr['templateSkuProps'][0]['unit'] = 'cm'
                    attrs.append(attr)
                rows.append({'skuId': source_id if source else target_id, 'productId': pid, 'saleAttrs': attrs,
                             'outerId': 'SHARED' if ni == 2 else f'MIG-{n}', 'priceInfo': {'jdPrice': '7.30'},
                             'stockNum': 0, 'skuEnableStatus': 1})
        blob['detail']['skuList'] = rows[::2] + rows[1::2] if source else list(reversed(rows))
        if case == 'literal-collision' and not source:
            blob['detail']['skuList'] = rows[2:]
        blob['detail']['material'] = {}
        blob['service'] = [{'productId': pid, 'skuId': r['skuId'], 'stockNum': 0, 'warehouseId': 0}
                           for r in blob['detail']['skuList']]
    return payload, pairs


def exercise(call, state, tool, baseline):
    def compare(case, history=False):
        payload, pairs = sample(case)
        args = []
        if history:
            from test_read_only_alias_evidence import write_history
            directory = state / ('archive-' + case)
            configs = [json.loads((state / (name + '.json')).read_text())['store'] for name in ('source', 'target')]
            source_detail = payload['fixture-source']['detail']
            archived_target = deepcopy(payload['fixture-target']['detail'])
            if case == 'literal-collision':
                # The current target lost two rows after the original four-row publication.
                for row in deepcopy(archived_target['skuList']):
                    row['skuId'] += 14
                    archived_target['skuList'].append(row)
            raw_by_target = {pairs[str(r['skuId'])]: r['saleAttrs'] for r in source_detail['skuList']}
            for row in archived_target['skuList']:
                for sent, original in zip(row['saleAttrs'], raw_by_target[str(row['skuId'])]):
                    sent['attrValueAlias'] = published_text(original['attrValueAlias'])
                    if case == 'rack-partial' and original['dim'] == 2 and original['attrValuesSeqNo'] > 8:
                        sent['attrValueAlias'] = str(original['attrValuesSeqNo']) + 'cm'
            write_history(directory, source_detail, archived_target, *configs, pairs)
            args = ['--history-dir', str(directory)]
        report, _ = call(case, args, payload)
        return report, pairs

    if baseline:
        old = [compare(case)[0] for case in ('rack', 'kit')]
        counts = [(r['sourceSkuCount'], r['matchedSkuCount']) for r in old]
        print(json.dumps({'oldCompareExisting': counts, 'platformWrites': [r['platformWrites'] for r in old]}))
        assert counts == [(299, 299), (289, 289)], 'old normal entry loses every display-rewritten pair'
        return

    for case, expected in (('rack', 299), ('kit', 289), ('kit-reordered', 289)):
        report, pairs = compare(case, True)
        assert report['matchedSkuCount'] == expected, (case, report['matchedSkuCount'], report.get('aliasEvidence'))
        assert all(pairs[r['sourceSkuId']] == r['targetSkuId'] and r['targetUrl'].endswith(r['targetSkuId'] + '.html')
                   and r['pairAssessment'] == 'evidenced-display-rewrite' for r in report['rows'])
        assert all(r['specifications'] and r['targetSpecifications'] for r in report['rows'])
        assert len(report['targetSkuSpecifications']) == expected and not report['ok']
        assert report['checks'][0]['commonRelativeOrder'] == ('different' if case == 'kit-reordered' else 'verified')
    unproved, _ = compare('rack-no-history')
    assert not unproved['matchedSkuCount'] and all(r['pairAssessment'] == 'candidate-only' and not r['targetUrl'] for r in unproved['rows'])
    assert len(unproved['targetSkuSpecifications']) == 299
    partial, _ = compare('rack-partial', True)
    assert partial['pairAssessments'] == {'evidenced-display-rewrite': 184, 'candidate-only': 115}, partial['pairAssessments']
    assert partial['confirmedAbsentSourceSkuCount'] == 0
    assert partial['candidateCorroborationCount'] == 115
    assert all(r['candidateCorroboration'] == 'unique-merchant-code' and r['merchantSkuStatus'] == 'unpaired'
               for r in partial['rows'] if r['pairAssessment'] == 'candidate-only')
    assert all(not r['targetUrl'] for r in partial['rows'] if r['pairAssessment'] == 'candidate-only')
    remnant, _ = compare('truncated-other', True)
    axis = remnant['checks'][0]
    assert axis['status'] == 'needs-evidence' and not axis['missingFromTarget'] and not axis['extraInTarget']
    assert len(axis['unverifiedSourceValues']) == len(axis['unverifiedTargetValues']) == 1
    for case in ('collision', 'literal-collision', 'semantic', 'wrong-unit', 'drop-option'):
        report, _ = compare(case, True)
        assert not report['matchedSkuCount'] and all(not r['targetUrl'] for r in report['rows']), case
        assert report['candidateCorroborationCount'] == 0
        if case == 'literal-collision':
            assert report['pairAssessments'] == {'ambiguous': 4} and not report['confirmedAbsentSourceSkuCount']
    structured, pairs = compare('structured-official')
    assert structured['matchedSkuCount'] == len(pairs), structured['rows']
    calls = [json.loads(line) for line in (tool / 'calls.jsonl').read_text(encoding='utf8').splitlines()]
    assert all(method == 'GET' for method, _, _, _ in calls)
    assert len([p for _, url, _, p in calls if url.endswith('/products/{productId}')]) == 2 * 12
    print(json.dumps({'sourceProducts': [299, 289], 'verifiedRows': 588, 'platformWrites': 0}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--entry-json', type=json.loads)
    parser.add_argument('--merchant-root', type=Path)
    parser.add_argument('--baseline', action='store_true')
    options = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    merchant = options.merchant_root
    if not options.entry_json and not merchant and (root / 'scripts/merchant.py').is_file():
        merchant = root
    existing.run(root, options.entry_json, merchant, contract=lambda *args: exercise(*args, options.baseline))
