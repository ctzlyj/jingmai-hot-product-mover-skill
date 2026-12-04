"""Prepare and verify the exact sales coordinates and image ownership of a single same-shop copy."""
from copy import deepcopy
import json
import re
from uuid import NAMESPACE_URL, uuid5

from . import owned_product_copy as owned
from . import pop_copy_pairing as sku
from .sale_value_order import compare_orders, publication_rows
from .shop_copy_delivery import MISSING, _selection


def _require(value, message):
    if not value:
        raise ValueError(message)


def _rows(detail):
    rows=sku.sku_rows(detail, detail['productInfo']['productId'])
    _require(all(re.fullmatch('[1-9][0-9]*',s) for s in rows),'商品回读未给出真实 SKU 编号')
    return rows


def _spec_rows(rows):
    return {sid:{'specifications':sku._specs(row)} for sid,row in rows.items()}


def _ordered(rows):
    order = publication_rows(rows)
    specs = _spec_rows(rows)
    _require(len(sku.pair_copy_skus(specs,specs)['pairs']) == len(rows), '源商品完整销售规格不唯一或不完整')
    return order


def _group_view(detail, field, translate=None):
    rows = _rows(detail)
    raw = (detail.get('material') or {}).get(field)
    if raw is None:
        return None
    groups = sku._groups(detail['material'],field)
    _require(groups is not None, f'{field} 图组编号、URL或位置重复、不连续')
    result = {}
    owners = {key:[] for key in groups}
    for sid,row in rows.items():
        group = sku._gallery_key(row,sid,groups)
        if groups:
            _require(group is not None, f'{field} 无法唯一确定 SKU {sid} 的图组')
            owners[group].append(translate.get(sid,sid) if translate else sid)
    for gid, urls in groups.items():
        members = sorted(owners[gid])
        _require(gid == sku.PUBLIC_GROUP or members, f'{field} 有未归属的商品图组')
        key = ('public',) if gid == sku.PUBLIC_GROUP else tuple(members)
        _require(key not in result, f'{field} 同一规格集合有两个图组')
        result[key] = {'groupId':gid,'sourceSkuIds':members,'urls':urls}
    return result


def _sku_images(detail, field, *, preparing=False):
    items = (detail.get('material') or {}).get(field)
    if items is None:
        return None
    _require(isinstance(items,list), f'{field} 必须是逐规格图像记录')
    rows = _rows(detail)
    ids = {}
    for sid,row in rows.items():
        for key in {sid,str(row.get('uuid') or sid)}:
            _require(ids.setdefault(key,sid) == sid, f'{field} SKU 的图像键不唯一')
    found = {}
    for item in items:
        sid = ids.get(str(item.get('uuid') or ''))
        image = item.get('whiteBackGroundImage') if field=='whiteBackGroundImages' else item
        _require(sid and sid not in found and isinstance(image,dict) and isinstance(image.get('imageUrl'),str)
                 and image['imageUrl'], f'{field} 单图归属或图位不唯一')
        if preparing and field=='whiteBackGroundImages':
            _require(str(image.get('status'))=='4','源白底图尚未证明审核通过，请核对原素材回执')
        found[sid] = image['imageUrl']
    return found


def authorized_projection(shop, source, manifest):
    projected = deepcopy(source)
    _ordered(_rows(source))
    for field in ('mainImages','rectangleImages'):
        view = _group_view(source,field)
        if field=='mainImages':
            _require(view, '源商品缺可核的完整主图组')
    if manifest is None:
        return projected,[]
    _require(isinstance(manifest,dict) and str(manifest.get('shopId'))==shop['shopId']
             and str(manifest.get('venderId'))==shop['venderId'] and str(manifest.get('sourceProductId'))==str(source['productInfo']['productId'])
             and isinstance(manifest.get('changes'),list), '图位授权缺少相符的店铺与源商品范围')
    seen, granted = set(), []
    for change in manifest['changes']:
        field, gid, position = change.get('field'),str(change.get('groupId','')),change.get('position')
        _require(field in ('mainImages','rectangleImages') and type(position) is int and position>0, '图位授权必须给出图组类型和正整数位次')
        key = field,gid,position
        _require(key not in seen, '同一图位重复授权')
        seen.add(key)
        groups = _group_view(source, field) or {}
        group = next((v for v in groups.values() if v['groupId']==gid),None)
        _require(group and position<=len(group['urls']), '授权图组或位次不属于原商品')
        old, new = change.get('sourceUrl'),change.get('targetUrl')
        _require(old==group['urls'][position-1] and isinstance(new,str) and re.fullmatch(r'jfs/[A-Za-z0-9_./%-]+',new)
                 and '..' not in new and old!=new, '先核对原位 URL 与目标店已准备的图片空间 jfs 地址')
        for g in projected['material'][field]:
            if str(g['uuid'])==gid:
                item = next(i for i in g['imageInfoList'] if int(i['orderSort'])==position)
                item['imgUrl']=new
        logos = []
        if field=='mainImages' and position==1:
            for sid, row in _rows(projected).items():
                if sid in group['sourceSkuIds'] and row.get('logo')==old:
                    _require(change.get('includeLinkedLogo') is True,'替换本组首位会联动所列 SKU 缩略图；须明确 includeLinkedLogo')
                    row['logo']=new
                    logos.append(sid)
        granted.append({'field':field,'groupId':gid,'position':position,'sourceUrl':old,'targetUrl':new,
                        'sourceSkuIds':group['sourceSkuIds'],'linkedLogoSkuIds':logos})
    return projected, granted


