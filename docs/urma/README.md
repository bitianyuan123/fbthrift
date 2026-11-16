# fbthrift on URMA：开发与评审文档

本目录是当前实现、设计与性能结论的工程文档入口。适用范围为 C++ Rocket RPC、独立 UrmaLab C++ 传输库及 TransportLab 双机测试。上游其他语言与协议的原生资料仍见 [thrift/doc](../../thrift/doc)。

## 1. 阅读路径

| 读者/问题 | 文档 | 主要内容 |
|---|---|---|
| 架构：一个 RPC 怎样执行？ | [原生架构](architecture.md) | 4+1 视图、线程交接、具体调用序列、IPO、Folly 边界、负载模型 |
| 设计：URMA 怎样保持 RPC 语义？ | [传输设计](transport-design.md) | 修改后的 4+1、建链、SEND/WRITE/READ、CQ、内存、注册、关闭和资源寿命 |
| 代码评审：为什么改这些地方？ | [修改分析](change-analysis.md) | 具体接口与调用点、必要性、替代方案、ABI/可靠性、RDMA 与 URMA 边界 |
| 性能：证据支持什么结论？ | [综合性能分析](performance.md) | 实测数据、时延分段、线程/OS 热点、资源预算、未关闭问题、定向实验 |
| 开发：怎样构建、运行和接入？ | [开发者使用指南](developer-guide.md) | 依赖与在线/离线构建、IDL 生成、安装库、手工 TCP/URMA C/S、应用接入 |
| 配置：每个参数改变什么？ | [配置参考](configuration.md) | C/S 参数、模式与设备、轮询、池预算、采样开关及实际默认值 |
| 测试：怎样证明正确与有效？ | [测试与采样指南](testing.md) | benchmark 负载、原生用例、双机一键入口、手工 perf/BPF、终端回传和稳定性 |

首次使用按 `developer-guide → configuration → testing`；修改代码前按 `architecture → transport-design → change-analysis`；性能工作从 `performance` 的证据与未关闭问题开始。

## 2. 当前交付范围

```text
应用IDL / generated client / handler
  → fbthrift Compact/Binary + Rocket
  → fbthrift URMA Factory + Thrift 能力绑定
  → 安装的 UrmaLab::folly → UrmaLab::core + UrmaLab::native
  → 目标机 liburma / provider / UB 设备
```

| 项目 | 当前状态 |
|---|---|
| 源码依据 | fbthrift `d375dd87a3867676c4c903404e80bfdc895cc8b6`；独立库 `ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec`；本次整理不改变运行时传输代码 |
| 安装依赖 | `UrmaLab 0.3.0` 的 `core/native/folly`，C++ ABI3；不能以另一 C ABI 库替代此消费接口 |
| 本地软件验证 | 安装消费、显式源码开发模式、TCP-only、模拟完成/故障和工具路径已有验证；实际覆盖见测试指南 |
| 硬件性能 | 综合报告保留 2026-10-26—27 等已采集数据；拆库后新制品尚未完成双机硬件复验 |
| 性能结论 | 首版按已知缺陷交付；小包事件线程场景和单位 CPU 成本仍有明显差距，严格性能目标未通过 |
| 能力边界 | 注册缓冲减少传输 staging；普通字段编码/对象物化仍存在；Prepared 储备不是已连接会话池；流、sink、TLS 等未全面硬件验收 |

当前库适配与旧基线制品不是同一个二进制。不得将旧吞吐和时延数值作为安装库版本的已测性能，也不得把正常退出或软件测试通过解释为 DMA/设备故障已经验证。

## 3. 文档和数据维护

```text
代码改变 → 同步更新对应设计/修改说明/参数
新实验   → 校验身份、完整性与比较条件 → 更新综合数据和结论
旧结论失效 → 替换正文并保留必要的版本/证据边界
```

本分支当前树不保存历史执行日志、逐轮分析、临时构建和测试记录。性能文档及 [performance-data.csv](performance-data.csv) 仅保留复算结论所需的数据；原始历史证据可通过固定 Git 版本追溯。该清理不重写祖先提交，也不删除已有分支。

所有示意图的源代码直接位于 Markdown 的 Mermaid 块；表格与伪代码附当前源码入口。可用 [文档渲染器](../../tools/urma-docs/render.py) 生成离线 HTML 并检查本地引用与图语法：

```bash
# 需 Python Markdown、Playwright 及其 Chromium；Mermaid 为预先准备的浏览器 bundle。
python3 tools/urma-docs/render.py --mermaid-js /path/to/mermaid.min.js \
  --output /tmp/fbthrift-urma-docs
```

生成物留在指定输出目录，不作为另一份需手工同步的文档。原始采样、终端打印和运行结果同样保留在采集端或仓库外。
