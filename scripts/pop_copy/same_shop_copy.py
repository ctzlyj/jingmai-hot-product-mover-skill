"""One seller, a separate new product, and a durable single-dispatch creation record."""
from pathlib import Path
import json
import re
import time
from types import SimpleNamespace
from uuid import uuid4

from jdo_listing_mvp import product_status_code

from . import pop_copy_pairing as sku
from . import same_shop_layout as layout
from .safety import atomic_json, file_sha, read_json, safe_join
from .state import FileLock, merchant_home


def register(subs):
    root = subs.add_parser('same-shop', help='同店原样新建及按原申请恢复')
    actions = root.add_subparsers(dest='same_action',required=True)
    for name in ('prepare','publish','resume','verify'):
        p = actions.add_parser(name)
        p.add_argument('--config', required=True, type=Path)
        p.add_argument('--profile', required=True)
        if name == 'prepare':
            p.add_argument('--source-product-id')
            p.add_argument('--source-sku-id')
            p.add_argument('--image-changes', type=Path)
            p.add_argument('--series-display-name', help='加入源系列时采用的目标成员展示名')
            p.add_argument('--copy-ref', default='default', help='默认复用这一次；明确另建时给另一次业务引用')
            p.add_argument('--refresh', action='store_true', help='尚未派发创建时刷新同一原任务的准备快照')
        else:
            p.add_argument('--task', required=True)
            p.add_argument('--endpoint', help='当前已核店的本机京麦工作台窗口')
        if name in ('publish','resume'):
            p.add_argument('--approval')
            p.add_argument('--confirm', choices=['PUBLISH_SAME_SHOP_COPY'])


def _number(value):
    if not re.fullmatch('[1-9][0-9]*',str(value)):
        raise ValueError('需要明确的数字商品或 SKU 编号')
    return str(value)


def _folder(task):
    if not re.fullmatch('[0-9a-f]{64}',str(task)):
        raise ValueError('请使用原准备回执的 taskId')
    return safe_join(merchant_home(),'work/same-shop-copies/'+task)


def _source_id(args, entry):
    if args.source_product_id is not None:
        return _number(args.source_product_id)
    sid = _number(args.source_sku_id)
    # The seller's SKU catalogue provides the product owner; a buyer SKU is never used as a product ID.
    page = 1
    seen = set()
    total = None
    while True:
        answer=entry.api.get('jdo-product-status','/rest/sp-product/v0/skus',
                             {'scopeSet':'skuId,productId','page':page,'pageSize':100,'sortBy':'created','sortType':'asc'})
        rows,meta=answer.get('data'),answer.get('paginationData') or {}
        current=meta.get('totalItems')
        if (not isinstance(rows,list) or not str(current).isdigit() or (total is not None and int(current)!=total)
                or int(meta.get('pageNum',meta.get('currentPage',page)))!=page):
            raise ValueError('本店 SKU 目录分页证据不足，请从原链接或原任务核实 SPU')
        total=int(current)
        found=[]
        for row in rows:
            row_id=_number(row['skuId'])
            if row_id in seen:
                raise ValueError('本店 SKU 目录出现重复编号')
            seen.add(row_id)
            if row_id==sid:
                found.append(_number(row['productId']))
        if len(found)==1:
            return found[0]
        if not rows or len(seen)>=total:
            raise ValueError('本店 SKU 目录未定位该源 SKU')
        page+=1


def _body_file(path, plan):
    return safe_join(path,plan['bodyFile'])


def _context(path, task, shop):
    plan=read_json(safe_join(path,'plan.json'))
    if not isinstance(plan,dict):
        raise ValueError('未找到原同店复刻计划')
    fingerprint=sku._digest({k:v for k,v in plan.items() if k!='approvalFingerprint'})
    if (fingerprint!=plan.get('approvalFingerprint') or plan.get('taskId')!=task or plan.get('shop')!=shop
            or sku._digest(['same-shop-policed-copy',shop,plan['sourceProductId'],plan['copyRef']])!=task
            or file_sha(_body_file(path,plan))!=plan['bodySha256']):
        raise ValueError('原计划、店铺或创建正文字节不符，保留原件待核')
    return plan