def _delivery(detail, catalog):
    values = {}
    for code in ('WareTransport','WarePromise','WareSevenDayReturn','PayMethodLimit'):
        selected = _selection(detail,{},code)
        if selected is not MISSING and selected not in (None,'') and code in catalog:
            values['isPayFirst' if code=='PayMethodLimit' else code] = selected
    if 'SkuPromise' in catalog:
        values['SkuPromise'] = {}
        for sid in _rows(detail):
            selected = _selection(detail,{},'SkuPromise',sid)
            if selected is not MISSING and selected not in (None,''):
                values['SkuPromise'][sid]=selected
    return {'status':'ready-to-apply','targetValues':values}


def _field_value(record, path):
    value=record
    for key in path.split('.'):
        if isinstance(value,list):
            hits=[r.get('value') for r in value if isinstance(r,dict) and r.get('key')==key]
            if len(hits)!=1:
                return None
            value=hits[0]
        elif isinstance(value,dict):
            value=value.get(key)
        else:
            return None
    return value


def _declared_scalars(nodes, target, record, prefix):
    existing={n['componentCode'] for n in target}
    for node in nodes:
        code=node.get('componentCode')
        path=node.get('productDetailField') or ''
        if (not code or code in existing or not path.startswith(prefix) or node.get('readOnly')
                or node.get('childrenComponents') or node.get('properties') or code in ('SkuId','SkuUUid','SpuId','SkuStockNum')):
            continue
        value=_field_value(record,path[len(prefix):])
        if type(value) in (str,int,float) and value!='':
            target.append({'componentCode':code,'value':value})


def scalar_fields(reference):
    fields={'productInfo':[], 'skuList':[]}
    for n in sku._template_nodes(reference['schema']['componentList']):
        path=n.get('productDetailField') or ''
        prefix, _, tail=path.partition('.')
        if (prefix in fields and tail and not n.get('readOnly') and not n.get('childrenComponents')
                and not n.get('properties') and n['componentCode'] not in ('SkuId','SkuUUid','SpuId')):
            fields[prefix].append(tail)
    return {k:sorted(set(v)) for k,v in fields.items()}


