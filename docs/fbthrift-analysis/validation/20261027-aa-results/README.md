# 1235-005：描述符候选的身份、内存与C64性能复算

输入`tmp_log/20261027/1235-005`：241行、83960字节。输出
[`20261027-aa-results.json`](../../evidence/20261027-aa-results.json)。仅读取终端原件及Y/Z历史证据，
不连接目标机、不执行负载、不改变原始日志。

从仓库根目录执行：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-aa-results/analyze.py --check
python3 -B docs/fbthrift-analysis/validation/20261027-aa-results/test_analysis.py
```

28项测试核对16对的新执行总体、31功能原件的身份、三重复交错顺序、参数合同、CPU/RSS按run ID匹配、分页闭合和旧阶段证据边界。
负例拒绝错误门禁SHA、旧端点冒充新制品、遗漏页、CPU省略、错误采集状态。改变`PYTHONHASHSEED=137`后逐字复算一致。
`manifest.json`记录输入、辅助脚本及产物指纹。

## 1. 本次采集完整，缺项不是打印问题

| 对象 | 本次可确认状态 |
|---|---|
| 已保存标准功能31对 | 重新校验原件并打印新SHA；没有重复运行31对 |
| 候选字节验证4对 | `convergence-reply-retest-functional` validated |
| control12对 | CPU/EVB × TCP/URMA × 3重复，全部完成并validated |
| metrics摘要 | 4条件、12运行，一页闭合，remaining/omitted/errors均0 |
| CPU摘要 | 24个进程端点，一页闭合，rpc/resource/bounds省略均0 |
| app/record/OS/BPF | 本轮未采，不是漏页；旧Z阶段/热点证据按旧SHA保留 |
| server同业务窗CPU/RPC | 没有；server/client单调时钟域未验证一致，不能用client边界直接切server |

新制品：

```text
server 353e45756a82359474f6a63867733a6d53562c3da79bb249b3ba46b8b3331b96
client 05486757b6d4f3f3cc49d8ee3c20b73cd7448bf33b0f5a2936dffd681360e45f
```

以上SHA同时受31功能原件门禁和新control身份核验约束，均与旧Y/Z制品不同。
server采集时源码checkout为clean`167b8c8033781ab501fb8dd63c250a202bc066d6`；这不是独立构建清单，client源码checkout仍未打印。
两端boot ID与Y轮相同。新16对验证约240秒runner进度后结束，未出现错误或超时。

## 2. 负载与时延总体

```text
closed_loop; global_inflight=64; connections=4; request=reply=64B; work=0
client_io=1; server_io=1; server_cpu_configured=3
warmup=2s; measure=15s; drain_budget=5s; repeats=3
server_cpu_set=48-51; numa=1; client_cpu_set=0-3; numa=0
URMA SEND; gather=8; shared_timer=1; timer=10us; spin=min_spin=8us
polls_per_turn=1; turn_time_budget=25us; yield_after_rx=0
slots_tx=slots_rx=max_parts=1040; max_writes=512; slot_bytes=8192
actual_hugetlb_arena=14MiB/connection; connections=4
```

连接轮转使用全局64在途限制，不能解释为每连接硬限制16。CPU方法经过工作线程，EVB方法让短handler在IO线程执行；
这会同时改变回复交接、IO占用及批次，不能将CPU→EVB的全部差值命名为线程切换成本。

三重复各列独立中位数；P99为桶上界：

| 方法/传输 | QPS | 平均RTT µs | P99 µs | 单次max中位 ms | client CPU µs/RPC | user / system µs/RPC |
|---|---:|---:|---:|---:|---:|---:|
| CPU / TCP | 167400.40 | 351.658 | 434.175 | 1.933793 | 1.997166 | 1.620415 / 0.386954 |
| CPU / URMA | 181309.00 | 311.124 | 397.311 | 2.634404 | 3.146551 | 2.259461 / 0.884180 |
| EVB / TCP | 345017.73 | 171.727 | 274.431 | 0.530831 | 2.251291 | 1.608008 / 0.643283 |
| EVB / URMA | 266319.67 | 202.223 | 307.199 | 0.407921 | 2.687793 | 2.211802 / 0.457508 |

同新制品URMA相对TCP：

- CPU方法：QPS+8.309%、平均RTT−11.527%、P99−8.491%，client CPU/RPC+57.551%。单次max中位+36.230%，该统计不是长期尾部保证。
- EVB方法：QPS−22.810%、平均RTT+17.759%、P99+11.940%，client CPU/RPC+19.389%。QPS三重复范围TCP344459–345318、URMA265800–271788，没有重叠。
- CPU方法user+39.437%、system+128.498%；EVB方法user+37.549%、system−28.879%。EVB的额外CPU不能继续全部归因于timer系统调用。

各项median分别计算，user/system的median不能相加强求total median。闭环吞吐不同，当前表不是相同吞吐下的双端总CPU成本。

Y旧制品→AA新制品，URMA CPU方法QPS−0.044%、client CPU/RPC−0.430%；URMA EVB方法QPS+5.490%、CPU/RPC−1.324%。
TCP EVB同期QPS也提高3.264%。此为先后两批同合同对照，描述符池及伴随关闭修复一起跨版本，
不能把全部吞吐变化归给单个函数。新候选未消除C64 EVB的吞吐/CPU差距。

## 3. 内存缺陷明显改善，注册arena没有缩水

同负载、无app/profile仪表，采样峰值RSS三重复中位：

| 方法/端 | Y旧URMA MiB | AA新URMA MiB | 变化 MiB | 新TCP MiB |
|---|---:|---:|---:|---:|
| CPU / client | 285.949 | 27.453 | −258.496 | 10.488 |
| CPU / server | 385.590 | 128.848 | −256.742 | 110.605 |
| EVB / client | 286.176 | 29.977 | −256.199 | 10.484 |
| EVB / server | 301.434 | 43.898 | −257.535 | 28.684 |

描述符候选已经满足“不能仍等下一次证明内存收益”：四个可比端点总体各下降约256MiB。
注册arena实际仍为14MiB/连接，4连接预算保持；不是缩小RX/TX容量换来的收益。
RSS是采样值，涵盖provider、普通堆、库等，不等于精确峰值或总物理内存，不把它与HugeTLB arena简单相加作准确内存账。
CPU方法server还明显高于EVB方法；TCP也有同样方向，不能把所有server剩余RSS归给URMA描述符。

URMA CPU方法client生命周期minor fault中位69894→3719；EVB为70400→3417。
新client业务窗minor仅2–3，所有端生命周期major均0。冷启动触页下降与稳定业务窗缺页是不同量，不能按全部运行总fault推断热路径缺页停顿。

## 4. CPU、轮询和写入路径

新client近似业务窗平均核数TCP/URMA：CPU方法0.337/0.570，EVB方法0.777/0.716。
server生命周期平均核数：CPU方法1.242/1.211，EVB方法0.957/0.710；生命周期窗口和业务窗不同，不能混算server CPU/RPC。
CPU方法server多核工作线程总量也不等价于IO线程饱和。当前证据没有证明已达设备上限。

URMA生命周期计数三重复中位：

| 方法/端 | Core polls | empty比例 | timer settime | WR/post | gather parts/WR |
|---|---:|---:|---:|---:|---:|
| CPU / client | 6111608 | 91.760% | 1256938 | 1.352 | 7.427 |
| CPU / server | 3522874 | 87.324% | 498187 | 1.943 | 7.851 |
| EVB / client | 6936623 | 87.828% | 739256 | 1.396 | 6.310 |
| EVB / server | 4055906 | 83.273% | 595901 | 1.826 | 7.335 |

生命周期含预热/排空；表中各列独立中位，empty百分比不是用两个计数中位相除。batch=16和signal=16不能解释为每次都提交16WR或16WR才一条CQE；
低批量、尾signaled和实际写入批次使WR/post接近1–2。复制、pool miss、credit stall、uncertain、协议/写错误在已打印计数内均0。
registration_calls为每端4，不是每RPC4次；本轮未显示热路径注册增加。

client业务窗自愿切换中位：CPU TCP39527、URMA1074215，EVB TCP126707、URMA613449。
次数本身不是等待时长，也不是准确设备中断数。

本轮没有新app阶段。旧Z EVB同请求server阶段继续作为定位线索，不能当新候选重测结果：

```text
old TCP: readEnd→processBegin 1.000us; processBegin→replyReady 0.460us
         replyReady→processEnd 0.048us; processEnd→writeBegin 0.544us
         writeBegin→writeSubmitted 39.938us; writeSubmitted→writeEnd 4.323us