def _summary(plan, path):
    from .series_membership import source_series_id
    return {'ok':True,'status':'same-shop-prepared','taskId':plan['taskId'],'taskDirectory':str(path),
            'approvalFingerprint':plan['approvalFingerprint'],'bodySha256':plan['bodySha256'],'bodyFile':str(_body_file(path,plan)),
            'sourceProductId':plan['sourceProductId'],'sourceSkuOrder':plan['sourceSkuOrder'],
            'authorizedImageChanges':plan['imageChanges'],'followUp':plan['followUp'],
            'sourceAssetStatus':plan['assets'].get('status'),'sourceSeriesId':source_series_id(plan['sourceDetail']),
            'deliverySections':['productFields','skuOrder','gallery','materials','video','series','buyerLink'],'platformWrites':0}


def _prepare(args, entry, shop):
    from .same_shop_assets import capture
    pid=_source_id(args,entry)
    if not args.copy_ref.strip() or len(args.copy_ref)>200:
        raise ValueError('缺少有效的本次复刻业务引用')
    selected=_number(args.source_sku_id) if args.source_sku_id is not None else None
    task=sku._digest(['same-shop-policed-copy',shop,pid,args.copy_ref])
    path=_folder(task)
    changes=read_json(args.image_changes) if args.image_changes else None
    if args.image_changes and changes is None:
        raise ValueError('图位差异文件无法读取')
    with FileLock(safe_join(path,'copy.lock')):
        if (path/'plan.json').is_file():
            old=_context(path,task,shop)
            if selected is not None and selected!=old['selectedSourceSkuId']:
                raise ValueError('原任务的选定 SKU 与本次不符')
            selected=old['selectedSourceSkuId']
            if not args.refresh:
                if (args.image_changes and old['changeManifest']!=changes or
                        args.series_display_name and args.series_display_name!=old.get('seriesDisplayName')):
                    raise ValueError('原任务已冻结不同的图位或系列名；请回到原业务引用核对')
                return _summary(old,path)
            if (path/'dispatch.json').exists():
                raise ValueError('原创建请求已经派发；请按原任务恢复或核对，不替换正文')
            if not args.image_changes:
                changes=old['changeManifest']
            if not args.series_display_name:
                args.series_display_name=old.get('seriesDisplayName')
        source=entry.read_owned_detail(int(pid))
        rows=sku.sku_rows(source,pid)
        if selected and selected not in rows:
            raise ValueError('所给买家链接 SKU 不属于当前店选定的源商品')
        expected,granted=layout.authorized_projection(shop,source,changes)
        reference=entry.reference(shop,source)
        body,follow=layout.build(shop,expected,reference)
        assets=capture(entry,shop,source)
        entry.api.recheck_verified_jdo_store()
        if assets.get('status')!='captured':
            evidence=safe_join(path,'source-asset-readback.json')
            atomic_json(evidence,assets)
            return {'ok':False,'status':'source-assets-need-evidence','taskId':task,'sourceProductId':pid,
                    'receipt':str(evidence),'nextAction':'沿同一准备命令补核源素材及视频回执。','platformWrites':0}
        revision='revisions/'+uuid4().hex
        body_rel=revision+'/publish-body.json'
        body_file=safe_join(path,body_rel)
        atomic_json(body_file,body)
        if args.series_display_name and (not args.series_display_name.strip() or len(args.series_display_name)>30
                                         or any(ord(c)<32 for c in args.series_display_name)):
            raise ValueError('系列展示名称须为 1–30 字')
        plan={'format':1,'taskId':task,'copyRef':args.copy_ref,'sourceProductId':pid,'shop':shop,
              'selectedSourceSkuId':selected,'sourceSkuOrder':layout._ordered(rows),'sourceDetail':source,
              'declaredScalarFields':layout.scalar_fields(reference),'seriesDisplayName':args.series_display_name,
              'changeManifest':changes,'imageChanges':granted,'assets':assets,'followUp':follow,
              'bodyFile':body_rel,'bodySha256':file_sha(body_file),'preparedAt':int(time.time())}
        plan['approvalFingerprint']=sku._digest(plan)
        atomic_json(safe_join(path,revision+'/plan.json'),plan)
        atomic_json(safe_join(path,'plan.json'),plan)
        return _summary(plan,path)


