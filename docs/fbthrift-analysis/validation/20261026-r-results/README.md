# R轮：新候选控制、channel时延与旧Q热点补打印

输入：[1750-011](../../../../tmp_log/20261026/1750-011)。输出：[20261026-r-results.json](../../evidence/20261026-r-results.json)。
本地只解析用户终端，没有访问测试机或启动负载。结果保存逐次数字、源行号、制品/合同、窗口、机制和省略量；
旧P/Q仅复用[Q证据](../../evidence/20261026-q-results.json)的紧凑数字，不重复旧原件。

## 重现与检查

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-r-results/analyze.py --check
python3 -B docs/fbthrift-analysis/validation/20261026-r-results/test_analysis.py
```

只依赖Python标准库，以及仓库内Q分析脚本的通用列解码、分母检查和统计函数。
`manifest.json`记录输入日志、Q证据、Q工具依赖、本脚本、测试、本文与输出的SHA256。
16项测试包含精确重现，以及错误QPS/CPU分母、关闭yield却出现计数、channel缺失、局部阶段不相加、
跨机server CPU误归一、旧profile身份变化等负例。三次重复、交错执行顺序、单变量yield合同和实际arena均由解析器核验。

## 状态、身份和完成数

- 标准功能22+7+2=31对通过；candidate另外6对字节校验通过。
- candidate控制18对：small/multi × TCP/SG8/SG8+RX-yield，各3次，按repeat交错。
- 新app2对：multi TCP与SG8关闭yield。合计新增57对进程；20对有详细性能数据。
- 第一页control打印12次后报`stdout_budget_exhausted`，第二页续回6次；这是打印限额，不是测试失败。
  CPU首5条件与末1条件分两页，18对双端全部完成。runner.log又打印的18个完成事件不能重复计执行数。
- 最后仅重新筛选旧Q record两对、四端3930样本，没有新增record/PMU/BPF。
- 当前日志server记录HEAD **e2a0fd296e582baedba16d1383d77f8f50c4e332**、clean；不能替换成工作区后来HEAD。
  server SHA `e508e6b5deff4d88873cf4046d2e248fccdfb6c172d3e7f2c90be49dbe606f8a`；
  client SHA `2b2ceab520bdbf4649655beb9a8e83fa99b93163fb35314fc845cbdeb636b75b`。
  client源码仓库身份未打印，二进制SHA在control/app保持一致。

标准功能只有汇总和工作流验证标记，不包含逐次业务细节。原件、完整argv和文件哈希检查在目标工作流执行；
终端独立核对的是已打印身份、合同、计数及算术，不能补造没有回传的原件。

## 新制品业务结果

64B `serialize_cpu`、闭环异步；small C1/K1，multi C64/K4。client1IO，server1IO+3CPU；
client CPU0–3/NUMA0，server CPU48–51/NUMA1。每次预热2秒、测量15秒、允许排空5秒。
URMA为SEND/SG8/shared timer固定10µs，开关对照只改变`urma_yield_after_rx`。
以下为三次中位；每次值和min/max在JSON，不把单次max当作可信极限分位数。

| 负载/臂 | QPS | 平均RTT µs | P99桶上界 µs | 每次max中位 ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| small TCP | 16,550.87 | 60.054 | 66.559 | 0.631 | 8.585 |
| small SG8 | 48,847.73 | 19.318 | 20.991 | 0.747 | 20.414 |
| small SG8+yield | 49,462.27 | 19.370 | 20.991 | 0.307 | 20.157 |
| multi TCP | 166,807.87 | 352.469 | 434.175 | 1.851 | 2.044868 |
| multi SG8 | 177,659.93 | 317.887 | 430.079 | 2.474 | 3.865754 |
| multi SG8+yield | 182,293.73 | 310.558 | 430.079 | 2.221 | 3.856457 |

multi SG8相对TCP吞吐+6.506%、均值RTT−9.811%、CPU/RPC+89.047%；yield臂为+9.284%、−11.891%、+88.592%。
两URMA臂每次max均超过本次TCP的max范围，但只有三次，不声称极端尾部已定量收敛。

yield相对关闭时multi中位QPS+2.608%、均值RTT−2.305%、CPU/RPC仅−0.2405%；三次范围重叠。
按相同repeat对照，QPS分别+2.878/+1.748/+1.351%，均值RTT分别−2.371/−1.411/−0.774%，方向一致；
CPU分别+0.631/−0.308/−0.227%，max第三次还上升1.17%。这是小幅吞吐/均值改善线索，不是显著CPU收益。
small中位QPS+1.258%、CPU/RPC−1.261%，但均值RTT+0.267%；各repeat也是QPS提高、RTT略增。
闭环的发起/完成/再发起成本和窗口人口不同，QPS不是测得RTT的精确倒数。

## 机制与系统成本

yield关闭时双端计数全部0。打开时small client每次767,575–814,871、server759,482–788,926；
multi client227,772–245,362、server78,057–100,227，证明分支执行。
该计数是应用RX后额外让出，不是CQE、硬件中断、系统调用或RPC计数。

multi SG8关闭yield时，client每次约4005万–4301万provider poll，98.64%–98.68%为空；
server约2781万–2849万，98.21%–98.37%为空。打开yield未使空轮询消失；client约4120万–4322万，
server约2761万–2769万。每次连接生命周期包含预热/排空，不能除以业务窗成功数推算每RPC开销。

multi关闭yield每个gather WR装入client6.315–6.363、server7.266–7.546个Part；
打开yield为client6.273–6.338、server7.102–7.288。SG命中明确，yield改变处理与聚集时机，
实际post/WR/CQE次数并不必然下降。small client每次只有一个含2Part的gather WR，server没有gather WR，
不能把其small业务收益归给大规模SG。
已打印连接计数中copy、pool miss、远端信用停顿、uncertain/protocol/write error均0。

| 控制臂 | client生命周期核数 | server生命周期核数 | client近似业务窗核数 | client/server采样RSS峰值中位 MiB |
|---|---:|---:|---:|---:|
| small TCP | 0.141 | 0.352 | 0.142 | 10.49 / 42.18 |
| small SG8 | 0.929 | 1.283 | 0.997 | 15.56 / 74.25 |
| small SG8+yield | 0.928 | 1.299 | 0.997 | 15.55 / 75.04 |
| multi TCP | 0.341 | 1.227 | 0.342 | 10.49 / 108.49 |
| multi SG8 | 0.553 | 1.273 | 0.687 | 36.11 / 133.50 |
| multi SG8+yield | 0.564 | 1.315 | 0.702 | 34.61 / 135.04 |

client业务CPU来自同机getrusage，仍有已打印读数边界偏移；process核数来自首末proc采样，窗口不同。
small URMA生命周期约18.3/18.5秒，multi约21.5/22.2秒；TCP约16.1/17.1秒。
server业务CPU/RPC仍`not_computed`，不能跨机使用client单调时间戳或用生命周期CPU直接归一。
major fault在36个process记录中为0；minor fault含准备阶段，不是热路径每RPC分配证据。
small预注册arena每连接2MiB，K1每端2MiB；multi每连接4MiB，K4每端16MiB；RSS不等于arena容量。

small URMA以约1个client核换取较低时延，yield没有改变这一成本形态；multi CPU/RPC仍约TCP1.89倍。
这些是当前仍未达到首版基线条件的直接证据。新制品没有对应函数采样，不能用旧flat热点断言已经解释全部差距。

## 新app时延：不同窗口和人口分别使用

app TCP/SG8全业务QPS165,863.4/178,150.4，均值355.617/316.829µs，CPU/RPC2.071260/3.859194µs。
相对各自control中位，QPS−0.566/+0.276%，CPU/RPC+1.291/−0.170%，都在control范围内。
这是三次control对一次app，不能声称准确测出了仪表开销。

client保留TCP2488、SG82672个成功样本；missing、invalid、zero-first-frame均0。

| 同机client样本区间 | TCP均值 µs | SG8均值 µs |
|---|---:|---:|
| sampled start→complete | 378.694 | 323.237 |
| Rocket request_write | 53.868 | 48.745 |
| Rocket response_round_trip | 323.918 | 273.555 |
| Rocket first_response_payload_frame | 323.837 | 273.470 |

sampled RTT比全cohort均值分别高6.489%/2.022%，不能换用人口或解释为新增开销。
legacy三段在同样本算术上相加成立，但requestSent仍由响应回调补调，45–46ns不是网络时延。
channel intervals在Rocket本机记录，响应先到时写完成可能合成；没有origin字段，不能断言其全是实际发送CQE。
first-frame属于response interval，二者不能相加；channel区间也不覆盖完整RPC RTT。

server保留TCP2828、SG83028个有序CallTimestamps，容量4096，无丢弃/无效样本。

| 同请求server区间 | TCP均值 µs | SG8均值 µs |
|---|---:|---:|
| readEnd→processBegin | 3.371 | 3.599 |
| processBegin→processEnd | 104.660 | 97.862 |
| processEnd→writeBegin | 0.695 | 0.761 |
| writeBegin→writeEnd | 41.867 | 69.717 |
| readEnd→writeEnd | 150.593 | 171.939 |

前四段同请求相加为total；各P99不可相加。server采样数含其生命周期内请求，不能与client2488/2672逐一连接。
process段含线程交接、框架和等待；writeBegin位于入WriteBatcher，writeEnd为完成回调，
SG8写段仍高于TCP，但不能把差额当作纯URMA硬件耗时。没有新的processor/executor/EventBase独立观测打印，
更没有同请求CPU→IO队列等待关联；这两处仍需进一步定位。

## 跨版本及旧热点补证

R SG8关闭yield相对P同名control：small QPS+2.384%、均值−2.022%、CPU/RPC−2.238%；
multi QPS−2.526%、均值+2.568%、CPU/RPC−5.051%。multi CPU范围不重叠，QPS和均值范围重叠。
TCP multi CPU也下降2.495%，small TCP CPU反升28.050%。新制品同时包含多个修改且运行时段不同，
不能把全部变化归给空progress或Lease一项；无需回退成跨版本“同制品对照”。

旧Q按字面量筛选保留原始分母：SG8 client self中`Core::pump`1.32%、ProgressBatch析构0.88%/构造0.69%、
`drive`0.63%、`progress`0.59%、`progressWithCompletions`0.54%、`clock_gettime`0.85%、
`Lease::reset`2.80%、`bondp_poll_jfc`5.38%、spin_lock3.40%。
children有drive45.75%、progress41.93%、clock_gettime18.53%、provider poll约20%；
这些为重叠累计份额，不和self相加，不据flat表虚构caller链。
新筛选只展开每端最忙1线程、每表最多20个匹配符号，完整TID份额仍打印；未展开/未命中不是0。
它们仍属于P旧二进制的Q采样，不能作为R优化后的剩余热点。

下一步应围绕当前SG8写回等待与CPU成本获取新制品定点证据。容量曲线、精确server业务窗CPU、
SDK不稳定性和极端尾部也未关闭；本证据不将任何一次采集完成标记当作性能基线验收。