def build(shop, expected, ref):
    rows = _rows(expected)
    order = _ordered(rows)
    source = expected['productInfo']
    nodes = list(sku._template_nodes(ref['schema']['componentList']))
    catalog = {n['componentCode']:n for n in nodes}
    context = {'sourceShop':shop,'targetShop':shop,'sourceProductId':str(source['productId']),'sourceDetail':expected,
               'sourceComponentCodes':list(catalog),'sourceDetailFields':[n['productDetailField'] for n in nodes if n.get('productDetailField')],
               'sha256':sku._digest([shop,expected])}
    sku._validate_reference(context,ref)
    content = sku._view(expected,None,None)
    media = {}
    for group_field in ('mainGroups','rectangleGroups'):
        for urls in (content[group_field] or {}).values():
            for url in urls:
                media[url] = {url}
    # Optional image channels absent in the current source detail are not invented.
    # Materials and video have their own frozen receipts, outside the creation body.
    if 'rectangleImages' not in expected['material']:
        content['rectangleGroups']={}
    for sid,row in content['skus'].items():
        row['videoIds']=[]
        if 'ggtImages' not in expected['material']:
            row['specImages']=[]
        for url in row['specImages'] or []:
            media[url]={url}
    for html in content['details'].values():
        if isinstance(html,str):
            for url in owned._Detail(html).images:
                media[url]={url}
    schema, missing, follow = owned._prepare_schema(context,ref,media,_delivery(expected,catalog),content=content,same_store=True)
    if missing:
        raise ValueError('；'.join(missing))
    tops={n['componentCode']:n for n in schema}
    _declared_scalars(ref['schema']['componentList'],schema,source,'productInfo.')
    whites=_sku_images(expected,'whiteBackGroundImages',preparing=True) or {}
    spec_images=_sku_images(expected,'ggtImages') or {}
    for sid, comp in zip(order,tops['SKUS']['value'],strict=True):
        parts=comp['value']
        sku_template=catalog.get('SKU') or catalog['SKUS']
        _declared_scalars(sku_template.get('childrenComponents') or [],parts,rows[sid],'skuList.')
        if sid in whites:
            _require('SkuWhiteBackground' in catalog, '当前模板未提供源白底图的写入组件')
            parts.append({'componentCode':'SkuWhiteBackground','value':[{'componentCode':'img',
                          'properties':owned._properties(imgUrl=whites[sid],isPrimary='1')}]})
        fresh_uuid=str(uuid5(NAMESPACE_URL,context['sha256']+'/'+sid))
        if 'SkuUUid' in catalog:
            parts.insert(0,{'componentCode':'SkuUUid','value':fresh_uuid})
        main=next(c for c in parts if c['componentCode']=='SkuMainImage')
        positions=sum(_props(img).get('imgUrl')==spec_images.get(sid) for img in main['value'])
        for img in main['value']:
            values={p['key']:p for p in img['properties']}
            matches=positions==1 and spec_images.get(sid)==values['imgUrl']['value']
            values['isGgt']['value']=int(matches)
        if sid in spec_images:
            if 'SkuGgtImage' in catalog and 'SkuUUid' in catalog:
                parts.append({'componentCode':'SkuGgtImage','value':[{'componentCode':'img',
                              'properties':owned._properties(imgUrl=spec_images[sid],imgRefId=fresh_uuid)}]})
            else:
                _require(positions==1, '独立规格图缺少新 SKU 可用的唯一引用组件，不能保证首次发布的规格图归属')
        _require_components(sku_template.get('childrenComponents') or [],parts)
    _require_components(ref['schema']['componentList'],schema)
    follow=[f for f in follow if f['action']!='bind-spec-image-after-target-sku-id']
    body={'scene':'pop','schema':json.dumps(schema,ensure_ascii=False,separators=(',',':')),
          'productApplyDTO':{'categoryDTO':{'lastCategoryId':int(content['categoryId'])},'saveActionType':1}}
    verify_body(expected,body)
    return body, follow


def _props(node):
    props = node.get('properties') or []
    out={p['key']:p['value'] for p in props}
    _require(len(out)==len(props), '提交正文包含重复属性')
    return out


def _require_components(template, actual):
    def codes(items):
        for n in items:
            if not isinstance(n,dict):
                continue
            yield n.get('componentCode')
            if isinstance(n.get('value'),list):
                yield from codes(n['value'])
    supplied=set(codes(actual))
    missing=[n['componentCode'] for n in sku._template_nodes(template) if owned._required(n)
             and not n.get('readOnly') and n['componentCode'] not in {'img','SKU','detail','SkuId','SpuId'}|supplied]
    _require(not missing,'原商品未能填写目标模板必填项：'+', '.join(missing))


