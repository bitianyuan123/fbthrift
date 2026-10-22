# 当前工程与性能状态

核对日期：2026-10-22，Asia/Shanghai。开发分支：`dev/urma-two-host-perf-20261021`。
前两轮热路径修改为 `f6725f75c6`、`446d17fd8e`；最近传输实现提交为 `3626c9fe2c`，最终源码 SHA256 见[软件验证](validation/20261022-os-record-optimization.json)。
10 月 22 日采集/解码修复与本地验证另见[恢复记录](validation/20261022-perf-record-recovery.json)。
本页是后续工作的项目上下文；新增结果后原地更新，历史测量记录保持原样。

**当前阶段：1356 已补回 78 条件双端 OS 与 73 项新 record 双端热点；control/app/stat 与服务端 BPF 已形成互补证据。** [综合分析](25-20261022-os-record-analysis.md)确认 URMA 小包的槽位扫描热点、TCP 大包的复制/缺页路径，以及普通 RSS 之外的 HugeTLB 占用。客户端 156 个 BPF 聚合仍缺失；全部旧 IRQ 被截断、PSI 不存在，不能判成零压力。操作者最新报告正在执行测试采集；尚未返回该轮目录、制品身份或数值。本轮仅整理文档，不连接测试机或改变运行代码。

旧 234 轮和新 record 的两端 benchmark SHA256 各自一致，已具备同二进制配对依据；采集时源码 HEAD 不证明编译 commit。原五组失败保留，1310 日志另有五个服务端原件的重解码成功回显。证据只经终端返回，不要求传出文件。

