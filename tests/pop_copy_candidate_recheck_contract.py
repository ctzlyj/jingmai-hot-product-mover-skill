"""Recheck a synthetic 0.4.41 comparison through the normal host without an official call."""
import argparse
import csv
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

import pop_copy_contract as support


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf8')


def fixture(path):
    # An acoustic-panel catalogue. All measurements and identities are synthetic.
    colors = [f'涂层{i}【亚光】' for i in range(23)]
    finishes = [f'涂层{i} 亚光' for i in range(23)]
    measures = [f'【适用开口0.{i+30}-0.{i+52}m】（面板宽1.{i+10}*高1.73m）' for i in range(13)]
    rows, targets, missing = [], {}, []
    for i in range(23):
        for j in range(13):
            idx = i * 13 + j
            sid, tid = str(140001 + idx * 3), str(840005 - idx * 7)
            a = {'dimension':1, 'attrId':'51','name':'涂层','value':colors[i]}
            b = {'dimension':2, 'attrId':'62','name':'适用范围','value':measures[j]}
            matched = j < 8
            targets[tid] = [
                {'dim':1,'attrId':'51','attrName':'涂层','attrValueAlias':finishes[i],'attrValues':str(500+i),'attrValuesSeqNo':i+1},
                {'dim':2,'attrId':'62','attrName':'适用范围','attrValueAlias':measures[j].replace('*',' '),'attrValues':str(700+j),'attrValuesSeqNo':j+1}]
            rows.append({'sourceProductId':'701','targetProductId':'802','sourceSkuId':sid,
                         'targetSkuId':tid if matched else None,'specifications':[a,b],
                         'pairStatus':'matched' if matched else 'unverified',
                         'pairAssessment':'evidenced-display-rewrite' if matched else 'candidate-only',
                         'candidateTargetSkuIds':[] if matched else [tid], 'sourceMerchantSku':'DUPLICATED',
                         'candidateCorroboration':None, 'submittedDisplayValues':[{'attrId':'62','value':'27x39cm'}]})
            if not matched:
                missing.append(tid)
    return {'scope':'selected-product-pair','pairingScope':'read-only-comparison','readbackView':'seller-product-detail',
            'platformWrites':0, 'checkedAt':datetime.now(timezone.utc).isoformat(), 'reportFile':str(path),
            'sourceShop':{'profile':'source-test','shopId':'11','venderId':'111','shopName':'Test source'},
            'targetShop':{'profile':'target-test','shopId':'12','venderId':'112','shopName':'Test target'},
            'sourceProductId':'701','targetProductId':'802','sourceSkuCount':299,'targetSkuCount':299,
            'matchedSkuCount':184,'unmatchedSourceSkuCount':115,'unmatchedTargetSkuCount':115,
            'unmatchedTargetSkuIds':missing,'rows':rows,'targetSkuSpecifications':targets,
            'pairAssessments':{'evidenced-display-rewrite':184,'candidate-only':115},
            'aliasEvidence':{'status':'verified','receipts':[{'payloadSha256':'a'*64,'applyId':'123'}]},
            'aliasValueMappings':[{'dimension':1,'attrId':'51','values':[
                {'source':c,'target':d,'sourceValueId':str(100+i),'targetValueId':str(500+i),
                 'basis':'verified-historical-submitted-alias','witnessText':d} for i,(c,d) in enumerate(zip(colors,finishes))]}]}