def _post(entry,url,body):
    return entry.api.run_jdo(['invoke','--skill-id','jdo-product-publish','--url',url,'--method','POST',
                              '--body-file',str(body.resolve()),'--request-identity','vender','--yes'])


def _publication(path,plan):
    marker=read_json(safe_join(path,'dispatch.json'))
    if not marker:
        return None
    if any(marker.get(k)!=plan[k] for k in ('taskId','bodySha256','approvalFingerprint','shop')):
        raise ValueError('发布意图与原计划不符')
    receipt=read_json(safe_join(path,'accepted.json'))
    if receipt:
        if (receipt.get('taskId')!=plan['taskId'] or receipt.get('bodySha256')!=plan['bodySha256']
                or not isinstance(receipt.get('response'),dict) or receipt.get('responseSha256')!=sku._digest(receipt['response'])
                or (marker.get('receiptSha256') and file_sha(path/'accepted.json')!=marker['receiptSha256'])):
            raise ValueError('发布回执未关联到原请求正文')
        response=receipt['response']
        data=response.get('data') or {}
        if (response.get('success') is True and isinstance(data,dict) and data.get('success') is not False
                and all(not level.get('errorList') and str(level.get('code','0')) in ('0','200','SUCCESS') for level in (response,data))):
            return {'stage':'accepted','productId':str(data.get('productId') or ''),
                    'applyId':str(data.get('applyId') or ''),'receipt':str(path/'accepted.json')}
    return {'stage':'unknown','receipt':str(path/'dispatch.json')}


def _base(plan,path):
    return {'taskId':plan['taskId'],'taskDirectory':str(path),'shop':plan['shop'],'sourceProductId':plan['sourceProductId'],
            'bodySha256':plan['bodySha256'],'consumerPageStatus':'unchecked'}


def _authorized(args, plan):
    if args.confirm!='PUBLISH_SAME_SHOP_COPY' or args.approval!=plan['approvalFingerprint']:
        raise ValueError('发布或继续写入需要原准备回执的 approvalFingerprint 和本次同店复刻授权')


def _is_same(report):
    return all(report[k]['status']=='verified' for k in ('gallery','productFields','skuOrder'))


def _dispatch(entry,path,plan,expected):
    current=entry.read_owned_detail(int(plan['sourceProductId']))
    changed=layout.compare(plan['sourceDetail'],current,plan['declaredScalarFields'])
    if not _is_same(changed):
        raise ValueError('源商品或规格事实在准备后已变更；沿原 prepare --refresh 重新核对后再提交')
    fresh, _=layout.build(plan['shop'],expected,entry.reference(plan['shop'],current))
    if fresh!=read_json(_body_file(path,plan)):
        raise ValueError('当前类目模板生成的正文和原授权不一致')
    components=json.loads(fresh['schema'])
    brand=next(n['value'] for n in components if n['componentCode']=='WareBrand')
    validation={**fresh,'productApplyDTO':{**fresh['productApplyDTO'],'brandId':brand}}
    atomic_json(safe_join(path,'validation-body.json'),validation)
    verdict=_post(entry,'/rest/sp-product/v0/product-schemas/validations',path/'validation-body.json')
    atomic_json(safe_join(path,'validation-result.json'),verdict)
    if not entry.validation_passed(verdict):
        return {'stage':'validation-needs-review','receipt':str(path/'validation-result.json')}
    intent={k:plan[k] for k in ('taskId','bodySha256','approvalFingerprint','shop')}
    atomic_json(safe_join(path,'dispatch.json'),{**intent,'stage':'dispatching','startedAt':int(time.time())})
    try:
        response=_post(entry,'/rest/sp-product/v0/product-applies',_body_file(path,plan))
    except (entry.api.JdoError,OSError,RuntimeError):
        return _publication(path,plan)
    saved=safe_join(path,'accepted.json')
    atomic_json(saved,{**intent,'response':response,'responseSha256':sku._digest(response)})
    atomic_json(safe_join(path,'dispatch.json'),{**intent,'stage':'response-received','receiptSha256':file_sha(saved)})
    return _publication(path,plan)


