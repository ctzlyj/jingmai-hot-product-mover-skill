# Changelog

## 1.3.7 候选

新增同店原样复刻、图位授权范围和完整交付报告；复用源 SKU 已审核的素材、视频，按原任务防重。商品系列成员与买家选项独立核实。TOP SKU 聚合的逐 SKU 详情可以沿已保存的原草稿在官方编辑页配置、仅保存草稿并回读对应关系。

## 1.3.6 候选

`shop-copy recheck-candidates` 从已保存的只读对账报告补查剩余候选。按两端完整现行规格核对明确具名量度以及其余已验证的维度。可附原受理正文和同目标官方历史读回，区分保留目标 SKU ID 与重建后按目标值坐标定位。生成独立增量和新增链接 CSV，平台调用为零。

## 1.3.5 候选

既有商品只读核查可沿商家的原任务目录，从已受理的发布正文追溯显示别名。每个目标 SKU 的当前完整销售属性保存在本机回执；规格对应、显示名是否逐字一致及销售属性值相对次序分别报告。分组报告明确基于本次声明的目标值分类。

## 1.3.4 候选

新增 `shop-copy compare-existing`。指定两店现存商品即可只读核查，无需恢复历史发布阶段。全量源 SKU、匹配及缺失、销售维度顺序、商家指定的分组、货号、价格和两类库存证据分别记录在本机报告。

## 1.3.1 候选

搬家后的素材与短标题按两个已核验的店铺、商品、SKU 和图位分别交付。同一个源对应多个目标时可以逐链接核实。源为空的补绑任务返回未交付，已提交但结果不明的槽位先核对原回执。新增同一份源码安装回归覆盖采销业务入口和商家包装器。

## 1.3.0 (2026-11-27)
接入「TOP销量SKU聚合草稿」模式（只保存草稿，不上架）。
- 新增 `scripts/top_sku_aggregation.py` 与 `references/top-sku-aggregation.md`；复用现有 jdo 桥与 win_no_window，不新增业务能力、不改总入口 registry。
- TOP N 改为按 SPU 的 `orderQty30d` 汇总排名，`salesVolume` 仅作参考。
- 提交增加 `submit_state.json` 状态机（PREPARED/SUBMITTING/CREATED/UNKNOWN），已有 applyId 停止，未知结果先回查，确认未创建才允许 `--retry`。
- SKU 维度详情默认生成逐 SKU HTML+映射+京麦客户端人工步骤，交付 `detailMode=SPU`、`skuDetailManualPending=true`；不包含网页自动化。
- 聚合前断言 brandId/categoryId/关键类目属性一致；尺寸/重量/运费模板/承诺取 TOP1 并在确认清单明示。
- 浏览器 Profile 锁改为只读检测并停止，不按 PID 强杀、不删除别人的锁。
- 新增假数据回归：配置校验、payload、价格断言、单颜色维度、图片≥5、逐 SKU 详情映射、提交状态机、无网络。


## 1.2.8 (2026-11-26)
- 修正 SkillHub 打包：清除运行测试产生的 __pycache__/.pytest_cache，确保发布包不含缓存文件。


## 1.2.7 (2026-11-26)
SKU 维度详情模式边界修正。
- 明确“详情随 SKU 切换”仅京麦客户端人工设置；开放 API / schema / 网页端均不支持。
- 禁止探测 descModel、灰度 key、网页自动化或客户端 CDP。
- 交付模板增加 detailMode=SPU、skuDetailManualPending、待设置 SKU 列表和客户端人工步骤。
- 回读规则强制同时核对 productInfo.productDetailDesc 与 skuList[].productDetailDesc.desc，接口 success 不再视为生效。


