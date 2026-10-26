# P轮：SEND gather收益、剩余CPU成本与测量修正

2026-10-26，输入[1621-009](../../tmp_log/20261026/1621-009)。**首版性能基线仍未验收。**
SG8在64B/C64/K4已经明显提高吞吐、降低RTT和每RPC CPU，但client CPU/RPC仍约为同制品TCP的1.94倍。
不能继续沿用L的44.9%吞吐作为当前候选成绩，也不能因为吞吐超过TCP就关闭CPU问题。
[逐次证据](evidence/20261026-p-results.json)、[独立复算及12项检查](validation/20261026-p-results/README.md)
保留身份、合同、窗口、各次指标、范围与源行号。

## 1. 已经执行什么，缺的是哪一部分

| 阶段 | 新执行进程对 | 详细性能指标 | 状态 |
|---|---:|---:|---|
| 标准功能 | 31 | 功能overview | 三套passed |
| P0控制对照 | 30 | 27 | 已全部完成，只缺condition9的3次打印 |
| P1 SG功能 | 4 | 完成短记录 | 通过后执行性能轮 |
| P1 SG控制对照 | 12 | 12 | 完整 |
| P2 app | 2 | 2 | TCP和shared/gather1；没有gather8 |

共79对新进程，41条详细性能记录。P0末尾`capture_status=completed`、`reporting_status=incomplete`
表示终端分页预算到达，并非测试失败。缺项为multi/timer的运行
`0006-f5f1f16190`、`0016-7afb4cadca`、`0026-f33e21b3ca`，30条短记录已证明执行完成。
[指南P.4](19-performance-diagnostics-workflow.md#p-results-continuation)只读补打印，不重跑P0/P1/P2。

目标根目录`/home/bty/fbthrift_diag/urma-p-convergence-WICiMNIZ`，checkout `33bb72fd60e4f21e503e1d05ff75081d7a6c3db8`，clean。
server SHA256 `644a5255a47f1de2ae51ab6efd2ead64f16c68fadf4726a1938843baa662a1e9`；
client SHA256 `64bf24ed5128dec232a0d3198e34524d2cce423c620019799de3d371de7c3af9`。
二进制一致不证明动态库内容一致，后续仍保留SDK/设备身份。

## 2. 负载模型及性能

```python
method = 'serialize_cpu'             # Compact普通binary字段，CPU worker执行服务端handler
request_bytes = response_bytes = 64
load_model = 'closed_loop_async'     # 每个slot完成后在EventBase下一轮补发
small = dict(inflight=1, connections=1)
multi = dict(inflight=64, connections=4)
client = dict(io_threads=1, cpus='0-3', numa=0)
server = dict(io_threads=1, cpu_threads=3, cpus='48-51', numa=1)
warmup_seconds, measure_seconds = 2, 15
```

C是进程总在途上限；K是长连接数，不是线程数。server IO与CPU worker异步交接，client没有64个阻塞线程。
closed-loop吞吐受RTT和请求完成后再次调度影响，不能由64/平均RTT直接认定实测QPS错误或设备饱和。
这两个工作点仍不是容量曲线；需要固定线程/K扫描C才能确定吞吐平台。

以下为各组三次的独立中位。P99为桶上界；完整范围见逐次证据。CPU/RPC取client近似业务窗
`getrusage`差除以该窗成功RPC，资源读边界偏移单独保存，不是设备执行时间。

| 工作点/策略 | QPS | 平均RTT µs | P99上界 µs | client CPU/RPC µs |
|---|---:|---:|---:|---:|
| P0 C1 TCP | 17,667.7 | 56.236 | 62.463 | 6.705 |
| P0 C1 timer默认退避 | 47,620.7 | 19.748 | 21.503 | 20.905 |
| P0 C1 shared固定10µs | 47,869.7 | 19.647 | 21.759 | 20.807 |
| P0 C1 busy | 48,046.6 | 19.560 | 21.503 | 20.811 |
| P0 C64/K4 TCP | 166,244.7 | 352.929 | 438.271 | 2.097 |
| P0 C64/K4 fixed10µs | 112,104.1 | 513.702 | 712.703 | 6.682 |
| P0 C64/K4 shared固定10µs | 121,764.9 | 459.515 | 655.359 | 5.849 |
| P0 C64/K4 busy | 118,838.0 | 446.445 | 532.479 | 8.411 |
| P1 C64/K4 shared/gather1 | 122,180.9 | 457.334 | 655.359 | 5.850 |
| P1 C64/K4 shared/gather8 | 182,263.6 | 309.927 | 434.175 | 4.071 |

SG1→8：QPS **+49.18%**、平均RTT **−32.23%**、P99上界 **−33.75%**、client CPU/RPC **−30.41%**。
QPS范围121,731–123,333→180,654–184,863；平均RTT453.629–460.117→306.924–312.478µs，均不重叠。
client CPU总占用约0.715→0.741核，处理更多RPC而每RPC更省CPU，不应写成总CPU下降。

SG8相对P0 TCP：QPS+9.64%、平均RTT−12.18%，但client CPU/RPC **+94.14%**。
这是同制品、相同负载与放置的跨阶段比较；P1未交错TCP，时间漂移尚不能排除。
下一项定点record选择TCP和gather8，不能再只分析已经落后的gather1。

C1各URMA模式约47.6–48.0k QPS、20.8–20.9µs CPU/RPC，client近一核；TCP约0.118核。
默认timer的CPU/RPC为TCP的3.12倍。adaptive在持续本地工作/CQ进展下不断刷新活动窗口，
实际接近busy；timer很少触发，因此改变idle策略不会自动降低该场景CPU。
C1 SG8每次只有client启动阶段1个2-Part聚集、server为0，不能用它的微小数值差宣称业务SG收益。

K4 fixed→shared QPS+8.62%、CPU/RPC−12.47%；shared→busy QPS−2.40%、CPU/RPC+43.80%。
busy本批P99较低，但不能作为吞吐和CPU均更优的默认策略。三重复也不证明长期尾部已经稳定。

## 3. 流程与SG为何有效

```text
client EventBase
  slot提交 -> Compact编码到注册TX IOBuf -> Rocket FlushManager合成chain
  -> UrmaAsyncTransport::writeChain -> 校验注册lease/形成Part[]
  -> Core::pump -> 多Part映射到一个SEND WR -> postBatch -> JFS/设备

server EventBase
  poll JFC -> Core完成/信用/重投 -> RX lease包装IOBuf -> Rocket拆帧
  -> 解码/排入CPU executor --异步交接--> handler/响应编码
  --异步交接回EventBase--> WriteBatcher -> 同样的注册Part/SEND路径

client EventBase
  poll JFC -> RX/Rocket拆帧 -> response callback -> recv_*解码/校验
  -> 当前slot完成 -> runInLoop补发下一请求
  TX完成/业务最后引用/RX释放分别决定lease寿命；RPC完成不等于DMA资源可回收。
```

源码入口：[Core](../../thrift/transport/urmalab/Core.cpp)、
[UrmaAsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、
[RocketClient](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp)、
[RocketServerConnection](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)。

```cpp
// 已就绪、同一write、同一连接；长度不超过chunk，最多8个payload。
wr.sge = {registered_header, part0, part1, /* ... */ part7};
postBatch(wrs); // 不等更多RPC、不复制合并、不增加RTT
// Flight引用所有被聚集Part，设备完成后才能逐Part释放发送引用。
```

client/server约99.09%/99.73%的输入Part参与聚集，平均每个gather WR约5.94/6.94个Part。
WR/Part由1降至约0.176/0.146。成功WR/post由8.748/13.390降至1.415/1.661，
说明每个WR已经承担更多Part，不能单独认定post批量退化。

生命周期client成功WR中位−73.53%，但post/CQE次数+63.64%，server post/CQE+77.96%。
吞吐提高和write聚集变化共同影响这些数量；它们含预热/排空，不能除以15秒窗RPC。
应同时看Part/write、WR/Part、post/Part、CQE与CPU热点，不能只调大batch_size。
SG仍逐Part借用TX/metadata、登记及释放；发送侧的Part管理成本没有被消除。

## 4. 时延：哪些可加，哪些解释必须纠正

P2 client各保留TCP2514、URMA1825个成功有序样本。旧字段算术上可加，但语义不是发送分段：

```cpp
// thrift/lib/cpp2/async/RequestCallback.h, RequestCallback::onResponse
requestSentHelper();                  // 此时响应已到，兼容接口补调
replyReceived(std::move(state));      // 然后benchmark开始recv_*解码
```

TCP/URMA `request_sent_to_reply_received`均值45.4/46.2ns是响应回调分发。
`start_to_request_sent`的362.536/472.101µs包含几乎整个往返，不能称纯编码或发送排队。
修正解释不会使旧数据获得真实写入边界。本轮新增Rocket已有`RpcTransportStats`的采样导出，
见[测量参考](../../thrift/benchmark/transport_lab/measurement-reference.md)。
channel写完成也可能在响应抢先时合成，明确保存该语义限制，不承诺纯网络分解。

server同一CallTimestamps的2850/2045条样本覆盖完整、无超限或非法时间：

| 本机阶段 | TCP均值 µs | URMA shared/gather1均值 µs | 包含什么 |
|---|---:|---:|---|
| readEnd→processBegin | 3.206 | 3.957 | 框架安排和处理启动 |
| processBegin→processEnd | 103.925 | 123.084 | 处理、线程交接及框架等待，非handler CPU |
| processEnd→writeBegin | 0.759 | 0.801 | 响应进入写流程 |
| writeBegin→writeEnd | 42.539 | 77.812 | 框架批次/写完成等待，非纯设备时间 |
| readEnd→writeEnd | 150.429 | 205.653 | 同样本四段和 |

两个本机total差55.223µs，write段差35.272µs、processing段差19.159µs，为gather1定位提供方向。
这些是server生命周期采样，不与client样本逐请求关联；不能从client均值减去它得到网络RTT。
更不能将这组gather1阶段代入gather8的新结果。processor/executor和线程记录已保存，先补打印。
P2单次相对control的变化较小，只能说明本次扰动量级，不能证明采样零开销。

## 5. 系统成本与瓶颈判断

| 子系统 | 当前证据支持什么 | 仍不能判断什么 / 下一项证据 |
|---|---|---|
| CPU/轮询 | C1约98.56%空poll、约137–140 polls/Part（逐次）；SG8 K4仍约TCP1.94倍CPU/RPC | 空poll比例不是CPU比例；同制品两端record区分provider/Core/框架 |
| 内核/唤醒 | fixed→shared系统态CPU/RPC降约33.57%；SG1→8降约52.42% | 未新增IRQ/PMU/BPF，不能把全部下降归于timer或中断 |
| 调度/线程 | client1IO、server1IO+3CPU，存在异步交接；busy花更多CPU却不增吞吐 | server同业务窗CPU/RPC尚缺；先读已有线程CPU/等待，不能拼旧轮次比例 |
| 内存/复制 | 实际HugeTLB；已计数adapter copy、pool miss、credit stall等均0 | 不代表普通string解码/框架分配为0，也不证明内存带宽无瓶颈 |
| 连接/注册 | 本轮私有arena，small每连接2MiB；multi每连接4MiB，K4为每端16MiB数据映射（1700复核修正：2MiB是页大小） | 不包含metadata/队列/代码；本轮不评价进程池或短连接规模 |
| 网络/设备 | SG减少WR及远端RX帧，有业务收益；无已打印传输错误 | SEND SDK旧10.71倍波动未解释；没有新设备容量或链路带宽证据 |

client低于1核不自动等于没有CPU约束：闭环等待、EventBase调度、单连接聚集和跨线程返回都会
产生无工作区间。server多个CPU worker也不代表3核都被有效利用。当前没有证据说已经达到设备极限。

## 6. 本轮落地及未直接启用的候选

| 项目 | 处理 | 原因与验证要求 |
|---|---|---|
| 已注册Part的SG8 | 进入SEND64/K4推荐候选，后续热点分析使用它 | 已有三次业务收益及真实命中；保留默认1和设备SGE能力校验，不扩成所有模式的默认 |
| 空progress准备重批次 | Core轻入口跳过无数据SEND的pump和无释放的repost重体 | 不改poll次数/定时策略；保留Unposted重试、FIN和释放并发，见本地验证 |
| 未采样requestSent时钟 | benchmark只在sampled请求读取 | 原控制路径每RPC也读取；删除确定冗余，不能声称目标收益已测 |
| 客户端channel仪表 | 复制已有Rocket stats并保留原始/聚合覆盖 | 修复真实边界可见性；不添加额外时钟，明确合成完成限制 |
| RX后立即让出EventBase | 保留为下一项有开关的因果实验 | 可减少已排队RPC被继续poll延迟，但可能增加EventBase/epoll频率；先取得SG8热点 |
| gather12 | 已有参数可定点试，暂不扩全矩阵 | 当前平均聚集未满8不排除长链收益；须按相同工作点测，不预言更好 |
| 注册slice子分配 | 尚未交付，不删除共享检查冒充完成 | 需子块引用计数、DMA退役屏障和多请求共享槽寿命；若Part成为主要热点，必须继续实施 |
| SDK锁或busy全局替换 | 不直接修改 | 无锁竞争归因；busy已显示CPU与吞吐代价，不能依空poll次数删除必要同步 |

本地检查与目标实测分账，见[本轮集成验证](validation/20261026-p-results-integration.json)。
Core轻入口的本地FakeProvider微基准仅验证空调用开销，不替代真实provider/设备收益。
这些局部修复没有关闭CPU差距，不能据此签署[49章验收](49-performance-baseline-acceptance.md)。

## 7. 现在执行什么

1. 更新Python工具，保留33bb部署二进制；只读补P0最后3次和已存CPU/线程/processor记录。
2. 资源空闲后在相同部署制品上仅采C64/K4的TCP、gather8两对record；自动校验父/子计划和实际二进制。
3. 分析热点后重建当前优化版本，功能通过，再做定点控制对照和必要的新app；不要为了补旧证据先覆盖旧制品。
4. CPU主要问题收敛后固定线程/K做有限并发扫描，确认平台及尾部，再对最终制品做完整回归。

命令、输出上限、退出码和执行寿命均在[下一步指南P.4](19-performance-diagnostics-workflow.md#p-results-continuation)。
不需要再次采全量历史性能日志；SDK O原参数3次稳定性调查仍为独立未完成事项。