def verify_body(source, body):
    schema = json.loads(body['schema'])
    top={n['componentCode']:n for n in schema}
    dto=body['productApplyDTO']
    _require('SpuId' not in top and not dto.get('productId') and not dto.get('applyId') and dto.get('saveActionType')==1,
             '新建请求不得携带已有商品/申请身份，须使用本次上架动作')
    rows=_rows(source)
    order=_ordered(rows)
    sku_nodes=top['SKUS']['value']
    groups=_group_view(source,'mainImages')
    by_sku={sid:g for g in groups.values() for sid in g['sourceSkuIds']}
    _require(len(top)==len(schema) and len(sku_nodes)==len(order),'提交正文商品/SKU 组件不唯一或有缺失')
    group_mids, reverse, per_axis, mid_owner = {sku.PUBLIC_GROUP:sku.PUBLIC_GROUP},{}, {}, {}
    for sid,node in zip(order,sku_nodes):
        parts={c['componentCode']:c for c in node['value']}
        _require('SkuId' not in parts and len(parts)==len(node['value']), '新 SKU 含原编号或重复组件')
        specs=sku._specs(rows[sid])
        sale_nodes=(parts.get('VenderCategoryValue') or {}).get('value',[])
        attrs=[_props(a) for a in sale_nodes]
        _require(len(attrs)==len(specs),'SKU 销售维度不完整')
        main=by_sku[sid]
        for sale, a, spec in zip(sale_nodes,attrs,specs):
            key=spec['dimension'],spec['attrId'],spec['value']
            mid=a.get('mappingId')
            raw=next(r for r in rows[sid]['saleAttrs'] if str(r['attrId'])==spec['attrId'])
            _require(sale['componentCode']=='sale-prop-'+spec['attrId'] and a.get('attrName')==spec['name']
                     and sku._number(a.get('attrValuesSeqNo'),True)==sku._number(raw.get('attrValuesSeqNo'),True),
                     '提交销售属性的编号、名称或值位次不符')
            if spec.get('templateSkuProps'):
                boxes=json.loads(a['templateSkuProps']) if isinstance(a.get('templateSkuProps'),str) else a.get('templateSkuProps')
                _require(sku._spec_signature([{**spec,'templateSkuProps':boxes}])==sku._spec_signature([spec]),
                         '提交正文内的结构化规格分项与原文不符')
            _require(mid and mid!=sku.PUBLIC_GROUP and per_axis.setdefault(key,mid)==mid and mid_owner.setdefault(mid,key)==key
                     and a.get('attrValueAlias')=='['+spec['value']+']' and str(a.get('index'))==str(spec['dimension']),
                     '销售规格缺失 mappingId 或映射不唯一')
            if spec['dimension']==1 and main['groupId']!=sku.PUBLIC_GROUP:
                _require(group_mids.setdefault(main['groupId'],mid)==mid and reverse.setdefault(mid,main['groupId'])==main['groupId'],
                         '图组与销售维度未唯一关联')
        expected_mid=group_mids.get(main['groupId'])
        images=[_props(i) for i in parts['SkuMainImage']['value']]
        _require(expected_mid and len(images)==len(main['urls']) and all(p.get('imgRefId')==p.get('colorId')==expected_mid
                 and str(p.get('orderSort'))==str(n) and p.get('imgUrl')==u
                 for n,(p,u) in enumerate(zip(images,main['urls']),1)), 'SKU 图片映射/位次/URL与原组不符')
    for channel, code in (('mainImages','WareSkuImg'),('rectangleImages','LongImg')):
        actual,expected={},{}
        for image in (top.get(code) or {}).get('value',[]):
            p=_props(image)
            mid=p.get('colorId')
            _require(mid and mid==p.get('imgRefId'), code+' 缺少明确定义的图组键')
            actual.setdefault(mid,[]).append((str(p.get('orderSort')),p.get('imgUrl')))
        for g in (_group_view(source,channel) or {}).values():
            if g['groupId']==sku.PUBLIC_GROUP:
                mid=sku.PUBLIC_GROUP
            else:
                ids={per_axis[(a['dimension'],a['attrId'],a['value'])] for s in g['sourceSkuIds']
                     for a in sku._specs(rows[s]) if a['dimension']==1}
                _require(len(ids)==1,'源图组跨越多个不能共用图组键的目标规格')
                mid=ids.pop()
            _require(mid not in expected,'多个源图组被合并')
            expected[mid]=[(str(i),u) for i,u in enumerate(g['urls'],1)]
        _require(actual==expected,code+' 图组数量、归属、顺序或位置与原 SKU 不一致')