`3626c9fe2c` 新增：`retainedWriteBytes()` 精确增量计数、完成 part 游标、READ 邻居重叠校验、重入推进合并、IOBuf 校验单遍历；IRQ 保存改为完整有界读取和逐 CPU 稀疏格式。前一轮非事件 CQ fd 取消订阅、通知批量 wait/合并 ACK、提交游标等继续保留。见[软件验证](validation/20261022-os-record-optimization.json)与[设计](14-v2-transport-and-validation.md#148-根据-1356-热点消除扫描与重复推进)。**这些优化只有本地软件验证；1356 是新版工具打印旧二进制，新一轮采集结果尚未回传，目标机收益未验证。** [第 19 章](19-performance-diagnostics-workflow.md)保留构建、功能与新版本对照入口；当前任务结束后打印实际结果目录，不重复已经完成的采集。

本轮文档整理新增[当前流程与负载模型](26-current-flow-and-load-model.md)、[通用适配层设计](27-reusable-urma-adapter-design.md)、[跨应用性能方法](28-app-on-urma-performance-method.md)。通用库是设计方案，当前仓库没有新发布的通用库；现有 Core/Provider 可复用，应用仍需对接事件循环、缓冲区寿命及协议语义。跨仓库源码身份见[引用清单](evidence/20261022-cross-app-source-manifest.json)。

本次源码核对补充三项边界：EventBase 安装适配器时仍分配元数据；选择性 CQE 已有批内分组/同路径约束，但目标 SDK 的能力、长期计数和故障完成合同尚未完整核验；本地 Datasystem 默认非事件分支空 CQ 会 nanosleep，不能称为无限纯忙轮询。这些是固定版本源码结论，不是本轮目标机测量结果，详见 26–28 章。

## 1. 证据与入口

| 材料 | 使用方式 |
|---|---|
| [engineering-status.json](engineering-status.json) | 实现、本地验证、硬件执行和待办分别记录 |
| [最新系统分析](25-20261022-os-record-analysis.md) | 三份日志关联后的性能、时延、热点和 OS 分析；修改、未优化原因与验收 |
| [CPU/阶段/BPF 分析](24-20261022-performance-analysis.md) | 1215/1310 的完整表及前一轮修改，按当时状态保留 |
| [10 月 21 日全景结果](22-panorama-results-and-optimization.md) | 历史批次，不代替新条件数值 |
| [全景机器证据](validation/20261021-panorama-diag2.json)、[diag2.log](../../tmp_log/20261021/1600-002/diag2.log) | 改前双机回显及按条件整理的数据 |
| [本地优化验证](validation/20261021-panorama-optimization.json) | `f6725f75c6` 对应软件测试和源码哈希；不代表硬件收益 |
| [第 19 章](19-performance-diagnostics-workflow.md) | 当前任务结束后用第 1.1 节打印实际结果；新实验才按第 1 节准备；第 0 节为历史恢复 |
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
| 10 月 22 日 record 恢复 | 旧首项 server 原件解码 0.953 秒；73 项补采 index 5–77 全部 completed | 新 146 端点解码 0.847–1.106 秒、TID coverage valid，730 步有效，无 stderr；1356 已返回 self/children，仍有未解析 libc 地址，两个 BPF 的后续状态见下行 |

| 10 月 22 日数值/BPF 回传 | control/app/stat 各 78 个唯一轮次；BPF 各 78 轮、服务端 156 个聚合可解析 | 客户端 156 个 not_started/空聚合；1356 已补回新 record 热点及 OS 明细 |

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

完整数值、时延区间、每类瓶颈及无法推断的部分见[25 章](25-20261022-os-record-analysis.md)，阶段表保留在[24 章](24-20261022-performance-analysis.md)。各阶段来自不同事件总体，不相加 P99，不用 app 阶段减 control RTT 冒充网络延迟。OS 窗口内未见换入换出、直接回收和 allocstall；2 MiB 的 URMA 每端 HugeTLB 为 SEND 70 MiB、WRITE/READ 130 MiB，普通 RSS 不能代替总占用。IRQ/PSI 缺失，NUMA 页分布不证明设备局部性或带宽充足；客户端无 BPF 不等于没有调度等待。旧三重复数据保留在 [20 章](20-performance-diagnostics-reference.md)，不与本批单次混合平均。

## 6. 已修故障与最新优化

已修并由后续对应功能覆盖：Rocket EOF 时可选关闭帧使用不可发送的注册分配器；WRITE_IMM 导出 RX 起点 4 KiB 对齐；2 MiB SEND 中请求正文调试缓存持有 RX lease。最后一项在测试服务端对 TCP/URMA 一致关闭正文留存，保留元数据，不能通过增大超时或强行释放业务引用替代。[故障说明](16-two-host-troubleshooting.md)、[配置源码](../../thrift/benchmark/transport_lab/ServerConfig.h)

`f6725f75c6` 已实施：TX/IOBuf 空闲位图、pending 空闲索引、resident RX 索引、精确跨线程释放/重投队列、按代际直接定位 TX CQE、READ offer 顺序和未投递回滚、缓存会话标识、只初始化实际 Native WR/SGE。RX 索引移动仍可能为 O(驻留数)；`rxScanSteps` 不是 CPU 周期或硬件加速倍数。线协议与默认轮询没有改变。

原件优先保全已经在 10 月 22 日回显中得到验证；但“固定五条命令”仍包含重复调用树和默认内联展开，children 继续超时。目标缓存 ELF 为带调试信息的 AArch64，Build ID 与采样一致；perf 6.6 使用 libdw 回溯，libbfd 关闭，外部 GNU addr2line 2.41 反复首条响应失败。已排除简单的缓存缺失/架构/Build ID 不匹配，具体地址查询慢或工具交互原因仍需目标机确认。

当前默认 summary 先取无栈线程清单，再生成 flat self/累计 children，显式关闭内联展开；full 按需导出单份调用链。每步立即核验，保存耗时/字节/错误，300 秒预算不变；原件和已完成证据不因后续超时清空。离线解码、阶段进度、缺项清单、原计划索引补采和新分析/旧原件分离读取已补齐。只有业务、传输、清理和原件有效的诊断失败允许续跑，原失败记录保持原样。

同一份本地 C++ TCP perf 原件上，旧解码在 60 秒内未完成；summary 约 1.2 秒、full 且无 inline 约 1.6 秒，两个采样 TID 都覆盖。目标机现已回传旧首项 server summary 成功（935 样本、16 TID），及全部 73 个补采 case 的双端成功；只证明这 147 个端点的解码/线程覆盖，不证明所有旧失败已恢复或符号回溯完全正确。展示粒度不同，不能称为旧全部内联信息的等价加速，更不代表 ARM/UB RPC 性能收益。部分旧 integration 临时日志已不存在，结构化验证与哈希仍在；新解码验证原件另行保存。

旧回显没有阶段/PMU/proc 数值：首份 overview 因缺 BPF 返回 2，`set -e` 使后续报告未执行；后续命令又读了没有新 analysis 的原目录。新 record 状态报告另有打印预算限制，73 项只打印 1 项，不等于采集只有 1 项。新终端工具自动分页，打印实际 CPU/阶段/传输/线程、perf 符号、BPF 聚合与 OS 差分；保留缺项和省略。内存/网络/磁盘/IRQ 是保存窗口内的观察，不等于独占设备计数或逐 RPC 归因。

此前新增独立报告和 BPF 队列入口；`3626c9fe2c` 包含 C++ 和 runner 修改，部署该版本应安排在采集停止后。本次只改文档，不要求更新正在运行的 checkout。一般更新工程仍可能影响每个新 case 启动的 agent；指南用独立 checkout 避免混版，打印安排在采集间隙。`collect-bpf` 只使用原采集工具与原计划，失败停止，状态存在时拒绝重复运行。

## 7. 下一步与验收口径

1. 操作者正在执行新一轮采集，保持该轮运行代码与配置稳定。1356 的 OS/new-record 已完整回传，不重复旧采集。本轮文档使用 3626 源码与已返回的旧二进制证据，待新结果回传后再验收收益。
2. 已启动任务完成后按第 19 章打印它实际产生的目录；只有明确缺项才补采。新的功能与 control/app/stat/record/BPF 验收均保留独立身份，不覆盖旧失败。`next_step.py print-workflow --workflow RESULT` 按实际选中计划一键打印数值。
3. 验收优先比较 64 B/C16、C64/K1、K4 的 getter/EVB 成本，64 KiB/C4 的 READ/WRITE，2 MiB/C1 的 TCP 缺页/内核复制与 URMA HugeTLB。`tuning_plans.py` 派生两端 I/O 线程 1/2 和 glibc 阈值三重复对照，比较 QPS/P99/CPU/缺页/RSS/HugeTLB 后决定配置。
4. 新 IRQ 格式只能改善未来采集，旧截断原件无法还原；PSI 缺失保留，未知 libc 地址待匹配原 ELF/Build ID/调试符号。SDK 冷路径分项、设备计数、严格同窗 WR 时延仍缺证据，原因与实验要求列在 25 章。


统计约束：C 是客户端总在途上限，K 是连接数；QPS 按完成窗口，时延按请求 cohort；P99 是桶上界。请求间调度间隙影响 QPS，但不进入任一请求 RTT。跨机 monotonic 时间不能直接相减；各阶段总体 P99 不能相加；10 秒外部 profiler 不能直接除以 15 秒 RPC 数。不同实际内存类型、采样层、方法、版本和机器的数据分别比较。

当前构建由 `--lab` 启用应用/回归；Google Benchmark 仅在 `--benchmarks` 或显式 `ProtocolBench` 时需要。双机入口当前构建 13 个目标。[构建说明](../../tools/fbthrift-build/README.md)、[RPC 负载模型](../../thrift/benchmark/transport_lab/README.md)

此前根据三份终端日志完成传输与报告工具修改和本地验证；本次按固定源码版本整理流程、通用适配设计及性能方法，未修改运行代码。ARM/UB 新解码成功来自操作者回传的目标日志；开发环境没有运行新的 ARM/UB 负载，也没有新增 URMA 性能收益声明。
