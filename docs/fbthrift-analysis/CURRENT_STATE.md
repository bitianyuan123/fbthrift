# 当前工程与性能状态

核对日期：2026-10-22，Asia/Shanghai。开发分支：`dev/urma-two-host-perf-20261021`。
上一轮热路径修改：`f6725f75c6b8eb04872f97f14fcd0e6443228f2e`；本轮基于 `185d5471e6` 修改，最终源码 SHA256 记录在软件验证清单。
10 月 22 日采集/解码修复与本地验证另见[恢复记录](validation/20261022-perf-record-recovery.json)。
本页是后续工作的项目上下文；新增结果后原地更新，历史测量记录保持原样。

**当前阶段：control/app/perf-stat 各 78 条件的数值已返回；73 项新 record 已完成但其热点还未打印回来；两层 BPF 各 78 轮执行结束，服务端均有聚合，客户端因缺 bpftrace 均未采到。** 依据 [1215-002](../../tmp_log/20261022/1215-002) 与 [1310-003](../../tmp_log/20261022/1310-003)，详见[最新性能分析](24-20261022-performance-analysis.md)。1215 日志在旧 record 第 2 页开始处结束，尚无 OS 明细。队列退出 0 不能补判客户端 BPF 有效。

旧 234 轮和新 record 的两端 benchmark SHA256 各自一致，已具备同二进制配对依据；采集时源码 HEAD 不证明编译 commit。原五组失败保留，1310 日志另有五个服务端原件的重解码成功回显。证据只经终端返回，不要求传出文件。

本轮已实现：非事件模式取消 CQ fd 订阅、JFCE 批量 wait/合并 ACK、Core 提交游标和常驻 scratch、Native CQ scratch 复用及部分扫描早停；BPF 缺失/空聚合改为诊断失败。正在采用的源码和验证清单见[本轮软件验证](validation/20261022-hotpath-validation.json)。**目标机尚未测试本轮优化，未声明吞吐或时延收益。** [第 19 章](19-performance-diagnostics-workflow.md)先只补打印 OS 与新 record，之后在空闲期更新两端、构建并复测；不重新启动已经完成的旧 BPF 队列。

## 1. 证据与入口

| 材料 | 使用方式 |
|---|---|
| [engineering-status.json](engineering-status.json) | 实现、本地验证、硬件执行和待办分别记录 |
| [最新系统分析](24-20261022-performance-analysis.md) | 78 条件的性能、CPU/时延/BPF 证据、本轮实现与验收 |
| [10 月 21 日全景结果](22-panorama-results-and-optimization.md) | 历史批次，不代替新条件数值 |
| [全景机器证据](validation/20261021-panorama-diag2.json)、[diag2.log](../../tmp_log/20261021/1600-002/diag2.log) | 改前双机回显及按条件整理的数据 |
| [本地优化验证](validation/20261021-panorama-optimization.json) | `f6725f75c6` 对应软件测试和源码哈希；不代表硬件收益 |
| [第 19 章](19-performance-diagnostics-workflow.md) | 当前从第 0 节读取旧数据、重解码和按缺项补采；第 1 节保留新实验入口 |
| [10 月 22 日解码故障](validation/20261022-perf-record-decode-failure.json) | 当前 case 的业务结果、300 秒超时、addr2line 报错与工具/ELF 检查 |
| [完整终端核对](23-profile-coverage-and-recovery-20261022.md)、[新证据](validation/20261022-terminal-evidence.json) | 日志更新至 11:46:40；73 项 record 完成、无自动 BPF、终端打印与执行边界。旧 11:22 快照单独保留 |
| [第 16 章](16-two-host-workflow.md) | 首次准备或恢复 Redis 双机环境、构建和功能测试 |

当前文档在本仓库 `docs/fbthrift-analysis/`；工作区同级 `/root/redis_dev/docs/fbthrift-analysis/` 保留早期快照。第 1–9 章是固定源码审计，第 10–11 章主要是早期工程与 x86 本机 TCP，第 12–15 章描述传输演进。旧文中的“未实测”“每连接 arena”“10 个构建目标”不是当前全局状态。

