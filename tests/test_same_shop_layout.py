import json
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from pop_copy import same_shop_layout as layout
from pop_copy_sku_order_contract import CODES, product


class SameShopLayoutTests(unittest.TestCase):
    def test_unreported_target_rank_is_an_evidence_gap(self):
        source, target = product(True,'match'), product(False,'missing-order')
        result=layout.compare(source,target)
        self.assertEqual(result['matchedSkuCount'],4)
        self.assertEqual(result['skuOrder']['status'],'needs-evidence')

    def test_before_dispatch_checks_both_gallery_channels_and_new_sku_identity(self):
        source=product(True,'match')
        source['material']['rectangleImages']=deepcopy(source['material']['mainImages'])
        shop={'shopId':'11','venderId':'111','profile':'fixture-source','shopName':'Source'}
        schema={'componentList':[{'componentCode':c} for c in (CODES+' LongImg SkuUUid SkuGgtImage').split()]}
        ref={'shopIdentity':shop,'category':{'id':31},'brands':[{'brandId':75}],'schema':schema}
        body,_=layout.build(shop,source,ref)
        for code in ('WareSkuImg','LongImg','SKUS'):
            nodes=json.loads(body['schema'])
            selected=next(n['value'] for n in nodes if n['componentCode']==code)
            if code=='SKUS':
                parts=selected[0]['value']
                parts.append({'componentCode':'SkuId','value':'907'})
            else:
                selected.append(deepcopy(selected[0]))
            with self.subTest(code=code), self.assertRaises(ValueError):
                layout.verify_body(source,{**body,'schema':json.dumps(nodes)})

    def test_new_uuid_binds_independent_spec_image_in_creation_body(self):
        source=product(True,'match')
        for row in source['skuList']:
            row['uuid']=str(row['skuId'])
            source['material']['ggtImages'].append({'uuid':str(row['skuId']),'imageUrl':f"jfs/independent/{row['skuId']}.jpg"})
        shop={'shopId':'11','venderId':'111','profile':'fixture-source','shopName':'Source'}
        ref={'shopIdentity':shop,'category':{'id':31},'brands':[{'brandId':75}],
             'schema':{'componentList':[{'componentCode':c} for c in (CODES+' SkuUUid SkuGgtImage').split()]}}
        body,_=layout.build(shop,source,ref)
        groups=next(n['value'] for n in json.loads(body['schema']) if n['componentCode']=='SKUS')
        ids=set()
        for row in groups:
            parts={p['componentCode']:p['value'] for p in row['value']}
            props={p['key']:p['value'] for p in parts['SkuGgtImage'][0]['properties']}
            self.assertEqual(props['imgRefId'],parts['SkuUUid'])
            ids.add(parts['SkuUUid'])
        self.assertEqual(len(ids),4)


if __name__=='__main__':
    unittest.main()