def _finish(entry,path,plan,expected,receipt,args,*,write=False,creation=0,validation=0):
    from .same_shop_assets import reconcile
    from .series_membership import series_status
    from . import series_membership
    base=_base(plan,path)
    base.update(creationDispatchesThisCall=creation,validationCallsThisCall=validation)
    if receipt is None:
        return {**base,'status':'not-submitted','ok':False,'platformWrites':0}
    if receipt['stage']!='accepted':
        return {**base,'ok':False,'status':receipt['stage'],'receipt':receipt['receipt'],'platformWrites':creation,
                'nextAction':'核对原验证结果或平台原创建回执，不重发创建请求。'}
    pid=receipt.get('productId')
    if not pid and receipt['applyId']:
        try:
            application=entry.matrix.read_apply(_number(receipt['applyId']))
            info=application.get('applyInfo') or {}
            if str(info.get('applyId'))==receipt['applyId']:
                pid=sku._product_id(plan['shop'],application)
        except (entry.api.JdoError,ValueError,KeyError,TypeError):
            pid=None
    if not pid:
        return {**base,'ok':False,'status':'awaiting-application-product','platformWrites':creation,'publication':receipt}
    _number(pid)
    if pid==plan['sourceProductId']:
        raise ValueError('发布回执指向原商品，拒绝后续动作')
    try:
        target=entry.read_owned_detail(int(pid))
    except entry.api.JdoError:
        return {**base,'ok':False,'status':'awaiting-target-detail','targetProductId':pid,'publication':receipt,'platformWrites':creation}
    except (ValueError,KeyError,TypeError) as error:
        return {**base,'ok':False,'status':'target-identity-unverified','reason':str(error)[:200],
                'targetProductId':pid,'publication':receipt,'platformWrites':creation}
    src=plan['sourceDetail']
    if set(sku.sku_rows(src,plan['sourceProductId'])) & set(sku.sku_rows(target,pid)):
        raise ValueError('目标商品回读仍包含源 SKU 编号，拒绝后续关联')
    report=layout.compare(expected,target,plan['declaredScalarFields'])
    listing={k:target['productInfo'][k] for k in ('productStatus','productStatusNew','wareStatus') if k in target['productInfo']}
    on_sale=product_status_code(listing) in (1, 103)
    pairs=report['skuPairs']
    source_id=plan['selectedSourceSkuId'] or next((s for s in report['sourceSkuOrder'] if s in pairs),None)
    tid=pairs.get(source_id)
    source_ok=False
    try:
        current=entry.read_owned_detail(int(plan['sourceProductId']))
        source_ok=_is_same(layout.compare(src,current,plan['declaredScalarFields']))
        if not source_ok:
            raise ValueError('源商品已与原快照不同')
        assets=reconcile(entry,plan['shop'],current,target,plan['assets'],path,write=write and on_sale and _is_same(report))
    except (entry.api.JdoError,ValueError,TypeError,KeyError,OSError) as error:
        evidence={'status':'needs-evidence','reason':str(error)[:240]}
        assets={'materials':evidence,'video':evidence,'platformWrites':None if write else 0}
    series=series_status(path,plan['shop'],src,target)
    series_writes=0
    if series.get('seriesId') and source_ok:
        name=plan.get('seriesDisplayName')
        spec=SimpleNamespace(config=args.config,profile=args.profile,target_product_id=pid,source_product_id=plan['sourceProductId'],
                             series_id=series['seriesId'],display_name=name,task_dir=path,buyer_sku_id=tid,endpoint=args.endpoint,
                             confirm='ADD_SERIES_MEMBER' if write and on_sale and name and _is_same(report) else None)
        try:
            series=series_membership.run(spec,entry)
            series_writes=series.get('platformWrites')
            if name is None and series.get('status')=='absent':
                series['nextAction']='沿本任务的 series-membership 命令选定展示名，加入后核对成员与买家页。'
        except (ValueError,KeyError,TypeError,OSError,entry.api.JdoError) as error:
            series={**series,'status':'needs-evidence','reason':str(error)[:240]}
    entry.api.recheck_verified_jdo_store()
    links=[{'sourceSkuId':s,'targetSkuId':pairs[s],'targetUrl':f'https://item.jd.com/{pairs[s]}.html'}
           for s in report['sourceSkuOrder'] if s in pairs]
    series_done=series['status']=='not-applicable' or (series['status']=='verified' and series.get('buyerStatus')=='visible')
    done=(source_ok and _is_same(report) and all(assets[k]['status'] in ('verified','not-applicable') for k in ('materials','video'))
          and series_done and on_sale)
    writes = None if series_writes is None or assets.get('platformWrites') is None else creation+series_writes+assets['platformWrites']
    if series.get('status') not in ('verified','not-applicable') and not series.get('nextArguments'):
        series['nextArguments']=['series-membership','--config',str(args.config),'--profile',args.profile,
                                 '--source-product-id',plan['sourceProductId'],'--target-product-id',pid,'--task-dir',str(path)]
    result={**base,**report,'ok':done,'status':'same-shop-complete' if done else 'same-shop-partial',
            'consumerPageStatus':'series-option-visible-for-target-sku' if series.get('buyerStatus')=='visible' else 'unchecked',
            'publication':receipt,'targetProductId':pid,'listingStatus':listing,'sourceSelectedSkuId':source_id,
            'targetSelectedSkuId':tid,'buyerLink':f'https://item.jd.com/{tid}.html' if tid else None,'skuLinks':links,
            'buyerLinkSelection':'source-link-sku' if plan['selectedSourceSkuId'] else 'first-proven-source-row',
            'warehouseStockStatus':'unchecked',
            'materials':assets['materials'],'video':assets['video'],'series':series,'authorizedImageChanges':plan['imageChanges'],
            'sourceReadback':'verified' if source_ok else 'needs-evidence', 'assetsReportFile':assets.get('reportFile'),
            'followUp':plan['followUp'],'platformWrites':writes,'readbackAt':int(time.time())}
    atomic_json(safe_join(path,'delivery.json'),result)
    return {**result,'reportFile':str(path/'delivery.json')}


def run(args,entry):
    shop=sku._shop(entry.verify(args.config,args.profile))
    if args.same_action=='prepare':
        return _prepare(args,entry,shop)
    path=_folder(args.task)
    with FileLock(safe_join(path,'copy.lock')):
        plan=_context(path,args.task,shop)
        expected,_=layout.authorized_projection(shop,plan['sourceDetail'],plan['changeManifest'])
        receipt=_publication(path,plan)
        write=args.same_action=='publish' or (args.same_action=='resume' and (args.confirm or args.approval))
        if write:
            _authorized(args,plan)
        created=False
        validation=0
        if not receipt and args.same_action=='publish':
            receipt=_dispatch(entry,path,plan,expected)
            validation=1
            created=receipt['stage'] in ('accepted','unknown')
        return _finish(entry,path,plan,expected,receipt,args,write=bool(write),creation=int(created),validation=validation)