证据冲突时，先核对源码/二进制版本、负载条件、时间窗和原件；不能仅按文档更新时间选一个数字。源码证明机制，测量证明该条件下的行为，假设需要受控实验验证。

## 2. 已实现的传输与资源机制

| 事项 | 当前实现 | 需要保留的边界 |
|---|---|---|
| 批量与 CQE | TX/RX 批量 post、选择性发送完成、批次尾 signaled、通知合并/调节 | 配置 batch/signal 不等于实际每批数量；策略计数不等于设备 IRQ 数 |
| 轮询 | `busy`、`adaptive`、`event`；RPC factory/benchmark 默认 adaptive/timer | 直接构造适配器不传策略时默认 event；busy 在连接 EventBase 上按次数/时间预算推进并让出，不是独占线程无限自旋；event arm 后重查 CQ 防漏唤醒 |
| 大块传输 | SEND、WRITE_IMM、READ | 当前模式在建链时选定，未按消息大小自动切换；READ 有 offer/ACK 和源内存寿命要求 |
| 注册池 | 可选进程池共享 arena、context、local/exported segment；全局 TX 槽 | `--urma_process_pool=1` 启用，默认关闭；可按设备/NUMA/权限域建立不同池，不是全系统单池 |
| 连接资源 | RX/control window、Jetty、JFR、JFC/JFCE 和信用仍属于连接 | 共享 context 不等于共享 CQ；承诺给远端的 RX 窗口容量不能同时重复借出 |
| 导入与建链 | 有界远端 segment 缓存、pool epoch、窗口范围、预备连接池 | 首次 import 和 Jetty import/bind 仍是冷路径；预备连接默认 0，需配置；不同 peer 的导入数量不会因缓存变成常数 |
| 内存页 | `system`、`hugetlb`、`prefer_hugetlb`；显式映射、预触页、预算和回退记录 | 默认 system；指南推荐 prefer_hugetlb。实际页型参与结果分组，HugeTLB 独立收益未测定 |
| 寿命 | lease、代际校验、两阶段停止、后台退役及不确定 DMA 隔离 | RPC 完成、业务最后引用释放和设备可安全回收是不同事件 |