old URMA: corresponding stages 1.101, 0.510, 0.053, 0.591, 61.713, 15.507us
```

前四段的差额很小，局部差集中在提交前flush安排和提交后完成回调。`writeSubmitted`在AsyncTransport提交边界，
不是SDK post硬件时间；TCP与URMA完成语义也不同。旧record的URMA`drive/progress` children包含同步Rocket解析/handler/编码，
不能称这些children百分比为URMA独占CPU。CQ预算与EventBase返回、flush安排是具体可检验的流程假设，但当前没有新预算命中分布或反事实对照证明。

## 5. 对基线判断的证据边界

已关闭：旧新SHA不明、16对结果缺失、描述符矩阵带来的大块RSS浪费；本次摘要无需继续补印，也无需重跑这16对。
未关闭：C64 EVB吞吐与用户态CPU差距、CPU方法明显增加的client CPU成本、剩余写路径等待的因果拆解。
本轮还没有新制品全负载/容量/短连接复验、server同吞吐同业务窗CPU或硬件极限证明。

因此，“主要URMA附加瓶颈已消除”的原严格目标不成立。若选择带已知问题的第一版工程基线，以上差距应逐项写入限制并保留数值，
不能用输出完整、功能全通过或RSS明显下降替代严格性能验收。若继续优化，应一次只检验写路径的明确假设并预设停止条件，
无需再做一遍无目标的全量perf/BPF采集。
