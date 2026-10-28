# 2026-10-28 交接文档修订校验

审阅基点：fbthrift 分支 `dev/urma-two-host-perf-20261021`，提交 `e864636a63`。
本轮只修改文档、图及文档状态索引；没有构建新应用制品、执行应用测试或访问目标测试机。

## 1. 修订范围

| 文档 | 实质修订 |
|---|---|
| [63 性能总览](../63-baseline-performance-and-document-map.md) | 定义工作线程/事件线程方法、负载和指标；保持实测数值 |
| [64 应用接入](../64-urma-sdk-application-integration.md) | 区分应用绑定、公共实现提取与外部对象零拷贝接口扩展 |
| [65 手工操作](../65-developer-performance-manual.md) | 用配置字段表替代结构化对象示例；解释方法名；保留操作入口 |
| [66 交接总览](../66-developer-handoff-and-open-work.md) | 请求时序、时间戳公式、性能假设、适配与测试判定 |
| [67 池与事件循环](../67-connection-pooling-and-event-loop.md) | 建链时序、池状态、通知消费和有界推进；正常引用等待与DMA不确定隔离分别处理 |
| [68 Redis修改范围](../68-native-redis-sdk-migration.md) | 依据真实接口判断可接入；按文件/接口/状态计修改量；完整writeCopy返回与回调约束 |
| [69 原生测试](../69-sdk-functional-stability-test-plan.md) | 原生用例盘点、准确测试名/断言、功能/性能/稳定性覆盖及具体选用 |
| SDK说明、README、当前状态 | 同步接入判断和导航；未改变SDK ABI、协议或构建接口 |

原先校验记录保留在其提交历史中；其中人周估算不再用于当前接入评价。

## 2. 源码依据与独立审阅

| 对象 | 核对方式与结论 |
|---|---|
| Core/native | 直接读当前Core、NativeProvider、内存池和构建导出；可以通过应用C/C++桥消费 |
| writeCopy返回 | 非空输入非Ok属于本次操作准入前拒绝；Exhausted同时检查Core状态；Ok后可能已有同步设备失败，不能重放 |
| 预备池/事件循环 | 核对工厂、PreparedReservoir、Core、PollingPolicy、Folly适配；RX预投在connect，JFCE经SDK消费 |
| 连接退役 | DMA安全未确认才进入隔离；DMA安全但业务仍持引用属于正常保留，最后引用结束后再回收 |
| 原生fbthrift测试 | 固定基点 `ed498f3ec3500706322fe761a69513d72a8e9a70`；区分原生测试与本工程新增TransportLab/URMA测试 |
| 原生Redis | 读取tag `8.10.2`的git对象 `498ecd0d6d007db11ddb3aea9428552598a78622`；不以修改版工作树替代原生源码 |
| 跨章检查 | 66性能/线程/池语义独立审阅；64、66、68的接入分类一致；修改量是补丁组织方案，不是已完成diff |

## 3. 基线不变性

只读证据检查命令：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-ab-delivery/check.py --check
```

结果：15组control、2组应用阶段摘要复核有效；交付完成、已知缺陷保留、严格性能目标未通过；
剩余基线候选和必需采集均为0。选定AA、最终交付清单和性能验收记录未修改。
这次检查不是重新执行测试负载。

## 4. 文档构建与检查

以下仅记录文档校验，不升级为应用功能或硬件验证。

| 检查 | 结果 |
|---|---|
| 第63–69章Shell代码块 | 28段 `bash -n` 通过；仅语法检查，未执行命令中的负载 |
| 新交接主体第66–69章 | 8张时序/条件流程图；无JSON展示代码块 |
| fbthrift原生文件 | 23个所引原生源码文件与固定提交逐字节一致；26个选中测试声明存在 |
| Redis原生文件 | 27个固定提交文件可读取，按标题及正文审查；当前修改版未代替原生依据 |
| 基线数据 | AA快照、最终清单及性能验收记录与审阅前字节一致 |
| 工程状态 | 仅增加文档修订引用和接入判断，原有状态字段保持 |
| 源码范围 | 无运行时、API、ABI、wire或构建接口修改；SDK.md说明随源码包更新 |
| 格式 | `git diff --check`通过 |
| 完整阅读版 | 1701处库内链接、280处工作区外部引用；52张图、940个标题；无坏链接、锚点、缺图或浏览器错误 |

图的可编辑Mermaid与SVG一并保存；请求时序、事件等待及内存接口选择图已查看渲染结果。

## 5. 修订文档内容指纹

用于核对本轮文档，不代替应用二进制身份。

| 文件 | SHA-256 |
|---|---|
| 63-baseline-performance-and-document-map.md | `79bc004a56fcf06e6724243808b7e179ff9796cf55595b500235cd4be8a7ee4c` |
| 64-urma-sdk-application-integration.md | `9512df8812a6929d41f5885b62fcd3d7591d923c6299d76ee9556694937b5d04` |
| 65-developer-performance-manual.md | `a84261431d271a1ffb64ecf50abdaa1faea9f3edd0dc51c15862d111af564959` |
| 66-developer-handoff-and-open-work.md | `339debfc04a91edf6c29dfd028ae17a7c5ca4bcad6a842946b5a27105c8cbac5` |
| 67-connection-pooling-and-event-loop.md | `6b783dd6fa5ff5207c403a0d6fafbacc433b0fb991aca869127bd1c3fd72ac09` |
| 68-native-redis-sdk-migration.md | `ea109e4711aacaf66b1b998afb8d0387c4367009aa31f9cf3416471095aa7fb7` |
| 69-sdk-functional-stability-test-plan.md | `69f0e6b0f54e4ce23377b3d38271da8d5a9c0b1290200d4c4018a71dc9184cef` |
