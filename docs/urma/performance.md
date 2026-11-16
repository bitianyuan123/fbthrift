# fbthrift on URMA：综合性能分析

本文固定可复算的性能结果、计量边界和剩余问题。当前源代码基于 fbthrift
`d375dd87a3867676c4c903404e80bfdc895cc8b6`，使用独立 urmalib
`ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec`。源码分析日期为 2026-11-16；
本文汇总 2026-10-20 的本机 TCP、2026-10-21—27 的双机 RPC/URMA 原语及定向优化实测。库化后的制品只有本地软件回归，尚无新的双机硬件性能结果。

**首版性能交付已完成，质量为“保留已知缺陷”；“相比 TCP 不存在显著 URMA 附加瓶颈”的严格目标未通过。**
工作线程执行的小包场景吞吐优于 TCP，单位 CPU 成本却更高；事件线程执行同一短业务时，
URMA 吞吐低于 TCP，且 RTT、P99 和单位 CPU 成本均较差。以下数值支持这些判断，不能据库化成功改写结论。

- [架构与原生流程](architecture.md)、[URMA 详细设计](transport-design.md)、[源码修改分析](change-analysis.md)解释实现。
- [开发者指南](developer-guide.md)、[配置](configuration.md)、[测试与采样](testing.md)给出执行方法。
- [选定制品数据](performance-data.csv)保留 AA/AB 的 27 个有效 control 运行；[负载与机制数据](performance-workload-data.csv)另保留本机闭环 50、双机全矩阵 48、SG 对照 6、容量曲线 18 个运行的必要投影。均不是原始执行日志。

本文按问题综合旧汇报，而不以最终小包基线替代整个性能研究范围：

| 原汇报主题 | 本文位置 | 覆盖与缺口 |
|---|---|---|
| 本机 TCP 并发、开环、线程交接 | §2.3、§2.4 | 完整五类闭环与六次开环；x86 VM loopback，不能与 ARM 双机作协议收益对照 |
| 双机四类负载、三种 URMA 方式 | §6.1–§6.3 | 保留全部 16 条件及小包 K4 退化；历史表不冒充 AA/拆库新制品结果 |
| 应用阶段、系统 perf/BPF、内存/IRQ | §4、§5 | 同请求阶段、独立 hook、OS 窗口分开；保留匿名符号、缺采和设备归属缺口 |
| batch/CQE/SG、轮询与 timer 取舍 | §7.2、§7.3 | 数值、实际机制命中及不采纳原因；不是只列已实现特征 |
| 进程池、预备资源、短连接与退役 | §7.4 | 已有 setup/有限 churn 数据；没有完整冷建链分段、长期抖动或大规模网状拓扑验收 |
| URMA 原语与完整 RPC 的差距 | §6.4 | 原语六条件与波动；缺相同消息与完成语义的纯 Core/适配层性能层，不将残差称为框架开销 |
| 当前交付与未关闭问题 | §3、§7.1、§7.5 | AA 保留缺陷；独立库版本须重新做硬件功能及性能复验 |

## 1. 测量对象与版本身份

这里使用 AA、AB、YZ、L、N 作为**数据集标识**，不是协议版本或建议执行顺序。
性能结论同时绑定二进制、负载和配置；相同 Git checkout 不足以证明已安装 ELF 来自该源码。

| 数据集 | 用途 | 可使用的结论 | 限制 |
|---|---|---|---|
| LOCAL_TCP | 4 vCPU VM loopback：50 闭环、6 开环、7 诊断，另 1 次修复诊断 | 原生框架负载、测量边界及线程/OS 压力 | 不是鲲鹏或 URMA 对照；闭环有 1/1000 应用抽样 |
| F2_AFTER | 较早同制品 16 条件 × 三次 control，独立 app/record | 完整双机负载矩阵、大包编解码与资源代价 | 无后续 SEND gather、选定 timer/turn 等改动；不能与 AA 做补丁单变量比较 |
| SEND_GATHER | 同一 P 制品 gather=1/8 的 C64/K4 三次对照 | 已就绪注册 Part 聚集的端到端收益 | 不是 Cornflakes 的业务字段借用；C1 未实际形成聚集 |
| CAPACITY | X/YZ 制品固定资源 C16/64/256、K4 | 并发增长、吞吐拐点、CPU 成本 | 只有三个并发点，尚未证明设备极限 |
| AA | 首版选定制品；12 次 control | 小包 C64/K4 两种执行位置的吞吐、RTT、CPU、内存 | 没有该制品的新 app 六段或完整 record 符号分账 |
| AB | 同一新制品上派发预算 16/1 对照；15 次 control、2 次 app | 事件循环返回边界对提交、完成观察和尾延迟的影响 | 候选失败，未替换 AA；不能将其阶段数填入 AA RTT |
| YZ | 描述符池改造前制品；C256 工作线程及 C64 事件线程 app/record | 线程交接、flush、用户态/内核热点的位置 | 旧热点比例不能换算 AA、AB 或库化制品的 CPU 时间 |
| L | 较早制品；四负载点 × 四传输 × 三重复 | 小包低并发与中大包的模式差异 | 轮询参数及代码不同，不是当前制品的性能矩阵 |
| N | 较早 TCP 编码池的单次 record 对照 | 缺页下降与复制成本之间的区别 | 有仪表且每臂一次，不是稳定性或最终版本结论 |
| 当前独立库消费 | 本地 static/shared、安装消费者、TCP-only、构建工具回归 | 接口、链接、生命周期和工具路径可运行 | FakeProvider/native ABI shim 不证明真实 DMA 或性能无回退 |

精确二进制 SHA-256：

```text
LOCAL_TCP.server = 2b9d318119c1293794b53dab4686615d5b56fa29f06163be52938e9ef083b419
LOCAL_TCP.client = 3b0fe41187a6ef4ce4e5aa1556c720fe926d64ae2eb557551ffbb3e6601e7a3b
F2_AFTER.server = 381a8cc4d73922432dfd131a8376e64302744034f67dfb492a10b190274dd27f
F2_AFTER.client = 48411eb6ec2fc5c071d8672f689954bfe63b8b426ffb13824994944b12428c7b
SEND_GATHER.server = 644a5255a47f1de2ae51ab6efd2ead64f16c68fadf4726a1938843baa662a1e9
SEND_GATHER.client = 64bf24ed5128dec232a0d3198e34524d2cce423c620019799de3d371de7c3af9
CAPACITY.server = YZ.server
CAPACITY.client = YZ.client
AA.server = 353e45756a82359474f6a63867733a6d53562c3da79bb249b3ba46b8b3331b96
AA.client = 05486757b6d4f3f3cc49d8ee3c20b73cd7448bf33b0f5a2936dffd681360e45f
AB.server = a81ac92245cba813f8d9c5de58ed6555cd422c02af15b92989620a39b90e05a0
AB.client = 47bfa860461046f23119d8932474c94c9ff54d91fdf6220e795ead782c091e9d
YZ.server = 68037ade8026fbb16af971ba73ce701fcbb90851ea192b47fbed0035d9b3ea1e
YZ.client = 40dfffbbd18d21c3aa0b3edad3cb09998b82efd2e04467096d5c69cf39854af2
L.server  = 354ef35236910143432c350b33374f7ee7cd27d195f465d410818d846ef4368d
L.client  = a1ad5cdb5cf864e3b3dda55d9cbdd02ce6b04f908bb666efde9055febea3b04e
N.server  = 99d196e7c26d57d1d1520e985224a0083fba2b8947d06ba98c6e1a3dc65dba95
N.client  = 2e8fe1b2bac1f262939ba39a6b060920ea963e0cc5e2c0c77381666cb841b7e2
```

AA 现场 checkout 是 `167b8c8033781ab501fb8dd63c250a202bc066d6`，AB 是
`f58072cb653bd3ffa0e0b3eae3f16294a87f071e`；这些是采集时工作树信息，**不是独立验证的构建源身份**。
末次观测安装的是 AB，AA 仅保留了备份；选定 AA 不表示已回滚安装，更不表示当前目标机仍保有这些文件。
本地库化验证的独立源库 static/shared 各 10 项、安装消费者各 13 项、TCP-only 9 项、
构建工具 107 项通过；共享组为 shared Core/native 加 static Folly，不应写成验证了 shared Folly。

## 2. 负载模型及性能分母

### 2.1 选定基线的固定条件

| 维度 | AA 条件 | 解释 |
|---|---|---|
| 请求/响应 | 64 B/64 B，`serialize_cpu` 或 `serialize_evb`，`work_iterations=0` | 有真实 Compact/Rocket 编解码及业务字段构造；64 B 不是线上帧长 |
| 负载产生 | 闭环、异步，C=64 为全局在途上限，K=4 持久连接，轮转选择 | 不是 64 个阻塞线程；不含每个 RPC 建链；没有每连接固定 16 的约束 |
| 客户端 | 1 个 EventBase 线程，CPU 集合 0–3，NUMA 节点 0 | 集合约束不等于独占核或逐线程绑定 |
| 服务端 | 1 个 EventBase，配置 3 个 CPU worker，CPU 集合 48–51，NUMA 节点 1 | `serialize_evb` 在事件线程执行；配置的 worker 仍存在 |
| 两端平台 | aarch64；AA/AB 记录内核 `6.6.0-666.0.7.138.oe2403sp3.aarch64+` | 未将所有固件、设备动态状态或环境竞争证明为一致 |
| URMA 模式 | SEND，adaptive/timer，active/min spin=8 µs，`polls_per_turn=1`，turn 时间预算 25 µs | 有界忙轮询与定时继续推进，非专用线程永久自旋 |
| timer | shared timer 开启，idle min/max 均为 10 µs，派发预算 16 | 是实测显式配置，不能等同源码全部默认值 |
| 提交 | gather=8，batch=16，signal_every=16，CQ moderation 使用 provider 默认 | 这些是策略上限，实际批量、CQE 数和硬件 IRQ 需分别统计 |
| 容量 | slot=8192 B，TX/RX/maxParts=1040，maxWrites=512 | 有界资源；失败须显式报告，不能由隐式注册或扩容掩盖 |
| 内存 | 每连接私有 arena；实际 2 MiB HugeTLB，映射 14 MiB/连接 | K4 每端映射 56 MiB；本结果未验收进程池的大规模连接性能 |
| 统计 | warmup=2 s、measure=15 s、drain 上限=5 s；每条件三次交错重复 | 三次中位不是置信区间；不证明长期尾部概率或设备极限 |