## 1.2.6 (2026-11-11)
大请求桥去掉对 CLI 版本/运行时指纹的整体拒绝，小请求不再依赖系统 Python（P0-1）。
- 小请求（命令行放得下）直接走官方 CLI，不需要系统 Python 3.12，也不提取 CLI 内部运行时；只有超过命令行上限的大请求才走桥。
- 桥不再按 sha256/CLI 0.3.4 拒绝：遇到没见过的运行时，子进程探测 `cmd_invoke` 与所需字段，通过即放行，按指纹缓存；不通过才提示“CLI 改变了大请求的发送方式”。已在 CLI 0.3.4 与 0.3.7 上验证。
- 自检：大请求桥不可用不再让 `environmentReady=false`；改为 `capabilities.largeRequests` 与 `nextActions`(large-requests)，只用人话说明受影响（发品、整版编辑、属性补全、素材绑定）、不受影响（查询、审计、授权、本地生成）和下一步。
- 结论与取舍：方案甲（CLI 自带环境/拆分 body）不可行；方案乙（自签名）需读取 AppSecret/Token，未经负责人确认不做。3.12 宿主仍是大请求前提，见 `references/large-requests-and-cli-versions.md`。
- vendor/jdo-cli 仍是 0.3.4，属于 jingmai-cli-linker 的改动，本仓库不改，建议见上述文档。

## 1.2.5 (2026-11-08)
- 仅测试修复：`test_video_handoff` 的试听确认用例不再依赖本机是否装有 11190（1.2.4 包内在未安装 11190 的机器上有 2 个用例失败）。功能与 1.2.4 相同。

## 1.2.4 (2026-11-08)
接入主图视频 11190@1.1.2 的安全交接检查。
- `photo_video.py` 绑定前强制：只读 `manifest.video.localPath`（不扫目录），`--mp4` 必须等于它；调用 11190 `pop_video.py verify-handoff`（非 0 即停）；再独立核 `bindable`/`mode`/`label`/`taskId`/`qc` 与视频、封面 SHA256。检查通过之前不探测文件、不核店、不访问平台。
- 试听确认：`voiceReviewRequired=true` 时须用户原话「已试听，确认绑定」或「接受口播风险，确认绑定」，记录 `manifest.video.voiceReview`（原话、时间、视频 SHA）；SHA 变化即失效。
- 旧版（1.1.0）视频包缺 `sha256`/`runId`/`voiceReviewRequired`：不绑定，`--diagnose` 只读诊断并给迁移提示；不提供手工写 SHA 的路径。
- 上传前、传输后、保存前、绑定前复核源文件 SHA；传输中被替换则标记传输不明并停止，不保存、不绑定。

## 1.2.3 (2026-11-07)
真实验收（千百日用品质店店，商品 10036442406541）暴露的缺陷修复。
- 在架判断：接受真实在架值 `productStatusNew=103`（和 `1`）；104/105 等不算在架。1.2.2 把 103 误判为未在架。
- 结构化销售属性：支持 `templateSkuProps`（`styleTemplateSkuProps`/`sizeTemplateSkuProps`）；新增 `discover-sale-templates` / `apply-sale-templates`；官方接口无权限时从同店同末级类目在架商品只读发现框结构；无法确定则发布前停止并一次提问；缺 `templateSkuProps` 时 `build_listing` 阻止发布。
- 默认主图/详情限制：只画实拍商品、不加非售卖物、不写未确认宣传语/承重/认证/功效/价格促销、规格层数颜色与 SKU 一致；白底首图明确“不要任何场景”；`facts.includedItems` 可放行用户确认的赠品。
- 发布结果防重复：平台返回错误码记为 `REJECTED`（保存原文）；`REJECTED`/`UNKNOWN` 必须先 `confirm-not-created` 只读回查（货号+同标题）才允许再次提交；回查到商品则接管。
- 文档：平台预校验通过不代表结构化销售属性正确。

## 1.2.2 (2026-11-07)
- 首发前自动生成 6–8 个竖版详情模块，覆盖全部 SKU；发布前强制门槛；发布后 PC/mobile 回读；`detail-repair`。

## 1.2.1 / 1.2.0
- 实拍图上新三款公司 GPT 模型生成与评审发布流程。