def history_fixture(root, report):
    from test_read_only_alias_evidence import write_history
    source = {'productInfo':{'productId':701}, 'skuList':[]}
    old = {'productInfo':{'productId':802}, 'skuList':[]}
    pairs = {}
    for k,row in enumerate(report['rows']):
        i, j = divmod(k, 13)
        sid = row['sourceSkuId']
        current = row['targetSkuId'] or row['candidateTargetSkuIds'][0]
        previous = str(99000+k) if i >= 21 else current
        attrs, sent = [], []
        for axis in row['specifications']:
            dim = axis['dimension']
            attr = {'dim':dim,'attrId':axis['attrId'],'attrName':axis['name'],'attrValueAlias':axis['value'],
                    'attrValues':f'S{dim}-{i if dim==1 else j}'}
            attrs.append(attr)
            sent.append({**attr,'attrValueAlias':f'合成旧涂层{i}' if dim==1 else f'{j+17}x25cm'})
        source['skuList'].append({'productId':701,'skuId':sid,'saleAttrs':attrs})
        old['skuList'].append({'productId':802,'skuId':previous,'saleAttrs':sent})
        pairs[sid] = previous
        row['submittedDisplayValues'] = [{'attrId':a['attrId'],'value':a['attrValueAlias']} for a in sent]
    state_file = write_history(root, source, old, report['sourceShop'], report['targetShop'], pairs)
    state = json.loads(state_file.read_bytes())
    report['aliasEvidence'] = {'status':'verified','receipts':[{
        'stateFile':state_file.relative_to(root).as_posix(),
        'bodyFile':Path(state['payloads']['paths']['publish']).relative_to(root).as_posix(),
        'responseFile':Path(state['publishResponse']).relative_to(root).as_posix(),
        'payloadSha256':state['payloadSha256'],'applyId':state['applyId']}]}
    colors = report['aliasValueMappings'][0]
    report['checks'] = [{'field':'saleValueOrder.1.51','valueMapping':colors['values']}]
    save(root/'raw/802.json', {**old, 'applyInfo':{'applyId':state['applyId'],'draftComputeStatus':2,'dataVersion':4}})