基准源代码：[IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、
[服务实现](../../thrift/benchmark/transport_lab/server.cpp)、
[客户端 issue/complete](../../thrift/benchmark/transport_lab/client.cpp)。简化控制流：

```cpp
// 每个客户端 EventBase；启动时将全局 C/K 分配给各 IO 线程。
for (slot : idle_slots) {
  slot.start = monotonic_now();                 // RTT 起点，含随后编码
  client[next_connection++ % K].async_rpc(slot);
}
on_complete(slot) {
  record_status_and_latency(monotonic_now() - slot.start);
  pending.push(slot);
  event_base.runInLoop(refill);                 // 闭环补发也要等待事件循环
}
```

对工作线程方法，响应经过 `CPU worker → server EventBase` 交接；事件线程方法用
`@cpp.ProcessInEbThreadUnsafe` 在 EventBase 内执行同一短 handler。
切换方法同时改变执行调度、上下文管理、IO 竞争和批处理，净差值不是“纯线程切换耗时”。
长计算或阻塞 handler 不能依据本实验直接改到 EventBase。

### 2.2 指标定义

```text
QPS                = measurement_window.success / 15 s
mean_RTT           = mean(end - issue_start) over successful measured cohort
client_CPU_per_RPC = delta(getrusage.user + getrusage.system)
                     / measurement_window.success
WR_per_post        = submitted_WRs / successful_posts  // 同一传输计数窗
owners_per_dispatch = dispatches / first_owner_dispatches
```

| 数据 | 总体/窗口 | 必须保留的限制 |
|---|---|---|
| QPS | 15 s 完成窗口 | 和按发起时间选取的 RTT cohort 在边界上可能不同；CSV 单列 `latency_count` |
| RTT、P99 | 测量 cohort，允许 drain 完成 | P99 是直方图桶上界；失败、超时、取消单列，不以成功 RTT 覆盖 |
| client CPU/RPC | 本机 getrusage 近似业务窗 | 起止读取与业务边界偏移保存在 CSV；不是 CPU 忙时长等于 RTT |
| server CPU | `/proc` 首末采样的生命周期 | 包含预热/排空；没有可靠同业务窗分母，不能套 client 时间计算 server CPU/RPC |
| app 六段 | 同一服务端请求的有序时间戳样本 | 进程内样本 ID，不与 client request ID 或独立 executor 样本直接对应 |
| transport counter | 连接生命周期 | 含预热、排空和控制帧；不能除以业务窗 RPC 声称精确 WR/RPC |
| perf self/children | 单独 record 运行的采样事件权重 | self 与 children 分开；children 含子调用，不能求和 |

闭环中 `平均实际在途 ≈ QPS × mean_RTT` 只在兼容总体和稳态假设下作一致性检查。
C 是上限，补发轮次、边界 cohort 和独立中位使该乘积不必等于 C。
开放环需同时报告计划到达、生成器延迟、在途满导致的丢弃和 `scheduled→complete`，不能沿用闭环指标掩盖过载。

### 2.3 本机 TCP：完整并发模型，而非 URMA 的对照分母

证据 E1/E2。原 63 次运行包含 50 闭环、6 开环、7 独立诊断，测量 cohort 共
25,033,372 次成功 RPC，error/timeout/cancelled=0；客户端开环丢弃单列。另一次 executor
观测修复补测使用不同制品，不混入原表。

| 固定项 | LOCAL_TCP 实际值 |
|---|---|
| 软件 | 基础 fbthrift `ed498f3ec3500706322fe761a69513d72a8e9a70` 加当时补丁；Folly `c517b06a4bfc8ff1fdb0b27557ed0cba560ef3e3`；Clang 19.1.7 |
| 主机 | Debian，内核 `6.12.95+deb13-amd64`，glibc 2.41；x86_64 KVM、4 vCPU、guest 单 NUMA，无逐线程绑核 |
| 干预项 | `/etc/ld.so.preload` 有 `libonion.so`；loopback，1 长连接，client1 IO/server1 IO+1 配置 CPU worker；实际 ResourcePools 为6个，不能称6线程 |
| 闭环 | 五个 case × C=1/4/16/64/256 × 两重复；预热0.5s、测量2s；应用抽样1/1000，故不是完全无仪表 |
| 开环/诊断 | 开环 `echo_cpu/64B`、C上限256，预热1s/测量4s；诊断测量10s、外部工具约8s，分别执行 |

以下每格为 **QPS / P99 µs**。QPS 按总成功数/总测量时长合并，P99 来自合并直方图，
不是两次 P99 的平均值。每条件只有两次短测，不给置信区间。

| case | C1 | C4 | C16 | C64 | C256 |
|---|---:|---:|---:|---:|---:|
| `noop_evb` | 38239.8 / 41.471 | 105668.0 / 54.783 | 177407.5 / 118.783 | 235168.0 / 294.911 | 249471.0 / 991.231 |
| `noop_cpu` | 21354.8 / 71.679 | 71731.8 / 86.015 | 134377.5 / 196.607 | 189888.0 / 434.175 | 208320.0 / 1327.103 |
| `echo_cpu/64B` | 20432.0 / 77.823 | 68443.0 / 93.183 | 127201.0 / 208.895 | 181536.0 / 450.559 | 197528.0 / 1425.407 |
| `echo_cpu/1KiB` | 20161.5 / 78.847 | 64699.0 / 96.255 | 120187.2 / 198.655 | 145691.8 / 548.863 | 217760.2 / 1654.783 |
| `echo_cpu/64KiB` | 11945.8 / 118.783 | 29139.0 / 198.655 | 41123.5 / 589.823 | 46011.5 / 2015.231 | 35946.0 / 9175.039 |

64B 从 C64→256：吞吐仅 +8.81%，P99 变为3.16倍；64KiB 则吞吐下降、P99 变为4.55倍。
后者 C256 两次 IO 线程各用2.49/2.50 CPU秒，观察窗约2.5秒，worker仅0.61/0.60秒：
瓶颈集中于 IO 路径的证据强于“继续加 worker”。loopback 不支持物理网卡带宽饱和结论。
64KiB C64 两次 QPS 为49896.5/42126.5，C256为37153.0/34739.0，保留波动，不以合并值隐藏。

开放环发生器保持绝对计划时间，已到期但无空闲槽的到达在客户端丢弃，未发送给服务端：

```cpp
scheduled(k) = warmup_begin + floor(k * 1'000'000'000 / rate_rps);
if (no_free_slot()) ++dropped_inflight;
else { actual_start = now(); submit_rpc(); }
// 按计划时间选 cohort，同时报告生成器自身迟到及客户端丢弃。
scheduled_latency = completion - scheduled;
generator_lag = actual_start - scheduled;
```

| 计划到达/s | 实测完成/s（两次） | 在途满丢弃/计划数（两次） | 发生器迟到丢弃 | actual→complete P99 µs | scheduled→complete P99 µs |
|---:|---:|---:|---:|---:|---:|
| 138000 | 137761.5 / 137522.8 | 955 / 552000；1914 / 552000 | 0 / 1 | 344.063 / 892.927 | 368.639 / 950.271 |
| 198000 | 193635.5 / 194704.0 | 17463 / 792000；13179 / 792000 | 0 / 1 | 1654.783 / 1474.559 | 1818.623 / 1589.247 |
| 257000 | 246377.0 / 232847.3 | 42355 / 1028000；96618 / 1028000 | 0 / 5 | 1228.799 / 1425.407 | 1327.103 / 1589.247 |

257k 时发生器占约0.998/0.996核，已是测量系统的重要成本；其吞吐又高于闭环C256，
因此闭环197528 QPS不是服务端容量证明。`dropped_inflight`是客户端准入失败，不能记为服务端拒绝。
不同变量的P99不可相减；当前双机AA没有同等开放环数据，不能直接补写其过载行为。

### 2.4 本机组件、CPU 和等待：从原生框架形成可检验假设

本机 `echo_cpu/64B/C16` app 有13911条服务端请求时间戳、13910条processor样本：

| 观察区间 | 均值 µs | P99 µs | 归属 |
|---|---:|---:|---|
| readEnd→processBegin | 9.143 | 23.039 | 收到完整请求后至处理启动，含交接 |
| processBegin→processEnd | 24.927 | 48.127 | worker处理与回复返回IO，非纯handler |
| processEnd→writeBegin | 1.068 | 2.623 | 回复进入写路径 |
| writeBegin→writeEnd | 15.775 | 28.927 | 本地发送完成回调，包括批处理等待 |
| readEnd→writeEnd | 50.913 | 94.207 | 上面四个连续阶段的同请求范围 |
| preRead→postRead | 0.171 | 0.451 | 独立processor解码hook |
| postRead→preWrite | 0.577 | 2.207 | handler、size pass、首缓冲申请等 |
| preWrite→postWrite | 0.131 | 0.303 | 独立编码hook，不含size pass与初始分配 |

processor 样本的读写TID均为实际 `ThriftSrv.N0`；EventBase busy P50/P99=28.159/67.583µs，
idle=1.007/62.463µs。初版executor直方图为空是观测缺陷；独立修复补测取得14034个DefaultAsync
任务，wait均值/P99=6.029/21.759µs，run wall=1.734/6.783µs，drop=0。不能把新任务分布填入旧请求。
[ParallelConcurrencyController](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp)
在任务执行后取RequestPile中的请求，故task≠RPC，executor wait也不覆盖此前的所有RequestPile等待。

| 独立本机诊断 | C16 | C256 | 解释 |
|---|---:|---:|---|
| server perf task-clock（约8s工具窗） | 8338.60ms | 8357.27ms | 多线程CPU累计，不除以另一10s业务成功数 |
| context switches / IPC | 95069 / 1.29 | 14369 / 1.68 | VM PMU与调频口径未验证，不由cycles/time反推真实主频 |
| record 样本 / lost | 1989 / 0 | 1958 / 0 | 短采样，符号份额不是利用率 |
| IO / worker self cycles | 68.26% / 31.48% | 60.60% / 39.19% | 双方都需分析，URMA不自动消除worker交接 |
| kernel / clock / malloc+cfree self | 19.27% / 6.55% / 3.94% | 3.84% / 9.71% / 4.47% | 并发改变批处理及用户/内核占比 |

C16 BPF 中IO线程有154339次epoll_wait、93001次sendmsg、61472次recvfrom；worker有73752次futex、
61336次write。IO/worker的runqueue等待小于2µs比例为99.00%/98.65%，主要见睡眠和通知等待，
不足以认定持续CPU抢占或锁竞争。没有FD/用户栈，不能把全部write归给eventfd。
该app窗口memory PSI无增长、IO PSI some增6724µs、CPU PSI some增95428µs；进程磁盘读写字节增量0，
loopback RX/TX各增306077476B、TCP重传无增长。主机窗口、线程窗口和业务窗口不混算。

这些结果建立了后续URMA分析的控制变量：RPC执行位置、补发发生器、IO批处理、worker回复交接、
对象物化与内核复制均可能限制完整RPC；传输替换只改变其中一部分。

## 3. 当前选定制品：表现与未关闭差距

AA 的每列为三次独立中位。百分比按表内未舍入值计算；完整精度与每次读数见 CSV。

| 执行位置/传输 | QPS | 平均 RTT µs | P99 µs | client CPU µs/RPC |
|---|---:|---:|---:|---:|
| 工作线程 / TCP | 167400 | 351.658 | 434.175 | 1.997166 |
| 工作线程 / URMA | 181309 | 311.124 | 397.311 | 3.146551 |
| 事件线程 / TCP | 345018 | 171.727 | 274.431 | 2.251291 |
| 事件线程 / URMA | 266320 | 202.223 | 307.199 | 2.687793 |

| URMA 相对同方法 TCP | QPS | 平均 RTT | P99 | client CPU/RPC |
|---|---:|---:|---:|---:|
| 工作线程 | +8.31% | −11.53% | −8.49% | **+57.55%** |
| 事件线程 | **−22.81%** | **+17.76%** | **+11.94%** | **+19.39%** |

事件线程单位 CPU 分量约为 TCP user/system=1.608/0.643 µs，URMA=2.212/0.458 µs。
因此剩余额外成本主要表现于用户态；继续减少 timer 系统调用不能单独解释或关闭差距。
这些是各自满速闭环的 client 成本，不是同吞吐双端总成本；不能由吞吐优于 TCP 推导 URMA 更节省 CPU。

### 3.1 已验证的内存收敛

| 方法/端 | 改造前 URMA RSS MiB | AA URMA RSS MiB | AA TCP RSS MiB |
|---|---:|---:|---:|
| 工作线程/client | 285.95 | 27.45 | 10.49 |
| 工作线程/server | 385.59 | 128.85 | 110.61 |
| 事件线程/client | 286.18 | 29.98 | 10.48 |
| 事件线程/server | 301.43 | 43.90 | 28.68 |

这些是进程采样峰值的三次中位，非准确峰值物理内存。每端约 256 MiB 的下降来自去除
`maxWrites × maxParts` 描述符矩阵；不是缩减 TX/RX 容量或注册 arena。
当前库仍保持总 Part 池和有界 staging 链，见
[Core.h](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.h)、
[FollyTransport.cpp](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp)。

```cpp
// 说明容量关系；实际类型和回收顺序以源代码为准。
Part part_storage[tx_slots];        // 每连接 TX 租约额度先形成硬上限
Operation operations[max_writes]; // 保存区间/状态，不再各有 max_parts 数组
LeaseNode staging[tx_slots];       // 支持重入，不共享会被内层覆盖的临时 scratch
```

RSS、HugeTLB 映射、锁页/注册范围和 provider 资源分账，不能把 RSS 与 HugeTLB 简单相加。
AA client 业务窗 minor fault 仅 2–3、major=0；不支持把这一场景稳态差距归因于缺页，
也不证明整个 RPC 没有对象分配、编码写入或缓存代价。

## 4. 处理流程、线程与时延拆解

### 4.1 返回事件循环是可测的性能边界

```mermaid
sequenceDiagram
    participant CI as Client EventBase
    participant SI as Server EventBase
    participant W as CPU worker
    participant U as URMA provider / device
    CI->>CI: issue → Compact encode → registered TX IOBuf
    CI->>U: writeChain → post（非阻塞提交）
    U-->>SI: CQE 被 poll 观察 → RX lease → Rocket parse
    alt serialize_cpu
      SI-->>W: 请求入工作队列
      W->>W: decode / handler / response encode
      W-->>SI: replyReady → reply queue
    else serialize_evb
      SI->>SI: decode / handler / response encode
    end
    SI->>SI: enqueueWrite：writeBegin
    Note over SI: 当前 owner、Core 和 timer 回调先返回；flush 才能执行
    SI->>SI: flushWrites：writeSubmitted
    SI->>U: writeChain → post
    U-->>SI: CQE观察 / lease安全 → writeEnd
    U-->>CI: RX → decode → complete → 下一轮补发
```

源码对应：
[RocketServerConnection::flushWrites/writeSuccess](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、
[HandlerCallbackBase::sendReply](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[ServerStageProfile](../../thrift/benchmark/transport_lab/ServerStageProfile.h)、
[库 FollyTransport::drive 与 SharedPollTimer](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp)。

| 输入 → 处理 → 输出（IPO） | 执行者 | 时间/资源边界 |
|---|---|---|
| 应用参数 → 编码到注册 TX IOBuf → 有序字节链 | client EventBase / server worker 或 EventBase | 编码是 CPU 写入；消除 staging 不等于消除编码 |
| 字节链 → 验证租约/容量、构造并提交 WR → 在途操作 | owner EventBase、Core/provider | 接受提交不代表 DMA 完成；资源不足返回明确失败 |
| CQE → 记账、回收、RX 数据交付 → Rocket 请求或完成回调 | owner EventBase | CQE 已产生与软件观察是两件事；一次 progress 可处理多个 RPC |
| 完整请求 → worker/内联处理、编码 → 回复队列/WriteBatcher | worker 或 EventBase | `replyReady→processEnd` 可包含跨线程交接；不是 handler CPU |
| 已排队回复 → loop callback flush → write callback | server EventBase | `writeBegin→writeSubmitted` 包含等待本轮回调返回；后段包含完成语义 |

### 4.2 服务端六段的意义

```text
readEnd -> processBegin -> replyReady -> processEnd
        -> writeBegin -> writeSubmitted -> writeEnd
```

`replyReady` 在响应 payload 编码后、交给 IO 前记录；`writeSubmitted` 在 `flushWrites`
调用 `transport.writeChain` 前记录，**不是设备已接受 WR 的时间戳**。
TCP 的写完成通常对应全部数据被内核接受，URMA SEND 的完成包含 CQ 观察和源租约寿命。
两者的 `writeSubmitted→writeEnd` 不等价于同一层的网络延迟。

YZ 旧制品工作线程、C256/K4、64 B 的独立 app 运行，TCP/URMA 有效同请求样本分别 3765/3456：

| 连续区间均值 µs | TCP | URMA | 解释 |
|---|---:|---:|---|
| readEnd→processBegin | 2.957 | 2.930 | 请求交付后处理入口 |
| processBegin→replyReady | 1.076 | 1.284 | 处理/编码范围，不是单独 handler |
| replyReady→processEnd | **275.200** | **345.931** | worker 回复交接及 IO 消费 |
| processEnd→writeBegin | 0.701 | 0.681 | 到发送排队观察点 |
| writeBegin→writeSubmitted | **177.254** | **186.535** | flush 前的调度与聚集 |
| writeSubmitted→writeEnd | 10.065 | 61.705 | transport 完成观察范围 |
| 本地六段合计 | 467.252 | 599.065 | 由未舍入值计算 |

独立 executor 采样 wait 仅 0.879/0.738 µs、run 1.861/2.114 µs；它不能解释为上述请求的再次分解，
但足以否定“数百微秒全部在 worker 入队等待”的简单解释。回复队列和 flush 是不同边界。

同一旧制品 C64/K4 **事件线程** app，TCP/URMA 有效样本 5529/4187：

| 区间均值 µs | TCP | URMA |
|---|---:|---:|
| replyReady→processEnd | 0.0482 | 0.0530 |
| writeBegin→writeSubmitted | 39.9378 | 61.7134 |
| writeSubmitted→writeEnd | 4.3226 | 15.5072 |
| 全部六段合计 | 46.3138 | 79.4759 |

移除 worker 交接后，长区间仍在 flush 前和完成观察阶段。`polls_per_turn=1` 只限制外层
progress 调用次数，不限制内层 CQE 数或解析 RPC 数；turn 时间预算在整次 progress 后检查，
也不是可抢占的硬时限。缩小单个批参数是否有效，必须先确认实际命中及返回点。

### 4.3 已做因果对照：派发预算不应单看均值

AB 在同一新制品上只改变 server shared timer 每次 callback 推进 owner 上限 16→1，client 保持 16。
原实际每个非空 callback 约推进 2.349–2.433 个 owner；候选实际为 1，修改确实命中。

```cpp
for (unsigned n = 0; n < dispatch_limit && owner_due(cutoff); ++n) {
  owner.drive();  // progress → RX → parse → handler → enqueueWrite，均可同步发生
}
// 返回 EventBase 后，已有 WriteBatcher loop callback 才有机会执行。
// 未处理的到期 owner 沿 next-turn 路径继续；不会中断一个 owner 内部工作。
```

| AB control 三次中位 | 预算 16 | 预算 1 | 变化 |
|---|---:|---:|---:|
| QPS | 269982.333 | 314264.800 | +16.40% |
| 平均 RTT µs | 199.340 | 177.134 | −11.14% |
| P99 µs | 311.295 | 380.927 | **+22.37%** |
| client CPU µs/RPC | 2.669155 | 2.633855 | −1.32% |
| max RTT ms | 0.399491 | 0.498431 | +24.77% |

事先门槛为 QPS 至少 +5%、平均 RTT 至少 −5%、CPU/RPC 回退不超过 3%、P99 回退不超过 5%，
且配对方向一致。三次 P99 分别回退 22.37%、25.33%、22.37%，因此**拒绝预算 1，保留默认 16**。
AB TCP 事件线程的一次 QPS 为 227043，另两次为 341688/343315；低值完整保留在 CSV，未据此放大候选收益。

独立 app 每臂一次，预算 16/1 的同请求有效样本为 4369/5195：

| 服务端连续区间均值 µs | 预算 16 | 预算 1 |
|---|---:|---:|
| readEnd→processBegin | 1.166 | 1.181 |
| processBegin→replyReady | 0.517 | 0.519 |
| replyReady→processEnd | 0.052 | 0.054 |
| processEnd→writeBegin | 0.599 | 0.595 |
| writeBegin→writeSubmitted | **56.544** | **37.947** |
| writeSubmitted→writeEnd | **19.713** | **29.989** |
| 六段合计 | 78.591 | 70.286 |

前四段近似不变，提交前减少 18.597 µs，提交后增加 10.276 µs。
更早返回改善提交机会，同时改变聚集、完成观察和尾部；不能命名为“网络慢了 10 µs”。
该 app 候选的 max 6.633960 ms（对照 0.402050 ms）也不能省略；仅一次，不能估计长期概率。

**算术限制：** 同请求、相同有效样本集的连续六段均值可加；各段 P99 不可加。
独立列中位数不必相加等于总量。两台机器单调时钟不可直接相减。
不能用 control RTT 减独立 app 均值制造“网络残差”，也不能把 executor/processor 独立样本叠加进六段。

### 4.4 大包路径：序列化写入与本地传输完成是两类成本

F2_AFTER 的2MiB/C1/K1独立app，单位µs；这里补齐旧汇报的大包组件分析。
这组数据与§6.1相同制品，但app与control独立运行；processor、executor、client仍是不同总体。

| 均值/样本 | TCP | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| client完整RTT | 5374.681 | 1427.901 | 732.631 | 730.230 |
| processor解码 | 458.430 | 151.049 | 127.204 | 128.993 |
| processor中间段 | 501.215 | 75.229 | 73.597 | 71.480 |
| processor编码hook | 532.993 | 101.622 | 101.460 | 98.147 |
| executor wait | 6.904 | 4.777 | 4.120 | 4.104 |
| executor run wall | 1523.354 | 425.390 | 311.117 | 306.048 |
| server writeBegin→writeEnd | 516.775 | 133.437 | 135.790 | 382.700 |
| processor样本数 | 31 | 115 | 231 | 231 |

WRITE/READ约0.73ms的RTT仍含普通string物化、handler生成输出和编码写入。
READ的server写完成约383µs、WRITE约136µs，而client RTT接近，原因之一是本地完成语义不同：
READ必须保持源租约至对端ACK。不能将该差额加到客户端RTT，或将RPC RTT减原语时间称为编解码成本。
实现位置为[生成处理器](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h)、
[StageProfile](../../thrift/benchmark/transport_lab/StageProfile.h)和库Core的bulk完成/ACK路径。

单独的64KiB双机全景app（E3，与F2不同制品）进一步表明：TCP/SEND/WRITE/READ的
processor解码均值为2.00/4.42/3.51/3.38µs、编码为4.26/1.44/1.21/1.29µs，
但完整RTT为296.83/145.58/67.43/62.19µs。应用hook不足以解释全部差距，必须继续观察
分片、CQ推进、提交前排队与客户端完成。不能仅根据编码hook变短宣布“零拷贝贡献了整个收益”。

## 5. OS 与组件压力：证据及可推导范围

### 5.1 CPU 与采样调用关系

YZ C64 事件线程的四端 record 共 17961 样本，均解码有效。表内为各端原始 self 事件权重：

| client self 分组 | TCP | URMA |
|---|---:|---:|
| kernel DSO | 28.19% | 15.50% |
| `urmalab` 字面符号 | — | 10.44% |
| SDK DSO 合计 | — | 4.12% |
| `timerfd` 字面符号 | — | 2.81% |
| `malloc` | 4.25% | 2.96% |

URMA server 中 `urmalab`=8.26%、SDK=3.03%、timerfd=1.57%、RequestContext=7.81%。
`CPUThreadPool/ThrottledLifoSem` 字面权重为 0，与事件线程方法绕过业务 worker 一致。
URMA client 匿名地址权重仍为 24.37%，不能自动命名为 `malloc`、`memcpy` 或时钟读取。

`drive` 的 children=72.90%、`progressWithCompletions` children=72.21%，对应 self 仅 0.37%/0.31%；
这些父函数同步调用 Rocket 解析、handler、编码，所以不能宣布“URMA 自身占 72% CPU”。
TCP `processNormalRead` children=71.76% 同理。WriteBatcher self 仅 0.04%/0.21%，
不否定数十微秒 flush 前等待：**排队墙钟时间不会成为该函数的 self CPU**。

YZ C256 工作线程 record 的事件为 `cycles:P`，请求 499 Hz/10 s，四端共 29841 样本，原表 lost=0，
解码 1.36–2.17 s。URMA client kernel=21.78%、timerfd=5.46%、urmalab=8.58%、SDK=2.40%；
TCP kernel=8.69%。URMA client 主 IO 线程占本端 self 99.72%，TCP 99.93%。
其 client total/system CPU 为 3.128625/0.947351 µs/RPC，TCP 为 1.862970/0.171041；
自愿切换 1136432 对 13962 次。该场景确有系统调用和唤醒压力，**不能搬到 C64 事件线程解释全部成本**。

有限 caller 样本还确认 `timerfd_settime ← SharedPollTimer::continueOrArm` 242 次、
`malloc ← operator new` 222 次、`malloc ← IOBuf::cloneOneImpl` 8 次；476 空栈保留为缺口。
调用边 inclusive，不能求和或据部分栈重新归一化出完整成本。

### 5.2 调度、提交与 CQ

AB 预算 16→1 的附加计数将“唤醒更少”与“代价更低”区分开：

| 指标 | 预算 16→1 | 意义/限制 |
|---|---|---|
| client user/system µs/RPC | 2.201919→2.326968 / 0.467236→0.316630 | user +5.68%，system −32.23%；独立中位，不相加重建 total |
| client 平均用核 | 约 0.723→0.829 | 吞吐增加时总 CPU 上升，与单位成本略降可以同时成立 |
| timer settime/read 生命周期计数中位 | server 597755→298838；client 711526→389057 | 调用/唤醒减少，不等于相同比例 CPU 节省 |
| client 实际 WR/post | 约 1.390→1.219 | 每次提交聚集量下降；server 该比值基本不变 |
| client Part/write | 约 8.423→6.370 | 提交与完成次数随聚集变化；不等于每 RPC Part 数 |
| client post/CQE、WR 总量 | 约 +53.59%、+34.85% | 同生命周期统计；与用户态工作增加相符，非尾延迟唯一因果证明 |
| client 自愿/非自愿切换中位 | 588606→294678 / 10→16 | 次数不能换算等待时长或证明 runqueue 饱和 |

当前是 EventBase 包装 URMA CQ 的推进，不是把 CQ fd 当普通 socket 的可读/可写语义。
CQ 通知、CQE 和 timerfd 是不同对象；event 模式须按 provider 约定 wait/ack、arm 后重查。
busy/adaptive 减少 CQ fd 订阅也不证明设备没有硬件中断。未测 IRQ、runqueue、内存带宽时不能给出相关饱和结论。

### 5.3 内存、复制、网络与 IO

| 子系统 | 已知事实 | 分析边界 |
|---|---|---|
| 注册内存 | 预分配、预触页、注册；TX/RX 租约有界；AA 描述符 RSS 已下降 | `copiedTxBytes/copiedRxBytes=0` 仅覆盖适配器；普通对象反序列化仍可分配/复制 |
| CPU cache/NUMA | 放置和页型已记录，实际 HugeTLB 单列 | 没有同版内存带宽或 cache-miss 因果对照，不能宣布 NUMA/大页就是收益来源 |
| CQ/post | 批量 post、选择性 CQE、同写 gather 已实现 | 配置16不等于实际16；post/CQE不能代替 IRQ，平均 CPU 不到一核不排除串行 callback 限制 |
| 网络/设备 | 两端业务与传输校验有效；SEND/WRITE/READ 有功能及历史性能证据 | 静态最大 SGE/消息长度不是已测带宽或 IOPS 极限；SDK 原语和 RPC 完成语义不同 |
| 磁盘/块 IO | `work=0`，业务无持久化 | perf.data/日志写盘属于仪表；不能将本负载称为存储系统负载 |
| 关闭/回收 | 连接关闭后仍等待设备安全与最后引用，再后台退役 | 不在稳态 RTT 内；短连接须单独衡量建立、排空、退役与容量恢复 |

PMU、BPF、perf-stat 的历史采集已帮助定位路径，但没有与当前安装制品匹配的完整 PMU/IRQ/两端业务窗数据。
本报告不输出当前 IPC、缓存未命中成本、设备占用率或精确纯 off-CPU 分账，避免把不同版本和窗口拼接成系统总账。

### 5.4 全景采集已有覆盖及系统层结论

全景是发现问题的依据，不应因最终只选小包而省略。早期78条件包含control/app/perf-stat各一次，
共234个不同run；936条PMU计数（78×2端×6事件）均返回数值、running=100%。后续修复制品的
78个record双端共156次decode有效，BPF syscalls/offcpu双端共312份parsed输出。
它们是覆盖证明，**不是312个独立性能重复，也不证明符号/硬件归属全部完成**。（E3/E4）

| 子系统/采样 | 已观察的数值与流程 | 能支持的判断 | 不能扩大的结论 |
|---|---|---|---|
| 通知路径 | 旧SEND64KiB adaptive server软件CQ event=303163，arm=0；BPF已打印epoll_pwait约272.9万、ioctl约269.7万 | 原实现busy/adaptive+timer仍订阅CQ fd；不必要wait/ACK进入内核，是实际实现问题，现已按策略订阅 | 软件event/arm=0不能推出设备IRQ=0 |
| 修复后热点 | 64KiB SEND server/client `Core::progress` self=4.39%/7.59%，`bondp_poll_jfc`=3.48%/4.44%；TCP `__arch_copy_to_user`=16.88%/34.12% | 控制通知成本后，工作转向软件CQ/Part/对象及TCP内核复制 | Top项不是全量exclusive分账，未解析libc地址不命名为memcpy |
| 小包K4 | F2 SEND server/client生命周期平均0.619/0.308核；每次请求timer约74/89µs，醒来还迟到约19–21/14µs | CPU未全满也可能被退避和EventBase返回机会限制 | 平均低CPU不排除单线程或局部串行瓶颈；timer累计可重叠，不加到RTT |
| 设备IRQ | E5有效主机表中64KiB SEND的CEQ IRQ中位server/client=825952/753378；WRITE=2925966/2832580；READ=2941144/2839086 | 应用CQ event=0时仍有真实设备中断活动 | 约18.5–18.8s主机窗、无JFC→CEQ路由，不能独占归给本RPC或判断moderation失效 |
| 网络softirq | 同批64KiB TCP server/client主机softirq CPU中位17.55/11.79s；三URMA模式server0.39–0.44s/client0.21–0.23s | 只统计benchmark进程会漏掉TCP网络栈成本 | 主机共享且窗口不同，不能直接加到client CPU/RPC形成精确双端成本 |
| 大包内存 | 同批2MiB TCP server minor fault中位4751406、system CPU8.50s；三URMA约4500–5300 minor；无major fault | 分配/触页/内核复制值得单独优化，注册复用有实际路径差异 | minor不是磁盘缺页；缺页下降不能自动推出净CPU收益，见§6.2 |
| 注册空间 | 同批2MiB SEND每端HugeTLB70MiB、WRITE/READ130MiB；普通RSS约27–46MiB级 | 大包直传的资源成本必须与速度一起披露 | 不能把不同时点RSS/PSS/HugeTLB相加，不能外推AA池容量 |
| 调度/环境 | 某64KiB SEND轮server IO累计runqueue等待1.177/1.705s，另一个重复仅0.831ms | 明确存在受调度干扰运行，必须保留并标记 | 不能删慢样本制造参数收益，也不能给未测背景进程命名 |
| 内存压力与磁盘 | 干净对照无swap/reclaim、业务read_bytes=0、write_bytes≤32KiB；历史PSI字段not_found | 未见业务磁盘主瓶颈；需区分工具写盘 | PSI缺失不等于0压力；曾有MemAvailable=0但MemFree很大，应保留异常，不解释成耗尽 |

另一次首轮双机64KiB/C4/K1独立perf-stat保留了实际PMU值（E18），可用于理解CPU/调度/缺页压力，
不能套用为当前AA的单位成本：

| 模式 / 端点 | task-clock CPU秒 | IPC | context switches | page-faults |
|---|---:|---:|---:|---:|
| TCP server | 9.22071 | 1.129 | 313157 | 130921 |
| TCP client | 6.46518 | 1.508 | 233444 | 562072 |
| SEND server | 8.42304 | 1.713 | 178984 | 3743 |
| SEND client | 6.79175 | 1.838 | 83734 | 2 |
| WRITE_IMM server | 13.98586 | 1.789 | 358203 | 9612 |
| WRITE_IMM client | 9.94648 | 2.039 | 14600 | 3 |

六个事件均数值有效、运行比例100%；外部工具请求10s，业务测量15s，READ计数当时未返回，
故不计算cycles/RPC，也不补READ为0。SEND的IPC高于TCP但吞吐仍较低，说明IPC、context switch
和page-fault次数分别描述局部机制，不能单独决定RPC效率。该早期制品未展开二进制身份，
只作为历史定位证据，不能与F2/AA按相同版本混组。

早期156个客户端BPF端点因工具未安装而not_started，不能并入后续312份有效结果；修复runner后
请求的采集失败会单列诊断失败。record曾受addr2line内联展开拖慢，300s预算耗尽；之后summary/no-inline
的0.896–1.158s解码解决了读取时长问题，没有自动解决匿名符号、调用栈质量或阶段关联问题。
这些采集缺陷已经形成有效性门禁；后续只对新制品的具体差异采样，不需要重复整个全景。

## 6. 双机负载、容量与原语：完整性能范围

### 6.1 双机同制品完整矩阵：保留收益和退化

F2_AFTER 是原双机汇报的完整比较母集：`serialize_cpu`、client1 IO/server1 IO+3CPU，
四类payload/C/K × TCP/SEND/WRITE/READ × 三次；2s预热、15s测量，adaptive/timer、
turn8、batch/signal16，未启用后续同写gather8。每列为逐run中位，所有运行正常完成；
参数与制品身份见§1，48个读数完整保存在新增CSV。下表字节是单方向业务payload，非线上字节。

| payload B / C / K | 模式 | QPS | 平均 RTT µs | P99 µs | client CPU µs/RPC |
|---|---|---:|---:|---:|---:|
| 64 / 1 / 1 | TCP | 17512.0 | 56.734 | 63.487 | 7.240 |
| 64 / 1 / 1 | SEND | 47712.2 | 19.712 | 22.015 | 20.843 |
| 64 / 1 / 1 | WRITE_IMM | 37396.7 | 24.786 | 34.815 | 22.518 |
| 64 / 1 / 1 | READ | 38154.7 | 24.320 | 31.487 | 26.043 |
| 64 / 64 / 4 | TCP | 168594.0 | 348.709 | 434.175 | 2.039 |
| 64 / 64 / 4 | SEND | 75406.0 | 792.019 | 1081.343 | 5.062 |
| 64 / 64 / 4 | WRITE_IMM | 120232.2 | 467.128 | 712.703 | 7.121 |
| 64 / 64 / 4 | READ | 107993.5 | 528.971 | 770.047 | 6.795 |
| 65536 / 4 / 1 | TCP | 13967.7 | 283.279 | 372.735 | 44.541 |
| 65536 / 4 / 1 | SEND | 26772.2 | 137.675 | 176.127 | 25.072 |
| 65536 / 4 / 1 | WRITE_IMM | 52488.3 | 64.250 | 77.823 | 18.117 |
| 65536 / 4 / 1 | READ | 58222.0 | 61.384 | 76.799 | 16.750 |
| 2097152 / 1 / 1 | TCP | 185.8 | 5380.129 | 5636.095 | 1368.325 |
| 2097152 / 1 / 1 | SEND | 683.0 | 1418.459 | 1785.855 | 528.288 |
| 2097152 / 1 / 1 | WRITE_IMM | 1359.1 | 733.596 | 1032.191 | 340.077 |
| 2097152 / 1 / 1 | READ | 1353.9 | 736.443 | 827.391 | 364.336 |

这张表同时解释三类不同现象：

```text
64 B、C1：SEND避免bulk控制交互；低RTT伴随主动轮询CPU成本。
64 B、C64/K4：当时三个URMA模式都低于TCP；最优WRITE也低28.69%，
             RTT高33.96%、P99高64.15%，不能从优势场景摘要中删除。
64 KiB/2 MiB：WRITE/READ减少SEND逐片处理；普通对象编解码仍存在。
```

原10月24日比较汇报按每工作点最高QPS选模式，旧integration汇报选出的三类优势场景不能代替这16条件。
以2MiB为例WRITE/READ QPS只差约0.38%，重复范围重叠；READ的P99为827.391µs，
WRITE为1032.191µs，因此“吞吐最高模式”与“尾时延最好模式”不是同一选型规则。
F2组合改动相对自身before使SEND四点QPS约+3.29%–3.56%，但WRITE/C1为−2.18%；
顺序before/after、TCP也有漂移，没有单项消融，不能把总差异全部归因给一个补丁。（E6/E7）

### 6.2 后续制品的低并发、大包和 TCP 内存对照

以下为 **L 较早制品** 的三次中位，不属于 AA 或当前独立库制品。
同为工作线程方法、client1 IO/server1 IO+3 CPU、2/15/5 s；URMA adaptive/timer active=50 µs、
min=8 µs、turn 最多8次/25 µs、idle=10 µs–1 ms，未显式启用 shared timer。
实际 2 MiB HugeTLB；表中配置组合并非只改变“TCP/URMA”一个底层参数。

| payload / C / K | 模式 | QPS | 平均 RTT µs | client CPU µs/RPC |
|---|---|---:|---:|---:|
| 64 B / 1 / 1 | TCP | 17591.9 | 56.491 | 7.117 |
| 同上 | SEND | 47633.3 | 19.722 | 20.901 |
| 同上 | WRITE_IMM | 37853.7 | 24.444 | 22.587 |
| 同上 | READ | 38320.3 | 24.181 | 25.984 |
| 64 KiB / 4 / 1 | TCP | 13953.2 | 283.499 | 44.174 |
| 同上 | SEND | 26936.9 | 136.984 | 24.899 |
| 同上 | WRITE_IMM | 52682.3 | 64.392 | 18.137 |
| 同上 | READ | 59097.2 | 60.173 | 16.409 |
| 2 MiB / 1 / 1 | TCP | 185.47 | 5391.713 | 1372.128 |
| 同上 | SEND | 681.07 | 1422.936 | 529.627 |
| 同上 | WRITE_IMM | 1364.47 | 730.606 | 345.205 |
| 同上 | READ | 1345.07 | 741.325 | 365.281 |

C1 SEND 的平均 RTT 显著下降，但 CPU/RPC 为 TCP 的约 2.94 倍、client 接近一个核。
不存在更多就绪操作时，增加 batch 上限不会自然形成批量；等待凑批反而改变低负载时延。
2 MiB 的 WRITE/READ 吞吐约 TCP 的 7.36/7.25 倍，CPU/RPC 下降约 75%/73%；
但 WRITE/READ 的 P99 桶约 1024/827 µs，不宜按均值选全局模式。
当前模式建链时固定，未实现按消息大小自动切换；READ 的 offer/ACK 与源寿命、WRITE 的目标窗口/信用仍须计入。

TCP 64 KiB 的 minor fault 为 766636、819304、823272/业务窗，约 3.66–4.05 次/RPC，
system CPU 为 35.21–42.25 µs/RPC；其他已打印负载通常仅 1–3 次 minor、major=0。
minor fault 不是磁盘 IO，也不能据数量指定某一个 allocator/IOBuf 为唯一原因。

N 的 TCP 编码池单次 record 对照采用 `cycles:P`、99 Hz/10 s、DWARF 8192 B 栈采样；
它把 minor fault 从 806022 降到 1262，QPS 却为
13956.600→13817.867，CPU/RPC 45.623→47.030 µs，未显示业务收益。
同次 client `__arch_copy_to_user` self 34.69%→27.38%、`__arch_copy_from_user_opt` 4.44%→3.87%；
server 两种 copy self 合计 23.85%→22.65%。这定位了内核复制路径，但不能将通用 copy 的全部成本独占归给某个调用者。
**机制计数改善不自动转化为端到端收益**；TCP TX 池仍为显式实验开关，不因缺页减少而扩大默认池。

### 6.3 固定资源的并发容量曲线

CAPACITY/X与YZ相同二进制：64B、`serialize_cpu`、K4，C16/64/256，每臂三次交错。
预注册预算始终按C256保留：slot8192、TX/RX/maxParts1040、maxWrites512；
URMA采用gather8、shared fixed10µs、active8µs、turn1。因而并发增加没有同时扩大资源池。

| C | TCP / URMA QPS | TCP / URMA平均RTT µs | TCP / URMA client CPU µs/RPC | URMA相对TCP QPS / CPU |
|---:|---:|---:|---:|---:|
| 16 | 117265 / 126090 | 129.19 / 110.57 | 2.855 / 4.283 | +7.53% / +50.00% |
| 64 | 166230 / 181547 | 353.68 / 308.82 | 2.084 / 3.130 | +9.21% / +50.17% |
| 256 | 211854 / 206693 | 1095.33 / 1105.82 | 1.864 / 2.994 | −2.44% / +60.68% |

C64→256的URMA吞吐只增加约13.85%，RTT约3.58倍；QPS优势在C256消失，CPU附加成本仍存在。
这支持优先检查IO owner、回复交接、实际flush与CQ观察，而不是“增加并发自然得到线性扩展”。
三个点不足以确定极限；若没有SLO、双端CPU预算和同吞吐对照，不能定义一个单一设备最大QPS。
这里描述符矩阵尚未优化，随后AA减少约256MiB/端；不能把此容量曲线当作AA已经复测。（E8）

### 6.4 URMA 原语：可用参考与尚缺的一层

目标 `urma_perftest` 双端SHA256均为
`3bafd1548899a3e9fc2d8d5de85ef131945811bac3f8f072bc2e7558a8f67724`。
六条件各三次，共18进程对完成，表内保留工具原单位和client三次范围。
latency使用1在途/10000次，SEND带宽depth64、post/RX list16、CQ moderation16，
大块READ/WRITE depth16，inline0；order使用工具默认，不能写成已验证RPC Native设置的放置/完成顺序（`place_order=2`、`comp_order=1`）。（E9）

| 原语条件 | 主指标中位 | 三次范围 | 其他观察 |
|---|---:|---:|---|
| SEND64B latency | t_avg 1.80µs | 1.79–1.80µs | P99均1.94µs；max7.42–12.87µs |
| READ64KiB latency | t_avg 3.67µs | 3.56–3.67µs | P99中位3.89µs |
| WRITE64KiB latency | t_avg 2.87µs | 2.87–2.91µs | P99中位3.05µs；一次max49.84µs |
| SEND64B bandwidth | 3.244699Mpps | **0.698149–7.475691Mpps** | 最大/最小10.71倍，尚未解释 |
| READ2MiB bandwidth | 78737.68 MB/sec | 78384.53–78777.48 | 工具原始列名 |
| WRITE2MiB bandwidth | 76112.12 MB/sec | 75839.49–76368.94 | 工具原始列名 |

参考UMDK `adcf6e5c624a633aeff9df423c3458c822a55e28` 的
[`print_lat_report`](https://gitcode.com/openeuler/umdk/blob/adcf6e5c624a633aeff9df423c3458c822a55e28/src/urma/tools/urma_perftest/perftest_run_test.c#L646)
对SEND/WRITE除以2、READ除以1，并裁剪极端值；因此原表max也不能直接称绝对最大延迟。目标工具与参考源码
完全同版尚未证明，故不将三者统称RPC RTT。带宽列有二进制换算语义，保留原标签，
不擅自换成物理链路Gbps。SEND慢/快轮双方结果接近，不能仅以解析错误解释10.71倍波动，
也不能取最高值作SG优化收益分母。此前显式order3失败、默认order成功的对照仍保留边界，
不能认为原语成功就已证明所有排序参数有效。

```text
已测：URMA原语 -> [待建立：相同消息/完成语义的纯Core及Folly适配层bench] -> 完整RPC
          不同CPU预算、报文/ACK、批量、窗口和计时语义，不允许直接相减。
```

可优先补中间层固定字节、WR/Part、post/CQE、lease寿命及CPU的微基准，用于解释
后续应用适配或字段SG；它尚未交付硬件性能数据，不以功能consumer替代。

## 7. 瓶颈、优化决策与定向验证

### 7.1 已落实、拒绝和保留问题

| 项目 | 当前工程处理 | 收益/未采用原因 |
|---|---|---|
| `retainedWriteBytes` 重复扫描 | 精确增量计数，保留租约寿命 | 已实现；不再以旧热点百分比代表当前代价 |
| 空提交扫描、临时 scratch | 游标、常驻 scratch、有界描述符 | 已实现；减少无效工作，不保证全部负载的净收益 |
| 描述符矩阵 | TX 总 Part 池、staging 链 | AA 每端 RSS 约降 256 MiB，容量保持；已完成目标机对照验证 |
| SEND 同写 gather | 合并已就绪注册 Part，不跨写等待凑批 | AA 显式8；不是任意业务对象 scatter-gather，不能扩大零拷贝承诺 |
| worker 交接 | 已有事件线程方法适合本短 handler | 业务换执行位置是负载约定改变；不能全局把长业务迁到 IO |
| shared timer 派发16→1 | 保留显式选项，默认16 | 机制命中但 P99 连续回退，拒绝为本版推荐策略 |
| timer/通知减少 | 已按模式限制订阅、有界 wait/ACK、next-turn继续 | 仍须保持不漏唤醒、IO公平性、关闭与退役；不能删除安全路径换表面低计数 |
| 当前 C64 事件线程差距 | 作为已知缺陷交付 | 已定位提交与完成周围、用户态额外工作；尚未精确分账，不能声称不可优化 |
| C1、大包、短连接、连接规模、同吞吐双端成本 | 明确为当前制品未覆盖范围 | 不以历史数据替代，不追加为已完成首版的前置条件 |

### 7.2 批量 post、选择性 CQE 与 SG：三种不同的减少工作方式

与设计中的发送流程对应，测量应至少区分：

```text
编码IOBuf链 → Rocket写合并 → Part[] → 同写gather → SEND WR[] → batch post
                  │          │            │              │
            Part/write    WR/Part      WR/post       TX CQE/WR
                                                   ↓
                      poll CQE → 完成组记账 → 队首完整Operation释放Lease → write callback
```

在E5的已启用batch16/signal16、尚无多Part gather制品中，三重复的实际计数比为：

| 负载 | client / server WR每post | client / server TX CQE每WR | 解释 |
|---|---:|---:|---|
| SEND64B/C1/K1 | 1.000 / 1.000 | 1.000 / 1.000 | 没有更多就绪请求，批尾必须完成 |
| SEND64B/C64/K4 | 15.474 / 14.425 | .0646 / .0693 | post批量与选择性完成均真实生效 |
| SEND64KiB/C4/K1 | 13.600 / 11.655 | .0735 / .0858 | 批量减少post/CQE，但不消除逐片WR/RX工作 |
| SEND2MiB/C1/K1 | 15.636 / 15.636 | .0640 / .0640 | 每transport write仍约516个数据WR |
| WRITE2MiB/C1/K1 | 1.000 / 1.000 | 1.000 / 1.000 | 每write约1数据WR，控制WR约占总WR的1/2 |
| READ2MiB/C1/K1 | 1.000 / 1.000 | 1.000 / 1.000 | 每write约1数据WR，offer/ACK等控制WR约占2/3 |

比值基于各端连接生命周期计数，不能除以独立15s RPC分母。WRITE/READ控制WR比例是次数比例，
不是控制字节带宽比例。批量和选择性CQE已在没有gather的制品中工作，不能把SG收益重复归给它们。

SEND_GATHER/P同制品64B/C64/K4、shared fixed10µs、active50µs、turn8，对比只改变gather1→8：

| 指标 | gather1 | gather8 | 变化 |
|---|---:|---:|---:|
| QPS | 122180.9 | 182263.6 | **+49.18%** |
| 平均RTT µs | 457.334 | 309.927 | −32.23% |
| P99 µs | 655.359 | 434.175 | −33.75% |
| client CPU µs/RPC | 5.850 | 4.071 | **−30.41%** |

QPS三次范围121731–123333与180654–184863不重叠；约99.09%/99.73%的client/server输入Part参与聚集，
每gather WR约5.94/6.94个Part，WR/Part从1降到约.176/.146。WR/post反而从8.748/13.390降到1.415/1.661：
每个WR承担更多数据，不能只以“每post的WR减少”判断批量失效。吞吐提高同时，生命周期post/CQE计数
增加63.64%/77.96%，说明总工作量与每请求成本必须分开。C1实际几乎不形成多Part聚集，不应宣称同样收益。（E10）

这是**已编码注册Part的物理gather**：减少SEND WR、传输头和接收片数；应用`std::string`仍先编码到TX池。
Cornflakes方向是业务字段在注册内存中已有合法引用时，按字段大小、段数、引用成本选择copy/gather，
进一步减少“业务字段→序列化payload”的复制。两者可以组合，但本表不能称为已经实现或验证Cornflakes的
字段借用。接口约定与判断式见[设计中的SG分析](transport-design.md)；字段形状、共享只读注册对象、
冷热工作集与真实引用回收仍须各自验证。

### 7.3 轮询、timer 与聚集：实际选优依据

下表每行只比较该行同制品的候选臂；**不跨行计算一个累积优化百分比**。
所有QPS、CPU、P99为三次中位，只有退役行另述；具体制品在E11–E15/E17固定归档中。

| 单变量及负载 | QPS前→后 | client CPU µs/RPC前→后 | 取舍与当前处理 |
|---|---:|---:|---|
| turn8→64，SEND64B/C1 | 46297→24041 | 21.472→41.483 | P99 22.527→44.543µs；实际poll/turn≈8→64，延后EventBase其他工作；拒绝统一加大预算 |
| idle上限1ms→10µs，SEND64B/C64/K4 | 75631.8→114114.9 | 5.068→6.586 | RTT790.359→504.798µs；CPU+29.96%、max中位1.727→5.274ms；显式工作点策略 |
| 独立timer→共享timer+到期续跑，同K4固定10µs | 113416.5→121732.8 | 6.635804→5.964916 | system CPU/RPC−33.47%，但user+5.10%、自愿切换+74.94%；不能说所有CPU项下降 |
| active50→8µs，gather8小包K4 | 179177.9→179805.6 | 3.893024→3.308616 | poll显著下降，CPU−15.01%；P99425.983→434.175µs，按场景保留 |
| 同一active修改，小包C1 | 48951.8→29667.2 | 20.368767→17.512938 | 降CPU但RTT19.269→32.632µs、P99近翻倍；不推广至C1 |
| gather8→12，小包K4 | 179177.9→178539.9 | 3.893024→3.865754 | 未得明确吞吐收益；不能只加大SGE数量，描述符与完成引用也有代价 |
| turn8→1，gather8/active8µs小包K4 | 181585.1→178580.4 | 3.318758→3.196214 | CPU−3.69%、P99434.175→409.599µs，均值略升；选定有界推进策略 |
| turn8→1，gather8/active50µs小包C1 | 48824.0→52182.7 | 20.425528→19.104464 | QPS+6.88%、P99下降；支持更早返回EventBase，而非更长独占busy |
| callback内合批开关，SEND64B/K4 | 121436.27→120833.40 | 5.829925→5.835780 | 实际`callback_batched_writes=0`，未命中Rocket异步flush路径；默认关闭，不声称收益 |

共享timer实验实际client settime从2783671降到1189037，server从1915543降到554047；
client WR/post却15.997→8.887、post/CQE约+92.18%，再次体现唤醒与聚集之间的相互作用。
当前AA/AB已进一步优化内层实现，不能把该旧timer系统态占比直接套到AA。

另有固定宽wire编码、常驻scratch/元数据合槽、owner RX合链及release减冗余等工程优化。
其中wire的2MiB三次对照SEND QPS仅655.20→657.00（+0.27%，范围重叠），WRITE/READ约−0.2%；
不将本地指令数或微基准加速宣传为已证明RPC收益。优化采用的前提是语义保持、成本确实被删除，
其端到端作用仍按具体测量表述。对批尾CQE、SDK锁、DMA安全、错误隔离的删改不能套用同一理由。

### 7.4 建链、注册池与退役：收益来自移出冷路径，但不是免建链

E5中54个池场景补印了真实setup/资源数值。setup为transport ready＋Rocket channel构造，
不含进程预热，也不是首个成功RPC；后续prepared均值来自自身4轮，pause0/10ms不是两个重复样本。

| 配置 | SEND setup均值ms | WRITE setup均值ms | READ setup均值ms |
|---|---:|---:|---:|
| 私有资源，1连接 | 243.933 | 235.197 | 256.130 |
| 进程池，1连接 | 约5.180 | 约5.205 | 约5.171 |
| 进程池，4连接 | 约3.59 | 约3.50 | 约3.57 |
| prepared=4，后续轮pause0/10ms | .717 / .669 | .692 / .720 | .680 / .680 |

prepared=0相应后续轮约3.26–3.41ms。实测contexts=1、SDK注册SEND1/bulk2保持，bulk
import_successes=1、cache_hits=19，证明该进程/相同peer测试的复用生效。K1私有配置每端2MiB，
共享配置预留128个RX窗口，SEND12MiB、bulk20MiB：低连接利用率下共享池未必更省内存。
不同peer、权限域、网络拓扑仍需独立导入与建链；预备未绑定资源不等于复用已建立的活连接。

早期末态曾有20个在用窗口、16个quarantine、retire_completions=0；不能只看RPC成功就验收池化。
后续有限churn的六条件（SEND/WRITE/READ × pause0/20ms，每端4连接×5轮）均证明20个provider退役、
active/window/import refs/quarantine/pending归零。将“有进展仍固定sleep2ms”改为有界继续推进后：

| 模式 / pause | 修改前client剩余退役等待ms | 修改后ms | 修改后server/client wait调用 |
|---|---:|---:|---:|
| SEND / 0ms | 573.646 | 30.506 | 77089 / 77078 |
| READ / 0ms | 1026.474 | 45.320 | 134753 / 134756 |
| WRITE / 0ms | 976.938 | 45.267 | 128475 / 128469 |
| SEND / 20ms | 566.446 | 30.542 | 75672 / 75674 |
| READ / 20ms | 1042.152 | 46.342 | 133787 / 133782 |
| WRITE / 20ms | 988.402 | 45.285 | 129630 / 129633 |

等待下降94.61%–95.58%，通知工作量仅约−0.87%至+2.08%，每次wait仍约1事件；
解决的是退役调度，不是消除了设备通知。这里是各端销毁worker后剩余收尾窗口，不是每连接关闭时间，
不除以20，也不加入稳态RPC RTT。（E16）

尚需独立验收：新库制品的冷prepare/hello/import/bind/RX prepost分段、预备池命中/耗尽、
高连接基数、持续churn、错误退役与长寿命RX引用。真正的活连接池还须处理身份隔离、健康检查、
会话复位、并发复用与超时取消；目前没有其“池内免建链”性能结果，不能从prepared的0.7ms外推。

### 7.5 下一项实验只回答一个假设

新独立库制品必须先有自己的 SHA/库依赖/功能证据，再作下列选择；不重新启动全景 record/BPF 矩阵。
这些是后续开发的有限任务，不改变首版已经交付的状态。

| 假设 | 最小实验与新增观察点 | 接受/否决依据 |
|---|---|---|
| 库化改变了调度或复制路径 | 同配置的迁移前后制品，C64/K4 两种方法，TCP/SEND 交错对照；先无插桩，再只对差异臂采样 | 功能/字节/资源恢复先通过；单独比较 QPS、P99、CPU，不借旧 AA 数字证明新版本 |
| 一个 owner 内同步解析推迟 flush | 记录每次 progress 的 CQE 数、RPC 数、callback 时长、budget 命中及 flush 入出点，再选择实际命中的边界做单变量试验 | 收益须在 control 验证；同时限制 P99/CPU 回退，不再次盲扫未命中的参数 |
| 完成观察拖长租约与尾部 | 同一操作记录 post 接受、CQE 软件观察、write callback；观察 pending 和租约驻留分布 | 保持选择性 CQE 与错误路径寿命；无设备时间戳时不能把 post→观察拆成纯设备与排队 |
| 额外用户态 CPU 在小包簿记/回调 | 仅 C64 事件线程的匹配 ELF/build-ID record；按独占 self 与有限 caller 区分 Core、provider、IOBuf、Rocket | 同运行 CPU 窗口分账；匿名或空栈明确保留，不能靠 children 累加制造结论 |
| 满速结果掩盖资源成本 | 两端分别同步自己的业务窗计量；开放环固定同一可达 QPS，报告生成器丢弃、端到端 P99、双端 CPU | 不跨主机相减时钟；同时观察过载，不以低平均用核宣布不存在串行限速 |
| 短连接冷路径占主导 | 分离 prepare、hello、import/bind、RX prepost、首 RPC、drain/retire；对比已有预备资源命中与未命中 | Prepared 池只是未绑定资源，命中仍需建链；真正活连接复用需应用会话/隔离/健康与租约设计 |

建议每项预先固定 SLO 与 CPU/内存上限、重复次数、是否采用的门槛。已有预算候选的 5% P99 上限是一次选优约定，
不应宣传成所有负载通用的“显著性”标准。设备极限需要同一语义、包长、队列、NUMA/CPU预算和 SLO 下的容量拐点；
本报告没有该证明，SDK 原语速率也不能直接当 RPC 极限。

## 8. 证据保存与复算

此分支仅保存综合文档和整理后的 CSV；旧逐轮文档、终端日志及机器证据不再放在当前工作树。
其 Git 对象固定在归档提交 **`d375dd87a3867676c4c903404e80bfdc895cc8b6`**，
以下定位均依赖该固定对象，不依赖当前目录存在旧文件。
它是**证据归档提交**，不是所有历史二进制的构建源提交。

| 本文数据 | 归档中的路径（相对 `docs/fbthrift-analysis/`） | SHA-256 |
|---|---|---|
| AA 逐运行/口径 | `evidence/20261027-aa-results.json` | `55ce42517d43183a5bb4b9d9cb004e197fc21c548c71b898c92c1cb91efa1a90` |
| AB 逐运行/阶段/计数 | `evidence/20261027-ab-closeout-results.json` | `f11251ae6688d06599866cd053e16e0f27035c579eb0d49066d3223b2a7a786c` |
| 工作线程/C256/旧record | `evidence/20261027-y-results.json` | `f3bc33dbc2e7fca59f60ae79dfac8ef6e840bbab454809ca2e673b0f05363970` |
| 事件线程/旧record | `evidence/20261027-z-results.json` | `b47751f8c8d4923ce652b9d5c4fa408de9c4cf81398fc895686f03cada0f4905` |
| 低并发/大包完整表 | `evidence/20261026-l-complete.json` | `c5ae3f6c74b9621cd24a0b354e851178861ee7a91fe31a23b44e44b51db19b9f` |
| TCP编码池/内核复制 | `evidence/20261026-o-readout-results.json` | `2effdab8971fd85069e2ac1f9551fed9bebb46945ecae0ff215543321f40bd72` |
| 最终选择与制品边界 | `baselines/fbthrift-urma-rpc-v1-final.json` | `e506ba15218dea45c9a16328f6df945c4c17af7beffe8ebeb5f85cdd24a9392e` |
| 库化本地软件验证 | `validation/urmalib-mechanisms/validation.json` | `42c187f76e21f4ca33d8a7d93a333fb58948ec6b76ea8e7578b06480c51ff733` |

固定远端入口：[归档树](https://gitcode.com/m0_55516326/fbthrift/tree/d375dd87a3867676c4c903404e80bfdc895cc8b6/docs/fbthrift-analysis)、
[AA证据](https://gitcode.com/m0_55516326/fbthrift/blob/d375dd87a3867676c4c903404e80bfdc895cc8b6/docs/fbthrift-analysis/evidence/20261027-aa-results.json)、
[AB证据](https://gitcode.com/m0_55516326/fbthrift/blob/d375dd87a3867676c4c903404e80bfdc895cc8b6/docs/fbthrift-analysis/evidence/20261027-ab-closeout-results.json)。

CSV 中 `source_line` 是对应终端原件的行号：AA 为归档路径 `tmp_log/20261027/1235-005`
（SHA-256 `f939274f92c75ef272df7c83aebef13314f0835f5eac3927e1d1e43d6191a4cc`），
AB 为 `tmp_log/20261027/1325-007`
（`6789acc16d6130b10adf69cf2c23f023837c2917df4815716f90b5b21ec1945c`）。
CSV 的 12/15 条分别投影上述 AA `groups[*].runs`、AB `control[*].runs`，未筛除慢运行。
错误、超时、取消均为0；原始结果存在于目标机这一历史观察不能视为现在重新访问过目标机。

复算中位、同比和成功数分母，不生成或恢复旧日志：

```bash
python3 - <<'PY'
import csv, statistics
from collections import defaultdict
from pathlib import Path
rows = list(csv.DictReader(Path('docs/urma/performance-data.csv').open()))
assert len(rows) == 27
by = defaultdict(list)
for r in rows:
    assert all(int(r[k]) == 0 for k in ('error', 'timeout', 'cancelled'))
    assert abs(float(r['qps']) - int(r['success_window']) * 1e9 / int(r['elapsed_ns'])) < 1e-7
    by[(r['dataset'], r['method'], r['transport'], r['server_dispatch_limit'])].append(r)
for key, group in sorted(by.items()):
    assert len(group) == 3
    metrics = [statistics.median(float(r[k]) for r in group)
               for k in ('qps', 'rtt_mean_us', 'p99_bucket_upper_us', 'client_cpu_us_per_success')]
    print(key, *(f'{x:.6f}' for x in metrics))
PY
```

若需审计原证据而本地有完整 Git 历史，可直接读取对象，不恢复到工作树：

```bash
git show d375dd87a3867676c4c903404e80bfdc895cc8b6:docs/fbthrift-analysis/evidence/20261027-aa-results.json | sha256sum
```

对旧符号比例的引用保留原分母；对当前代码的引用使用已核对的库提交。
后续新结果应更新本文和同一结构的数据表，先建立新的制品/负载身份，不用新读数覆盖旧制品而保留旧标签。

### 8.1 汇报范围补全的证据索引

E1–E18均在同一归档提交中，路径相对 `docs/fbthrift-analysis/`。归档资料不恢复到当前分支。E3/E5等汇总包含多个版本/窗口，
使用其指定条件和身份，不将整个文件视为一次同窗性能运行。

| 编号 / 用途 | 归档路径 | SHA-256 |
|---|---|---|
| E1 / 本机负载、应用阶段、perf/BPF与开环 | `11-local-tcp-results.md` | `d82fa20c3c2bc1b02336c6fa525f912717f952cbd15c3f3f043a4194068c2891` |
| E2 / 本机50次闭环必要数值 | `figures/local-tcp/closed-loop-runs.csv` | `905bbf8085f8250fa21f8de2f838095e15e24dceb1099444327d3edfdfb4f952` |
| E3 / 双机全景234 run及record/BPF/OS覆盖 | `evidence/20261023-performance-summary.json` | `1c5879127b0f02236746806db5ca5134c086aa4266396af12603120127e45fb6` |
| E4 / 旧通知路径及936条perf-stat | `evidence/20261022-performance-summary.json` | `5f90c8705254bf89b99ed855337ace8bbdba8c8208a6373252135faa3348cac3` |
| E5 / batch/CQE、有效IRQ、池化与建链 | `evidence/20261023-focused-summary.json` | `40a0c0d647163c9abaf16fe5111ff4955b836607555e7233db0ff2fecd2475e7` |
| E6 / F2完整48 control及独立app | `evidence/20261023-f2-performance.json` | `ddced0592347383524731308004056aaca8e5ba63a11ef73d22f0ff4ded30889` |
| E7 / 原汇报同批TCP/URMA比较规则 | `evidence/20261024-briefing-performance-comparison.json` | `b95f23073f886d9deb95a240e0ebc633a3c65627adb0f5aeab8435ba1c5340b3` |
| E8 / 固定资源并发容量曲线 | `evidence/20261027-x-results.json` | `bc57c36dc359e6b022a4d16e6130ad1f759dac7a3f34db54f8ade451f663a7ea` |
| E9 / 18次URMA原语及原单位 | `evidence/20261026-n-sdk-results.json` | `f7711f5ac3528bb00fb454690b170d8f10a435a683af25eb9601c300c3a09a75` |
| E10 / 同写gather1/8真实收益 | `evidence/20261026-p-results.json` | `1d8c1f2be1f04effb7da3c5f17b05a95428c0cc1d52c92691bdf8c541dc34ab4` |
| E11 / poll预算8/32/64及wire对照 | `evidence/20261023-poll-wire-summary.json` | `4753e63f92f71e168577448ff1cfb0953e2fd27ff119da4d2c29868b6048fc23` |
| E12 / 退避上限1ms/10µs对照 | `evidence/20261023-h-timer.json` | `c8d276f00f16a76fd84609f0fb02c851888780d7cd0a09ca895daa5f4da2e25c` |
| E13 / 共享timer与到期续跑对照 | `evidence/20261026-k-results.json` | `21003e65d457547366232850fd7ad0ccffa9ef920b0d44fa35d7ec691514d980` |
| E14 / gather8/12及active50/8µs | `evidence/20261026-s-results.json` | `efec340c43e445b6079bb6c83f036846486cc7964c62a2c31aae9f7114256ef5` |
| E15 / turn8/1与同请求六段 | `evidence/20261026-t-results.json` | `08261592068807dcdfe8490e2c25fcde3f68e709b5ada0ca4f0566cdf9ad5486` |
| E16 / 有限churn最终回收与退役等待 | `evidence/20261023-i-retirement.json` | `a31f2bff9ba3cc80c9ad0f6e408a2ff91dca5a688835b152937e3d63ba6aa9f2` |
| E17 / callback合批未命中及TCP池对照 | `evidence/20261026-m-runtime-results.json` | `a606394bd795c933bb6c422133629193ba8c977554b3139f833f1799d31832e1` |
| E18 / 早期双机单点PMU及计量边界 | `18-two-host-results-20261021.md` | `da154c6fa184315bc660273d339f1b367e7b093001a826c7f3a8e6bb2e59a486` |

已核对的原汇报文件为 `urma-adaptation-briefing-20261024-comparison.html` 与
`urma-adaptation-briefing-20261024-integration.html`；同批数据展示分别覆盖四类比较/三类优势场景。
本文§6.1恢复完整四类负载×四模式，对照E7的选择规则，保留K4退化与大包模式尾延迟差异。

本机原制品身份另经仓库外保存的 `measured-version/completed-build.json` 和
`results/host-environment.json` 复核；只记录身份，不将旧原件或机器路径加入分支：

| 外部原件 | SHA-256 |
|---|---|
| `measured-version/completed-build.json` | `e99a32923d8e12216af4bf07ca1843fb2fa209f93ae2c5a23fe87deebb7ce2c4` |
| `results/host-environment.json` | `fae1dbae348e9752bbbd9ef41d2f0e7adbe999d99c8a7c303794ed06e0b902e5` |

### 8.2 新增数据表的复算范围

`performance-workload-data.csv`保留122个运行：LOCAL_TCP=50、F2_AFTER=48、SEND_GATHER=6、CAPACITY=18。
每行给出来源文件/行号/散列与可用制品身份。LOCAL_TCP的来源行号指归档CSV；其余行号指对应原终端。
LOCAL_TCP投影原表没有RTT均值、成功数或分母字段，因此这些列留空，不能以零补齐；其两次P99不能平均重建
§2.3的合并直方图P99。其余72行可复算QPS与三次中位；全量结果未因慢运行而过滤。

```python
import csv, statistics
from collections import Counter, defaultdict
with open('docs/urma/performance-workload-data.csv') as f:
    rows = list(csv.DictReader(f))
assert Counter(r['dataset'] for r in rows) == {
    'LOCAL_TCP': 50, 'F2_AFTER': 48, 'SEND_GATHER': 6, 'CAPACITY': 18}
groups = defaultdict(list)
for r in rows:
    groups[r['dataset'], r['condition']].append(r)
    if r['success_window']:
        assert abs(float(r['qps']) - int(r['success_window']) * 1e9 / int(r['elapsed_ns'])) < 1e-7
        assert all(int(r[k]) == 0 for k in ('error', 'timeout', 'cancelled'))
for (dataset, condition), runs in sorted(groups.items()):
    assert len(runs) == (2 if dataset == 'LOCAL_TCP' else 3)
    qps = statistics.mean(float(r['qps']) for r in runs) if dataset == 'LOCAL_TCP' else statistics.median(float(r['qps']) for r in runs)
    print(dataset, condition, f'{qps:.3f}')
```