def compare(expected, target, declared=None):
    left, right = _rows(expected), _rows(target)
    order=_ordered(left)
    pairs=sku.pair_copy_skus(_spec_rows(left),_spec_rows(right))
    mapping=pairs['pairs']
    complete=len(mapping)==len(left)==len(right)
    inverse={t:s for s,t in mapping.items()}
    differences=[]
    def check(field, a, b):
        if a!=b:
            differences.append({'field':field,'expected':a,'observed':b,
                                'status':'needs-evidence' if field.endswith('.channelReported') or a is None or b is None else 'different'})
    for field in ('mainImages','rectangleImages'):
        a=_group_view(expected,field)
        try:
            b=_group_view(target,field,inverse)
        except ValueError as error:
            differences.append({'field':field,'reason':str(error)})
            continue
        if a is None or b is None:
            check(field+'.channelReported',a is not None,b is not None)
            continue
        for key in a.keys()|b.keys():
            old, new=a.get(key,{}),b.get(key,{})
            if not old or not new:
                differences.append({'field':field+'.ownership','sourceSkuIds':list(key),'expectedGroup':old.get('groupId'),
                                    'observedGroup':new.get('groupId')})
            check(field+'.count.'+','.join(key),len(old.get('urls',[])),len(new.get('urls',[])))
            old_urls,new_urls=old.get('urls',[]),new.get('urls',[])
            for pos in range(max(len(old_urls),len(new_urls))):
                if old_urls[pos:pos+1]!=new_urls[pos:pos+1]:
                    differences.append({'field':field,'sourceSkuIds':list(key),'sourceGroup':old.get('groupId'),
                                        'targetGroup':new.get('groupId'),'position':pos+1,
                                        'expected':next(iter(old_urls[pos:pos+1]),None),'observed':next(iter(new_urls[pos:pos+1]),None)})
    for field in ('whiteBackGroundImages','ggtImages'):
        a,b=_sku_images(expected,field),_sku_images(target,field)
        if a is None or b is None:
            check(field+'.channelReported',a is not None,b is not None)
            continue
        for sid in order:
            check(field+'.'+sid,a.get(sid),b.get(mapping.get(sid)))
    for sid,tid in mapping.items():
        check('logo.'+sid,left[sid].get('logo'),right[tid].get('logo'))
    gallery={'status':'needs-evidence' if not complete else 'different' if any(d.get('status','different')=='different' for d in differences)
             else 'needs-evidence' if differences else 'verified',
             'differences':differences,'scope':'seller-reported-main-rectangle-logo-spec-white',
             'sourceReportedChannels':sorted(k for k in ('mainImages','rectangleImages','whiteBackGroundImages','ggtImages')
                                             if k in (expected.get('material') or {}))}
    fields=[]
    l,r=sku._view(expected,None,None),sku._view(target,None,None)
    for key in ('title','itemNumber','brandId','categoryId','packaging','packSpecification','attributes','details'):
        if l[key]!=r[key]:
            fields.append({'field':key,'expected':l[key],'observed':r[key]})
    for sid,tid in mapping.items():
        for key in ('merchantSku','price','stock','enabled','attributes','upcCode'):
            if l['skus'][sid][key]!=r['skus'][tid][key]:
                fields.append({'field':key,'sourceSkuId':sid,'targetSkuId':tid,
                               'expected':l['skus'][sid][key],'observed':r['skus'][tid][key]})
    for code in ('WareTransport','WarePromise','WareSevenDayReturn','PayMethodLimit'):
        a,b=_selection(expected,{},code),_selection(target,{},code)
        if a!=b:
            fields.append({'field':code,'expected':None if a is MISSING else a,'observed':None if b is MISSING else b})
    def scalars(prefix, old, new, sid=None):
        for path in (declared or {}).get(prefix, ()):
            a,b=_field_value(old,path),_field_value(new,path)
            if (type(a) in (str,int,float) or type(b) in (str,int,float)) and a!=b and str(a)!=str(b):
                fields.append({'field':prefix+'.'+path,'sourceSkuId':sid,'expected':a,'observed':b})
    scalars('productInfo',expected['productInfo'],target['productInfo'])
    for sid,tid in mapping.items():
        scalars('skuList',left[sid],right[tid],sid)
        a,b=_selection(expected,{},'SkuPromise',sid),_selection(target,{},'SkuPromise',tid)
        if a!=b:
            fields.append({'field':'SkuPromise','sourceSkuId':sid,'expected':None if a is MISSING else a,
                           'observed':None if b is MISSING else b})
    ranks=compare_orders(left,right)
    rank_states={r['status'] for r in ranks}
    order_status=('needs-evidence' if not complete or 'needs-evidence' in rank_states else
                  'different' if 'different' in rank_states else 'verified')
    for fact in fields:
        fact['status']='needs-evidence' if fact.get('expected') is None or fact.get('observed') is None else 'different'
    field_status='different' if any(f['status']=='different' for f in fields) else 'needs-evidence' if fields or not complete else 'verified'
    return {'gallery':gallery,'productFields':{'status':field_status,'differences':fields},
            'skuOrder':{'status':order_status,'axes':ranks},
            'skuPairs':mapping, 'unpairedReasons':pairs['reasons'], 'sourceSkuOrder':order, 'skuCount':len(right),
            'matchedSkuCount':len(mapping), 'stockEvidence':'product-detail.stockNum'}