源码入口：[PollingPolicy](../../thrift/transport/urmalab/PollingPolicy.h)、[Core](../../thrift/transport/urmalab/Core.cpp)、[AsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、[ProcessMemoryPool](../../thrift/transport/urmalab/ProcessMemoryPool.cpp)、[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp)、[建链](../../thrift/transport/urma_rpc/TransportFactory.cpp)。协议和资源合同见[第 14 章](14-v2-transport-and-validation.md)、[第 15 章](15-process-pool-and-short-connections.md)。

每次 hello 内联远端池和本连接所需描述，缓存未命中可直接 import，不先查询池 ID 再补描述。READ 仍有 offer/ACK，信用没有捎带机会时也会单独发控制帧；预注册与缓存不能解释为“没有额外控制通信”。SEND 不需要远端数据段导入；WRITE/READ 对每个不同远端池仍可能需要一份 import。N 个进程完全互连时，缓存不能消除 distinct peer 的 O(N²) 全局导入规模。

## 3. 零拷贝的准确含义

当前路径可概括为：

```cpp
// 启动/建链阶段，伪代码；不是每 RPC 执行。
arena = allocate_prefault_register(config);
factory = transport.makeIOBufFactory();

// 请求/响应编码：从已注册的池借用最终输出。
encode(object, registered_output(factory));
validate_and_post(tx_leases);            // 严格模式不隐式 staging copy

// 接收：IOBuf 持有注册 RX 窗口的 lease。
deliver_movable_iobuf(rx_lease);
decode_to_application_object_or_iobuf(); // 普通 string 仍可分配/复制
```

要消除的是“编码到普通堆，再搬入注册 TX”以及适配器接收搬运。普通协议编码写入仍存在；普通 `std::string` 反序列化不因此变成注册池内对象。任意业务 IOBuf 也不自动属于可发送的注册段；严格的 IOBuf `serialize_copy` 把其数据编码到最终注册输出。

`copiedTxBytes == 0` / `copiedRxBytes == 0` 只证明对应适配器计数范围；整个 RPC 零分配、零复制尚未证明。benchmark 的 `strict_zero_copy` 默认关闭，严格验收需明确启用；普通 borrowed/shared 输入在非严格模式仍可 staging。池耗尽不能用热路径临时注册掩盖。[序列化接口与边界](13-serialization-and-registered-memory.md)

Frozen2、Lazy、IOBufChain 和 FlatBuffers 原位访问属于不同机制。当前公共 Rocket RPC 没有直接启用 Frozen2 协议；免反序列化涉及北向接口、校验和接收数据寿命，仍是独立研究方向。

## 4. 实测批次与可比较范围

双机沿用 Redis 的 server1/agent1：ARM/UB，`bonding_dev_0`；server CPU 48–51 / NUMA 1，client CPU 0–3 / NUMA 0。开发机历史直连 SSH 超时不等于目标机没有执行：操作者在 server1 执行并回传日志。绑核参数不证明核心独占或设备最近 NUMA。

| 批次 | 已取得证据 | 时间及范围 |
|---|---|---|
| 首轮修复后功能/基线 | 两次各 31 项功能通过；16 项基线有效 | 基线预热 1 秒、测量 3 秒、一次；[18 章](18-two-host-results-20261021.md) |
| 独立重复基线 | 16 条件 × 3 次 = 48 次基线有效 | 预热 2 秒、测量 5 秒；[20 章第 7 节](20-performance-diagnostics-reference.md#7-64-kib--c4-send-劣化待验证假设与证伪方法)、[more.log](../../tmp_log/20261021/1600-002/more.log) |
| 单点诊断 | 31 功能 + 4 control + 4 app + 4 perf-stat = 43 完成 | 64 KiB/C4/K1；已有部分应用/CPU 数值；[证据](validation/20261021-diagnostic-1600.json) |
| 最新改前全景 | 31 功能 + 54 池 + 78 control + 78 app + 78 perf-stat = 319 完成 | 计划 553；首个 perf-record 解码失败，后续 233 未运行；诊断预热 2 秒、测量 15 秒、一次 |
| `f6725f75c6` 后的本地验证 | 本地构建、软件功能、ASan/UBSan 和采集解码验证 | 目标二进制身份未确认，不能据后续回显宣布优化验收 |
| 10 月 22 日 `panorama-uh0KtPd9` | 功能 31、池 54、control/app/stat 各 78 完成；原 record 5 项业务/传输有效但解码失败 | 原计划 553 项，229 未启动，其中 record 73、两个 BPF 各 78；新 review 已打印完整 78 条件 |
| 10 月 22 日 record 恢复 | 旧首项 server 原件解码 0.953 秒；73 项补采 index 5–77 全部 completed | 新 146 端点解码 0.847–1.106 秒、TID coverage valid，730 步有效，无 stderr；符号质量未评估，两个 BPF 的后续状态见下行 |

| 10 月 22 日数值/BPF 回传 | control/app/stat 各 78 个唯一轮次；BPF 各 78 轮、服务端 156 个聚合可解析 | 客户端 156 个 not_started/空聚合；新 record 热点及 OS 明细尚未回传 |

319 是执行次数，不是独立负载条件数。全景有 78 个成功对照条件，矩阵不是参数的完整笛卡尔积；同一 overview 打印两次也不是重复实验。54 个池实验已执行，但回显未展开注册/import、命中、建链和内存数值，池收益尚未量化。

10 月 21 日旧轮首个 perf-record 的 `decode_profile` 超时导致原始业务结果未取回。双端 exit=0 不足以补判该项有效；该旧轮其余 77 个 perf-record、156 个 BPF 未执行。10 月 22 日业务原件先回收已生效，当前故障不能再归因为“业务结果未取回”。全景 app/stat 的 `capture=recorded` 仍不能代替读取阶段、事件和系统原件。

## 5. 当前性能认识

新批次 `serialize_cpu`、adaptive/timer、batch16/signal16 的无采样 control（每条件一次，测量 15 秒）：

| 条件 | TCP QPS / avg µs | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| 64 KiB / C4 / K1 | 13,885 / 284.375 | 14,283 / 261.694 | 37,960 / 84.540 | 34,736 / 97.635 |
| 2 MiB / C1 / K1 | 184 / 5426.009 | 663 / 1443.518 | 1365 / 725.635 | 1561 / 630.060 |
| 64 B / C64 / K4 | 166,515 / 353.529 | 69,029 / 905.976 | 74,783 / 819.639 | 68,315 / 883.194 |

SEND 大包慢于 TCP 是旧批次现象，不能再写成当前结论。新数据仍暴露 URMA 小包 K1→K4 降速和单个 EventBase 高 CPU。高并发 SEND 的 app 轮中 EVB busy 均值约 441 µs，executor wait/run_wall 约 1.92/2.45 µs，优先处理事件循环与回复推进，不能称 CPU worker 池饱和。

服务端 BPF 在 event、busy、adaptive/timer 都出现百万级 epoll/ioctl。源码证明旧适配器无条件监听 CQ fd，SDK bonding 的 `wait_jfc` 会进入该系统调用路径；已修改订阅和批量消费。TCP 2 MiB 服务端约 17 秒观察窗内 471 万次 minor fault、8.51 秒系统态 CPU，URMA 对应条件只有数千次缺页。加入显式 glibc 分配阈值对照，尚不能断言全部由 mmap/unmap 引起。

完整数值、时延区间、每类瓶颈及无法推断的部分见[24 章](24-20261022-performance-analysis.md)。各阶段来自不同事件总体，不相加 P99，不用 app 阶段减 control RTT 冒充网络延迟。OS 未回传前不归因 NUMA、IRQ、内存带宽或磁盘；客户端无 BPF 不等于没有调度等待。旧三重复数据保留在 [20 章](20-performance-diagnostics-reference.md)，不与本批单次混合平均。

## 6. 已修故障与最新优化

已修并由后续对应功能覆盖：Rocket EOF 时可选关闭帧使用不可发送的注册分配器；WRITE_IMM 导出 RX 起点 4 KiB 对齐；2 MiB SEND 中请求正文调试缓存持有 RX lease。最后一项在测试服务端对 TCP/URMA 一致关闭正文留存，保留元数据，不能通过增大超时或强行释放业务引用替代。[故障说明](16-two-host-troubleshooting.md)、[配置源码](../../thrift/benchmark/transport_lab/ServerConfig.h)

`f6725f75c6` 已实施：TX/IOBuf 空闲位图、pending 空闲索引、resident RX 索引、精确跨线程释放/重投队列、按代际直接定位 TX CQE、READ offer 顺序和未投递回滚、缓存会话标识、只初始化实际 Native WR/SGE。RX 索引移动仍可能为 O(驻留数)；`rxScanSteps` 不是 CPU 周期或硬件加速倍数。线协议与默认轮询没有改变。

原件优先保全已经在 10 月 22 日回显中得到验证；但“固定五条命令”仍包含重复调用树和默认内联展开，children 继续超时。目标缓存 ELF 为带调试信息的 AArch64，Build ID 与采样一致；perf 6.6 使用 libdw 回溯，libbfd 关闭，外部 GNU addr2line 2.41 反复首条响应失败。已排除简单的缓存缺失/架构/Build ID 不匹配，具体地址查询慢或工具交互原因仍需目标机确认。

当前默认 summary 先取无栈线程清单，再生成 flat self/累计 children，显式关闭内联展开；full 按需导出单份调用链。每步立即核验，保存耗时/字节/错误，300 秒预算不变；原件和已完成证据不因后续超时清空。离线解码、阶段进度、缺项清单、原计划索引补采和新分析/旧原件分离读取已补齐。只有业务、传输、清理和原件有效的诊断失败允许续跑，原失败记录保持原样。

同一份本地 C++ TCP perf 原件上，旧解码在 60 秒内未完成；summary 约 1.2 秒、full 且无 inline 约 1.6 秒，两个采样 TID 都覆盖。目标机现已回传旧首项 server summary 成功（935 样本、16 TID），及全部 73 个补采 case 的双端成功；只证明这 147 个端点的解码/线程覆盖，不证明所有旧失败已恢复或符号回溯完全正确。展示粒度不同，不能称为旧全部内联信息的等价加速，更不代表 ARM/UB RPC 性能收益。部分旧 integration 临时日志已不存在，结构化验证与哈希仍在；新解码验证原件另行保存。

旧回显没有阶段/PMU/proc 数值：首份 overview 因缺 BPF 返回 2，`set -e` 使后续报告未执行；后续命令又读了没有新 analysis 的原目录。新 record 状态报告另有打印预算限制，73 项只打印 1 项，不等于采集只有 1 项。新终端工具自动分页，打印实际 CPU/阶段/传输/线程、perf 符号、BPF 聚合与 OS 差分；保留缺项和省略。内存/网络/磁盘/IRQ 是保存窗口内的观察，不等于独占设备计数或逐 RPC 归因。

上一轮新增独立报告和 BPF 队列入口；本轮已经修改 C++ 和 runner，必须在采集停止后更新两端。一般更新工程仍可能影响每个新 case 启动的 agent；指南用独立 checkout 避免混版，打印安排在采集间隙。`collect-bpf` 只使用原采集工具与原计划，失败停止，状态存在时拒绝重复运行。

## 7. 下一步与验收口径

1. 用独立报告目录执行 `print-existing --section os` 和 `--section record-new`，补回尚未返回的原件数值。CPU/app/transport/线程和服务端 BPF 已返回，不重复整批打印。
2. 空闲期按第 19 章检查并安装两端 BPF 依赖，更新、增量构建和部署本轮源码。先功能，再以新目录采集 control/app/stat/record/BPF；这是新版本验收，不覆盖旧失败。完成后 `next_step.py print-workflow --workflow RESULT` 按该目录选中计划一键打印全部数值，可用 `--section` 分节回传。
3. `tuning_plans.py` 从保存的 control 派生两端 I/O 线程 1/2 对照和 glibc 阈值对照，三次重复；全局 C/K、CPU 集和其他负载保持不变。比较 QPS/P99/CPU/缺页及 RSS/PSS 后再决定默认配置。
4. 仍缺 SDK alloc/prefault/create/register/import/bind 分项、严格同窗外部工具与传输增量、稀疏 post→CQE、设备计数。现有证据不能给出逐 RPC/WR 完整因果分解；其优先级及未实施原因见 24 章。

统计约束：C 是客户端总在途上限，K 是连接数；QPS 按完成窗口，时延按请求 cohort；P99 是桶上界。请求间调度间隙影响 QPS，但不进入任一请求 RTT。跨机 monotonic 时间不能直接相减；各阶段总体 P99 不能相加；10 秒外部 profiler 不能直接除以 15 秒 RPC 数。不同实际内存类型、采样层、方法、版本和机器的数据分别比较。

当前构建由 `--lab` 启用应用/回归；Google Benchmark 仅在 `--benchmarks` 或显式 `ProtocolBench` 时需要。双机入口当前构建 13 个目标。[构建说明](../../tools/fbthrift-build/README.md)、[RPC 负载模型](../../thrift/benchmark/transport_lab/README.md)

本次依据工程、Git 历史、Redis 采集经验和两份新终端日志更新上下文，修改并验证传输和报告工具。ARM/UB 新解码成功来自操作者回传的目标日志；开发环境没有运行新的 ARM/UB 负载，也没有新增 URMA 性能收益声明。