def run(root,prefix=None,merchant=None):
    with tempfile.TemporaryDirectory(prefix='pop-candidate-recheck-') as tmp:
        state = Path(tmp)
        tool = state/'tools/fixture'
        tool.mkdir(parents=True)
        with patch.object(support,'__file__',str(Path(__file__).resolve())):
            cli = support.cli_double(tool)
        save(state/'tools/official.json', {'root':'tools/fixture','executable':cli.name,'executableSha256':sha256(cli.read_bytes()).hexdigest()})
        env = {**os.environ,'HEIDENG_POP_HOME':tmp,'HEIDENG_MERCHANT_HOME':tmp,'JDO_CLI_PATH':str(cli),
               'PYTHONUTF8':'1','PYTHONIOENCODING':'utf8'}
        if merchant:
            installed=state/'skills'
            subprocess.run([sys.executable,str(merchant/'install.py'),'--state',tmp,'--skills-dir',str(installed),
                            '--offline','--no-auto-update'],env=env,capture_output=True,check=True,timeout=180)
            prefix=[sys.executable,str(installed/'heideng-ops-agent-merchant/scripts/merchant.py'),'--state',tmp,'run','shop-copy','--']
        elif prefix:
            prefix=[tmp if arg=='{state}' else arg for arg in prefix]
        else:
            prefix=[sys.executable,str(root/'scripts/jd_product_pipeline.py'),'shop-copy']
        path=state/'work/shop-copy-comparisons'/('1'*32)/'comparison.json'
        original=fixture(path)

        def check(report, *, reject=False, hash_override=None, extra=()):
            save(path,report)
            previous=path.read_bytes()
            digest=sha256(previous).hexdigest()
            result=subprocess.run([*prefix,'recheck-candidates','--report',str(path),'--report-sha256',hash_override or digest,*extra],
                                  env=env,capture_output=True,encoding='utf8',errors='replace',timeout=90)
            assert path.read_bytes()==previous and not (tool/'forbidden-call').exists()
            try:
                receipt=json.loads(result.stdout.strip().splitlines()[-1])
            except (ValueError,IndexError) as error:
                raise AssertionError((result.returncode,result.stdout[-400:],result.stderr[-450:])) from error
            if reject:
                assert not receipt['ok'] and 'reportFile' not in receipt,receipt
                return
            assert receipt['inputReportSha256']==digest and receipt['platformCalls']==receipt['platformWrites']==0
            delta_file=Path(receipt['reportFile'])
            assert delta_file!=path
            delta=json.loads(delta_file.read_bytes())
            with Path(receipt['linksCsvFile']).open(encoding='utf-8-sig', newline='') as stream:
                links = list(csv.DictReader(stream))
            assert [(r['sourceSkuId'],r['targetSkuId']) for r in links] == [
                (r['sourceSkuId'],r['targetSkuId']) for r in delta['rows'] if r['targetSkuId']]
            assert all(r['targetUrl'] == 'https://item.jd.com/'+r['targetSkuId']+'.html' for r in links)
            assert len(delta['rows'])==delta['selectedCandidateCount']
            assert {r['sourceSkuId'] for r in delta['rows']}=={r['sourceSkuId'] for r in report['rows'] if r['pairAssessment']=='candidate-only'}
            return delta

        delta=check(original)
        assert (delta['newlyConfirmedSkuCount'],delta['priorMatchedSkuCount'],delta['combinedConfirmedSkuCount'])==(115,184,299),delta['rows'][:1]
        assert all(r['basis']=='current-named-measurements' and r['targetUrl'] for r in delta['rows'])
        historical = deepcopy(original)
        archive = state/'original-run'
        history_fixture(archive, historical)
        with_history = check(historical, extra=['--history-dir',str(archive)])
        assert with_history['newlyConfirmedSkuCount'] == 115 and with_history['historicalBasisCounts'] == {
            'stable-target-id':105,'rebuilt-target-value-axes':10}, with_history['historicalEvidence']
        for source,target in [('3*4m','3 4m'),('3/4m','3 4m'),('型号宽1.5*高2m','型号宽1.5 高2m'),
                              ('宽1.5*高2m','宽1.5 高3m'),('宽1.5*高2cm','宽1.5 高2m'),
                              ('宽1.5*高2个','宽1.5 高2个'),('宽1.5*高2m，2件','宽1.5 高2m，1件')]:
            bad=deepcopy(original)
            row=next(r for r in bad['rows'] if r['pairAssessment']=='candidate-only')
            dest=row['candidateTargetSkuIds'][0]
            old_source=row['specifications'][1]['value']
            old_target=bad['targetSkuSpecifications'][dest][1]['attrValueAlias']
            for member in bad['rows']:
                if member['specifications'][1]['value']==old_source:
                    member['specifications'][1]['value']=source
            for attrs in bad['targetSkuSpecifications'].values():
                if attrs[1]['attrValueAlias']==old_target:
                    attrs[1]['attrValueAlias']=target
            assert not next(r for r in check(bad)['rows'] if r['sourceSkuId']==row['sourceSkuId'])['targetUrl']
        bad=deepcopy(original)
        bad['aliasValueMappings']=[]
        assert check(bad)['newlyConfirmedSkuCount']==0
        bad=deepcopy(original)
        first, second=[r for r in bad['rows'] if r['pairAssessment']=='candidate-only'][:2]
        first_label=first['specifications'][1]['value']
        second_label=second['specifications'][1]['value']
        for r in bad['rows']:
            if r['specifications'][1]['value']==second_label:
                r['specifications'][1]['value']=first_label.replace('*','×')
        collision=check(bad)
        assert not next(r for r in collision['rows'] if r['sourceSkuId']==first['sourceSkuId'])['targetUrl']
        bad=deepcopy(original)
        first, second=[r for r in bad['rows'] if r['pairAssessment']=='candidate-only'][:2]
        second['candidateTargetSkuIds']=list(first['candidateTargetSkuIds'])
        ambiguous=check(bad)
        assert all(not r['targetUrl'] for r in ambiguous['rows'] if r['sourceSkuId'] in (first['sourceSkuId'],second['sourceSkuId']))
        bad=deepcopy(original)
        row=next(r for r in bad['rows'] if r['pairAssessment']=='candidate-only')
        row['candidateTargetSkuIds']=[next(r['targetSkuId'] for r in bad['rows'] if r['targetSkuId'])]
        assert not next(r for r in check(bad)['rows'] if r['sourceSkuId']==row['sourceSkuId'])['targetUrl']
        check(original,reject=True,hash_override='0'*64)
        bad=deepcopy(original)
        bad['targetProductId']='999'
        check(bad,reject=True)
        print(json.dumps({'priorConfirmedUnchanged':184,'candidatesRechecked':115,'currentSpecsConfirmed':115,
                          'combinedConfirmed':299,'platformCalls':0,'platformWrites':0}))


if __name__=='__main__':
    if sys.argv[1:2]==['invoke']:
        Path(sys.argv[0]).resolve().with_name('forbidden-call').touch()
        raise AssertionError('The offline recheck must not invoke the official CLI')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--entry-json',type=json.loads)
    parser.add_argument('--merchant-root',type=Path)
    opts=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    merchant=opts.merchant_root or (root if not opts.entry_json and (root/'scripts/merchant.py').exists() else None)
    run(root,opts.entry_json,merchant)
