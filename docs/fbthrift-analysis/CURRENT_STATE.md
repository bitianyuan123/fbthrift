# 当前工程与性能状态

核对日期：2026-10-22，Asia/Shanghai。开发分支：`dev/urma-two-host-perf-20261021`。
本次核对的性能代码提交：`f6725f75c6b8eb04872f97f14fcd0e6443228f2e`。
本页是后续工作的项目上下文；新增结果后原地更新，历史测量记录保持原样。

**当前阶段：已有 ARM/UB 双机功能与多条件性能结果；针对改前结果的传输优化和采集修复已通过本地验证，当前代码仍待目标机复测。** 最新硬件回显没有打印目标 commit 和二进制哈希，不能把上传日志的提交或上述代码提交当成被测二进制身份。

## 1. 证据与入口

| 材料 | 使用方式 |
|---|---|
| [engineering-status.json](engineering-status.json) | 实现、本地验证、硬件执行和待办分别记录 |
| [全景结果与优化](22-panorama-results-and-optimization.md) | 当前性能现象、候选机制、已改代码和复测范围 |
| [全景机器证据](validation/20261021-panorama-diag2.json)、[diag2.log](../../tmp_log/20261021/1600-002/diag2.log) | 改前双机回显及按条件整理的数据 |
| [本地优化验证](validation/20261021-panorama-optimization.json) | `f6725f75c6` 对应软件测试和源码哈希；不代表硬件收益 |
| [第 19 章](19-performance-diagnostics-workflow.md) | 当前续测入口：更新、增量构建、部署、功能门禁、全景采集与分页分析 |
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
| `f6725f75c6` 后 | 本地构建、软件功能、ASan/UBSan 和采集解码验证 | ARM/UB 功能与性能复测待做 |

319 是执行次数，不是独立负载条件数。全景有 78 个成功对照条件，矩阵不是参数的完整笛卡尔积；同一 overview 打印两次也不是重复实验。54 个池实验已执行，但回显未展开注册/import、命中、建链和内存数值，池收益尚未量化。

首个 perf-record 的 `decode_profile` 超时导致原始业务结果未取回。双端 exit=0 不足以补判该项有效；其余 77 个 perf-record、156 个 BPF 未执行。全景 app/stat 的 `capture=recorded` 也不能代替读取阶段、事件和系统原件。

## 5. 当前性能认识

以下三重复基线是 `serialize_cpu`、K1、adaptive/timer、请求和响应各 64 KiB、C4；不要与全景单次成绩混合平均：

| 传输 | QPS | avg µs | P99 桶上界 µs |
|---|---:|---:|---:|
| TCP | 13,507.07 | 292.147 | 380.927 |
| SEND | 10,364.33 | 354.535 | 401.407 |
| WRITE_IMM | 37,917.20 | 85.857 | 111.615 |
| READ | 34,344.47 | 101.433 | 119.807 |

这些是分析器合并值，P99 不是三次 P99 的平均。SEND 三次均低于 TCP 三次最小值，劣化有重复证据；WRITE/READ 在这组条件明显更快。它不能推出所有 RPC 负载都适合某一种模式。

全景的其他关键现象：64 B/C1 SEND 快于 TCP；2 MiB/C1 SEND 慢于 TCP，而 WRITE/READ 明显更快；固定 64 B/C16，K1→K4 时三种 URMA 均降速；64 KiB/C4 SEND 切 busy 后 QPS 增加约 38.2%，但尚缺 CPU 代价。因此应同时检查消息大小、连接推进、线程交接和执行方式，不能只优化一个慢点。[各条件原值与解释](22-panorama-results-and-optimization.md)

当前只能把 SEND 分片、状态扫描、EventBase 公平性、轮询延后、编解码/分配作为待验证解释。未取得完整目标 CPU 栈和 off-CPU，不能宣布已定位 futex、eventfd、锁、NUMA、带宽或某函数的瓶颈占比。

Folly 分析仍覆盖 EventBase、AsyncTransport/AsyncSocket、IOBuf、executor、Future/coro 及同步机制；CPU 任务不逐次等于 futex 唤醒，I/O 任务不逐次等于 eventfd。普通 CPU 方法通常经过 EVB→CPU→EVB；EVB 方法和其他执行路径需单独计量。[Folly](08-folly-boundary-and-wakeup.md)、[线程与等待](02-internal-performance.md)

## 6. 已修故障与最新优化

已修并由后续对应功能覆盖：Rocket EOF 时可选关闭帧使用不可发送的注册分配器；WRITE_IMM 导出 RX 起点 4 KiB 对齐；2 MiB SEND 中请求正文调试缓存持有 RX lease。最后一项在测试服务端对 TCP/URMA 一致关闭正文留存，保留元数据，不能通过增大超时或强行释放业务引用替代。[故障说明](16-two-host-troubleshooting.md)、[配置源码](../../thrift/benchmark/transport_lab/ServerConfig.h)

`f6725f75c6` 已实施：TX/IOBuf 空闲位图、pending 空闲索引、resident RX 索引、精确跨线程释放/重投队列、按代际直接定位 TX CQE、READ offer 顺序和未投递回滚、缓存会话标识、只初始化实际 Native WR/SGE。RX 索引移动仍可能为 O(驻留数)；`rxScanSteps` 不是 CPU 周期或硬件加速倍数。线协议与默认轮询没有改变。

采集修复已经先保全业务/采样原件，再执行固定五次、有总预算的 perf 解码；只有业务、传输、清理和原件有效的诊断失败允许续跑。该逻辑尚需真机复验。部分本地 integration 临时原始日志已不存在，结构化验证记录和哈希仍在；本地 perf 解码原件不能当成 ARM/UB 性能结果。

## 7. 下一步与验收口径

1. 保留改前 `panorama-NKshIoFd/run`，按第 19 章分页读取已有 app/perf/proc/pool 数值。
2. 当前代码增量构建、双端部署，保存实际 commit、dirty 状态、依赖/SDK、构建参数和二进制哈希；功能和关闭门禁后，在新目录复测全部 78 条件，并补齐 perf-record、syscall、off-CPU。
3. 对收益与回归条件至少重复三次，尽量交错执行；同时检查尾延迟、两端 CPU/内存、空闲行为和池资源寿命。批量×signal、共享 CQ、动态传输选择、NUMA/IRQ 调整分别立实验，不把它们宣称为本轮已完成。
4. 补观测：SDK alloc/prefault/create/register/import/bind 分项、严格应用/外部工具同窗、同窗传输计数增量、稀疏 post→CQE、设备计数。已有 app profiling 不能给出完整逐 RPC、逐 WR 时延分解。

统计约束：C 是客户端总在途上限，K 是连接数；QPS 按完成窗口，时延按请求 cohort；P99 是桶上界。请求间调度间隙影响 QPS，但不进入任一请求 RTT。跨机 monotonic 时间不能直接相减；各阶段总体 P99 不能相加；10 秒外部 profiler 不能直接除以 15 秒 RPC 数。不同实际内存类型、采样层、方法、版本和机器的数据分别比较。

当前构建由 `--lab` 启用应用/回归；Google Benchmark 仅在 `--benchmarks` 或显式 `ProtocolBench` 时需要。双机入口当前构建 13 个目标。[构建说明](../../tools/fbthrift-build/README.md)、[RPC 负载模型](../../thrift/benchmark/transport_lab/README.md)

以上是本次知识校准的结果，不是新一轮实测。本次没有运行硬件负载，也没有新增性能收益声明。
