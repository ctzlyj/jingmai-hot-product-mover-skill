"""Run the ordinary same-shop command against an isolated synthetic seller and publication service."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4
from unittest.mock import patch


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')


def fake_cli():
    args = sys.argv[1:]
    def flag(name):
        return args[args.index(name) + 1]
    root = Path(sys.argv[0]).resolve().parent
    fixture = json.loads((root / 'fixtures.json').read_bytes())
    route, method = flag('--url').split('/')[-1], flag('--method')
    params = json.loads(flag('--params')) if '--params' in args else {}
    body = json.loads(Path(flag('--body-file')).read_bytes()) if '--body-file' in args else json.loads(flag('--body')) if '--body' in args else {}
    save(root/'events'/(uuid4().hex+'.json'),[method,flag('--url'),params])
    assert flag('--profile')=='fixture-source'
    result = {'success':True}
    if method == 'GET':
        if route == 'venderinfo':
            data={'venderId':111,'shopBaseInfo':{'shopId':11,'shopName':'fixture-source','type':0,'status':1}}
        elif route == '{productId}':
            data=fixture['source'] if str(params['productId'])=='701' else fixture['target']
        elif route == 'skus':
            data=[{'skuId':r['skuId'],'productId':701} for r in fixture['source']['skuList']]
            result['paginationData']={'pageNum':1,'totalItems':len(data)}
        elif route == 'sku-stocks':
            req=set(map(int,params['skuIdList']))
            data=[{'productId':r['productId'],'skuId':r['skuId'],'warehouseId':0,'stockNum':r['stockNum']} for d in ('source','target') for r in fixture[d]['skuList'] if r['skuId'] in req]
        elif route == 'sku-materials':
            data=[{'skuId':int(s),'materials':[]} for s in params['skuIds']]
        elif route == 'product-schemas':
            data=[{'componentList':[{'componentCode':code} for code in fixture['codes']]}]
        elif route == 'vender-categories':
            data=[{'categoryId':i,'parentCategoryId':p,'categoryLevel':n,'leafFlag':n==3,'selectableFlag':n==3,
                   'categoryName':str(i)} for i,p,n in ((11,0,1),(21,11,2),(31,21,3))]
        elif route == 'vender-brands':
            data=[{'brandId':75,'brandName':'Fixture brand'}]
            result['paginationData']={'currentPage':1,'pageSize':20,'totalItems':1}
        else:
            raise AssertionError(route)
    elif route=='validations' and method=='POST':
        data={'wareKeeperDetectResultList':[]}
    elif route=='product-applies' and method=='POST':
        if fixture.get('lost'):
            print(json.dumps({'success':False,'errorList':[{'code':'502','message':'fixture ambiguous dispatch'}]}))
            return
        save(root/'sent-body.json',body)
        data={'productId':802,'applyId':99402}
    else:
        raise AssertionError((method,route))
    print(json.dumps({**result,'data':data}))


def exercise(root, prefix=None, merchant_root=None):
    import pop_copy_contract as support
    from pop_copy_sku_order_contract import product, CODES, ITEMS
    with tempfile.TemporaryDirectory(prefix='pop-same-shop-') as temp:
        home=Path(temp)
        tool=home/'tools/fixture'
        tool.mkdir(parents=True)
        (tool/'events').mkdir()
        with patch.object(support,'__file__',__file__):
            cli=support.cli_double(tool)
        save(home/'tools/official.json',{'root':'tools/fixture','executable':cli.name,'executableSha256':sha256(cli.read_bytes()).hexdigest()})
        env={**os.environ,'HEIDENG_POP_HOME':temp,'HEIDENG_MERCHANT_HOME':temp,'JDO_CLI_PATH':str(cli),
             'PYTHONUTF8':'1','PYTHONIOENCODING':'utf8'}
        if merchant_root:
            skills=home/'skills'
            subprocess.run([sys.executable,str(merchant_root/'install.py'),'--state',temp,'--skills-dir',str(skills),
                            '--offline','--no-auto-update'],env=env,capture_output=True,check=True,timeout=180)
            cmd=[sys.executable,str(skills/'heideng-ops-agent-merchant/scripts/merchant.py'),'--state',temp,'run','shop-copy','--']
        else:
            cmd=[v.replace('{state}',temp) for v in prefix] if prefix else [sys.executable,str(root/'scripts/jd_product_pipeline.py'),'shop-copy']
        config=home/'shop.json'
        save(config,{'store':{'profile':'fixture-source','shopName':'fixture-source','shopId':'11','venderId':'111'}})
        src,tgt=product(True,'match'),product(False,'match')
        tgt['productInfo'].update(shopId=11,venderId=111)
        for detail in (src,tgt):
            detail['material']['mainImages'][1]['imageInfoList'].append({'orderSort':3,'imgUrl':detail['material']['mainImages'][0]['imageInfoList'][1]['imgUrl']})
            detail['material']['mainImages'].append({'uuid':'0000000000','imageInfoList':[{'orderSort':1,'imgUrl':'jfs/fixture/public.jpg'}]})
            detail['productInfo']['features'].append({'key':'seriesId','value':'0'})
        fixture={'source':src,'target':tgt,'codes':CODES.split()}
        file=tool/'fixtures.json'
        save(file,fixture)
        def run(action,*args):
            p=subprocess.run([*cmd,'same-shop', action,'--config',str(config),'--profile','fixture-source',*args],
                             env=env,capture_output=True,encoding='utf8',errors='replace',timeout=120)
            try:
                return json.loads(p.stdout.strip().splitlines()[-1])
            except (IndexError,ValueError) as error:
                raise AssertionError((action,p.returncode,p.stdout[-450:],p.stderr[-600:])) from error
        prepared=run('prepare','--source-product-id','701','--source-sku-id','907')
        assert prepared['status']=='same-shop-prepared',prepared
        task=prepared['taskId']
        common=['--task',task]
        grant=['--approval',prepared['approvalFingerprint'],'--confirm','PUBLISH_SAME_SHOP_COPY']
        assert run('prepare','--source-sku-id','907')['taskId']==task
        assert run('verify',*common)['status']=='not-submitted'
        assert not run('publish',*common,'--approval','incorrect','--confirm','PUBLISH_SAME_SHOP_COPY')['ok']
        result=run('publish',*common,*grant)
        assert result.get('targetProductId')=='802' and result['creationDispatchesThisCall']==result['platformWrites']==1,result
        body=json.loads((tool/'sent-body.json').read_bytes())
        nodes={c['componentCode']:c for c in json.loads(body['schema'])}
        expected={str(r['skuId']):r for r in src['skuList']}
        mapped=set()
        for sku, (sid,*_) in zip(nodes['SKUS']['value'],ITEMS,strict=True):
            row={c['componentCode']:c for c in sku['value']}
            props=[{p['key']:p['value'] for p in a['properties']} for a in row['VenderCategoryValue']['value']]
            assert [p['attrValueAlias'] for p in props]==['['+a['attrValueAlias']+']' for a in expected[str(sid)]['saleAttrs']]
            group=props[0]['mappingId']
            assert group
            mapped.add(group)
            images=[{p['key']:p['value'] for p in img['properties']} for img in row['SkuMainImage']['value']]
            assert all(v['colorId']==v['imgRefId']==group for v in images)
            assert len(images)==(3 if expected[str(sid)]['saleAttrs'][0]['attrValueAlias']=='Ash' else 2)
        assert len(mapped)==2
        verified=run('verify',*common)
        assert verified['gallery']['status']=='verified' and verified['skuCount']==4,verified
        assert verified['buyerLink'].endswith('/808.html') and verified['consumerPageStatus']=='unchecked',verified
        run('resume',*common)
        run('publish',*common,*grant)
        events=[json.loads(f.read_bytes()) for f in (tool/'events').glob('*.json')]
        assert sum(m=='POST' and p.endswith('/product-applies') for m,p,_ in events)==1
        tgt['material']['mainImages'][0]['imageInfoList'].append({'orderSort':3,'imgUrl':'jfs/fixture/unapproved.jpg'})
        save(file,fixture)
        changed=run('verify',*common)
        assert changed['gallery']['status']=='different' and not changed['ok']
        tgt['material']['mainImages'][0]['imageInfoList'].pop()
        # A scoped change affects just one source group/position, even when another slot has the same URL.
        group=src['material']['mainImages'][0]
        old=group['imageInfoList'][1]['imgUrl']
        change={'shopId':'11','venderId':'111','sourceProductId':'701','changes':[
            {'field':'mainImages','groupId':group['uuid'],'position':2,'sourceUrl':old,'targetUrl':'jfs/fixture/authorized.jpg'}]}
        changefile=home/'changes.json'; save(changefile,change)
        save(file,fixture)
        variant=run('prepare','--source-product-id','701','--copy-ref','authorized-variant','--image-changes',str(changefile))
        assert variant['authorizedImageChanges'][0]['position']==2,variant
        tgt['material']['mainImages'][0]['imageInfoList'][1]['imgUrl']='jfs/fixture/authorized.jpg'
        save(file,fixture)
        outcome=run('publish','--task',variant['taskId'],'--approval',variant['approvalFingerprint'],'--confirm','PUBLISH_SAME_SHOP_COPY')
        assert outcome['gallery']['status']=='verified',outcome
        assert not run('prepare','--source-product-id','701','--source-sku-id','99999','--copy-ref','wrong-sku')['ok']
        save(changefile,{**change,'sourceProductId':'999'})
        assert not run('prepare','--source-product-id','701','--image-changes',str(changefile),'--copy-ref','wrong-change')['ok']
        fixture['lost']=True
        save(file,fixture)
        lost=run('prepare','--source-product-id','701','--copy-ref','lost')
        lost_grant=['--task',lost['taskId'],'--approval',lost['approvalFingerprint'],'--confirm','PUBLISH_SAME_SHOP_COPY']
        assert run('publish',*lost_grant)['status']=='unknown'
        assert run('resume',*lost_grant)['status']=='unknown'
        assert run('publish',*lost_grant)['creationDispatchesThisCall']==0
        assert not run('prepare','--source-product-id','701','--copy-ref','lost','--refresh')['ok']
        logged=[json.loads(f.read_bytes()) for f in (tool/'events').glob('*.json')]
        assert sum(m=='POST' and p.endswith('/product-applies') for m,p,_ in logged)==3
        # Change source facts after preparing a separate intent: no creation reaches the fixture.
        fixture['lost']=False
        save(file,fixture)
        drift=run('prepare','--source-product-id','701','--copy-ref','source-drift')
        src['skuList'][0]['priceInfo']['jdPrice']='999.99'
        save(file,fixture)
        assert not run('publish','--task',drift['taskId'],'--approval',drift['approvalFingerprint'],'--confirm','PUBLISH_SAME_SHOP_COPY')['ok']
        refreshed=run('prepare','--source-product-id','701','--copy-ref','source-drift','--refresh')
        assert refreshed['taskId']==drift['taskId'] and refreshed['approvalFingerprint']!=drift['approvalFingerprint']
        assert Path(drift['bodyFile']).is_file() and Path(refreshed['bodyFile']).is_file()
        assert not run('publish','--task',drift['taskId'],'--approval',drift['approvalFingerprint'],'--confirm','PUBLISH_SAME_SHOP_COPY')['ok']
        log=[json.loads(f.read_bytes()) for f in (tool/'events').glob('*.json')]
        assert sum(m=='POST' and p.endswith('/product-applies') for m,p,_ in log)==3
        print(json.dumps({'sourceSkus':4,'galleryLengths':[1,2,3],'exactCopyCreateCalls':1,'authorizedImageSlots':1,
                          'unknownCreateReplayed':False,'extraTargetSlotDetected':True}))


if __name__=='__main__':
    if sys.argv[1:2]==['invoke']:
        fake_cli()
    else:
        parser=argparse.ArgumentParser()
        parser.add_argument('--entry-json',type=json.loads)
        parser.add_argument('--merchant-root',type=Path)
        opts=parser.parse_args()
        root=Path(__file__).resolve().parents[1]
        exercise(root,opts.entry_json,opts.merchant_root or (root if not opts.entry_json and (root/'scripts/merchant.py').is_file() else None))
