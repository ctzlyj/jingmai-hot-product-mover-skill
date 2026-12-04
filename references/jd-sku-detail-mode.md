# SKU 维度详情

历史 REST 测试中，传 descModel=2 可收到 success，回读却只有 productInfo.productDetailDesc，skuList[].productDetailDesc.desc 仍为空。京麦网页和京麦客户端的编辑器按实际可见功能分别核验。10 个 SKU 的任务应维护 10 份规格、目标 SKU 与双端详情的对应关系。

开放商品创建 schema 的公共详情只生成 SPU 描述。不要向 schema 塞入未经支持的 descModel。独立详情必须从申请单 skuList 按规格和真实 skuId 回读。

本店 TOP 聚合草稿使用 top_sku_aggregation.py configure-details。在已有上次创建回执、同一店铺和 105 草稿状态的前提下，沿用该任务已授权的工作台，逐行设置商品描述，只保存草稿。仅在编辑器明确提供所需控件时可自动完成。验收需要电脑端 desc、手机端 mobileDesc 与各自确认内容相符。已保存但未读回的，继续查询同一草稿。

其他编辑器或类目未显示对应控件时，可在京麦客户端按 sku_detail_mapping.json 逐个设置，并回读验收。历史清单缺少双端内容指纹时只读核对。详见 [TOP 销量 SKU 聚合草稿](top-sku-aggregation.md)。
