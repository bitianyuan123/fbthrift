# 首版RPC基线与N轮热点：性能、处理流程及后续优化

**目标纠正：本章的“RPC v1”仅为历史测量参考，首版性能基线尚未验收。**
用户要求主要性能问题收敛、相对TCP无显著URMA引入瓶颈；当前未满足。
执行判定见[49章](49-performance-baseline-acceptance.md)和[验收状态](performance-baseline-acceptance.json)。
“不重采全量”不等于停止定点分析/优化；O的SDK三次诊断不是全部剩余工作。

2026-10-26。[1421-008](../../tmp_log/20261026/1421-008)是N轮原件补打印，新增负载执行0次。
SDK三个SEND_BW的argv/配置、TCP两次业务指标与双端Top热点均已返回；
[复算证据](evidence/20261026-o-readout-results.json)保留行号、身份、原始比例与省略范围。
当前不需要再次全量采集，不要求先重建RPC。

## 1. 第一版基线交付边界

冻结[fbthrift-urma-rpc-v1.json](baselines/fbthrift-urma-rpc-v1.json)，以L的同批16条件×3次作为RPC参考。
生成与校验工具为[baseline_v1.py](../../tools/fbthrift-lab/baseline_v1.py)。冻结不是宣称全部负载优于TCP，
也不是把最新源码称为已测制品；它固定比较对象、配置、计量窗口和已知缺陷，使后续优化可复核。

| 层次 | 当前交付 | 仍保留的限制 |
|---|---|---|
| RPC v1 | L48次完整业务指标、同批TCP对照、制品哈希、合同、实际页型；K同制品功能验收 | L运行时是6dec，不是84c或本次工具提交；没有所有并发的饱和曲线 |
| 已验证调优 | K固定10µs/shared0→1三次对照，单独附录 | 不覆盖L的默认10µs–1ms策略，不能替换L某一格后称同批 |
| M/N诊断 | 84c的功能、callback对照、TCP池对照及热点 | 该版本未运行新的完整16条件表，不与L拼成新版全矩阵 |
| SDK参考 | N六条件×3次；默认order可通信；大块带宽重复性较好 | SEND64吞吐不稳定，默认order不等同RPC OL，目标SDK源码对应未知 |
| Core独立bench | 已有独立库及功能样例 | 规范双机性能工具尚未交付，不以原语或RPC数值填补 |

首版RPC参考可立即使用；SDK SEND稳定性和Core分层测量继续单列。后续更换运行时、协议、负载或线程合同，
生成新的基线版本；保留v1原始数值。前沿方向先选一个明确负载与同版对照，不为每个探针重复整个矩阵。

## 2. 性能表现：中大包获益，小包需要区分并发与CPU代价

下表来自L，均为三次独立中位。方法`serialize_cpu`，client 1 IO、server 1 IO+3 CPU，
闭环异步；C为总在途上限，K为连接数；warmup/measure/drain为2/15/5秒。
URMA为adaptive/timer、batch16/signal16、实际2MiB HugeTLB；TCP不使用URMA arena。

| 负载 / 模式 | QPS | 平均RTT µs | client CPU µs/RPC | 相对同批TCP |
|---|---:|---:|---:|---|
| 64B/C1/K1 TCP | 17591.9 | 56.491 | 7.117 | 对照 |
| 同负载 SEND | 47633.3 | 19.722 | 20.901 | QPS 2.71倍；CPU/RPC 2.94倍 |
| 64B/C64/K4 TCP | 167687.8 | 351.780 | 2.092 | 对照 |
| 同负载 SEND | 75303.5 | 792.812 | 5.130 | QPS仅44.9%；等待与轮询策略需优化 |
| 同负载 WRITE_IMM | 121484.7 | 460.319 | 7.132 | 比默认SEND快，仍低于TCP且CPU成本更高 |
| 64KiB/C4/K1 TCP | 13953.2 | 283.499 | 44.174 | 对照 |
| 同负载 READ | 59097.2 | 60.173 | 16.409 | QPS 4.24倍；CPU/RPC下降62.85% |
| 2MiB/C1/K1 TCP | 185.47 | 5391.713 | 1372.128 | 对照 |
| 同负载 WRITE_IMM | 1364.47 | 730.606 | 345.205 | QPS 7.36倍；CPU/RPC下降74.84% |

全部四传输、P99及范围见[44章](44-20261026-l-baseline-results.md)和冻结文件。
2MiB READ平均RTT741.325µs略高于WRITE，但P99桶约827µs，低于WRITE约1024µs；
不能只按均值选唯一最优模式。小包C1低延迟伴随近一核client成本；小包K4的默认SEND吞吐较低时，
client进程平均用核反而不足一核，不能把两者都解释为CPU已满。

K短timer/shared1相对同批shared0：QPS+7.33%、平均RTT−10.16%、client CPU/RPC−10.11%，
但存在一次9.887ms最大RTT，且实际WR/post由约16降至8.89。保留为明确负载下的可选配置，
不全局启用或将K/L跨轮差额当补丁独立收益。

## 3. TCP编码池：机制收益与业务收益分开

N的两次record与M使用相同84c二进制，1421已补齐双方哈希与metadata；server checkout为2363d10，
它不是运行二进制版本。N每臂只有一次采样运行，不能与M三次无采样control混成四次重复。

| 指标 | N池关 | N池开 | 解释 |
|---|---:|---:|---|
| QPS | 13956.600 | 13817.867 | −0.994%，无吞吐收益 |
| 平均RTT µs | 282.978 | 286.426 | +1.218%；P99桶360.447→372.735µs |
| client CPU µs/RPC | 45.623 | 47.030 | +3.083%，不是稳定回退的统计证明 |
| user / system µs/RPC | 7.313 / 38.310 | 8.079 / 38.951 | 系统态占82.82%–83.97% |
| minor faults / 约15秒资源窗 | 806022 | 1262 | 缺页减少没有同步转成主要CPU成本下降 |
| 错误 / 超时 / 取消 | 0 / 0 / 0 | 0 / 0 / 0 | 两次完整退出，传输校验valid |

池开234414次借用全部归还，峰值5/16，miss/oversize/metadata failure/live均0；保留2MiB数据及8KiB槽内元数据。
M三次control已看到缺页/RPC下降99.909%、QPS近乎不变、CPU/RPC无稳定改善；N与其方向一致。
因此继续默认关闭TCP TX池，保留显式开关，不扩容；也不继续为证明池收益重复采集同一对照。

## 4. 新热点定位：TCP IO线程中的内核复制和收发处理

以下为各端同一cycles事件的self权重，占该端采样进程的事件总量，**不是线程CPU利用率或RTT比例**。

| 函数 | client关 / 开 | server关 / 开 | 对应处理 |
|---|---:|---:|---|
| `__arch_copy_to_user` | 34.69% / 27.38% | 18.36% / 17.82% | 内核向用户缓冲复制；结合源码推断主要涉及TCP接收 |
| `__arch_copy_from_user_opt` | 4.44% / 3.87% | 5.49% / 4.83% | 用户向内核复制；结合源码推断涉及TCP发送 |
| `__skb_datagram_iter` | 2.25% / 4.50% | 7.20% / 6.37% | skb数据遍历及复制调用路径 |
| `__check_object_size.part.0` | 未进入Top8 / 未进入Top8 | 8.26% / 9.65% | 用户访问相关缓冲范围检查 |

两个具名copy函数的互斥self行合计client39.13%/31.25%、server23.85%/22.65%。
这只覆盖已打印的两种copy函数，不能代表全部复制成本；没有逐条调用栈，不能把通用copy函数独占归因于某个调用者。
不能把children及其子函数self再加一遍，
也不能用这里的比例乘M或L的CPU/RPC来构造精确微秒拆解。

server IO线程的self份额约80.92%/80.41%，CPU worker合计约19%；client主IO线程约100%。
第二次server工作从一个CPU worker分散到两个，不能由线程数量变化推断队列更长。
部分Observer线程只见舍入为0.00%的futex/调度样本，不能据其存在认定锁等待主导。
Folly EventBase children约99%/80%说明调用栈归属，不表示事件循环自身花费了这些CPU或墙钟时间。

`nft_do_chain`只在一个client Top8中占2.10%；没有修改防火墙或隔离配置的依据。
若干libc地址仍未解析，不能猜成malloc或memcpy。Top8及Top4线程以外的符号明确省略；
当前足够定位主要成本类别，尚不能解释每一个百分点和每次尾延迟。

## 5. 处理流程与时延拆解

源代码与N热点相符的TCP路径如下，箭头标明同步调用或异步交接：

```cpp
// client IO，同步工作
issue();                       // RTT开始，IDL binary/std::string字段编码到输出IOBuf
RocketClient::scheduleWrite(); // 入FlushManager，之后在IO轮次flush
AsyncSocket::performWrite();   // 非阻塞socket写；仍消耗内核复制/协议CPU

// server IO，同步工作，recv无数据可返回EAGAIN
Parser::getReadBuffer();       // strategy解析器从IOBufQueue取得尾空间
recv(..., MSG_DONTWAIT);       // 内核copy_to_user
parse_frame_and_split_iobuf(); // 帧持有独立引用，可能跨线程存活
enqueue_request_to_cpu();     // 异步交接

// server CPU，同步工作
decode_request();
response.data()->assign(...); // 本负载规定的普通string响应构造
HandlerCallback::doResult();  // 响应编码在CPU线程完成
enqueue_reply_to_io();        // 异步交接

// server IO -> client IO
flush_response();             // socket写
recv_and_decode_response();   // socket读、普通binary解码
complete();                  // RTT结束
eventBase.runInLoop(...);     // 闭环下一轮补发，异步安排
```

入口：[client issue/complete](../../thrift/benchmark/transport_lab/client.cpp)、
[handler](../../thrift/benchmark/transport_lab/server.cpp)、[IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、
[Rocket parser](../../thrift/lib/cpp2/transport/rocket/framing/Parser.cpp)、
[FrameLengthParserStrategy](../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h)、
[AsyncSocket](../../../folly/folly/io/async/AsyncSocket.cpp)、
[响应编码](../../thrift/lib/cpp2/async/processor/HandlerCallback.h)、
[回复交接](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)。本地Folly源码不代替目标动态库版本证明。

URMA将socket数据面替换为注册TX lease→post→CQE、注册RX lease→movable IOBuf；
仍保留Rocket、CPU队列、普通binary对象及其编码写入。当前[UrmaAsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)
不把应用编码写入算作staging copy；RX lease要等最后引用与设备安全条件满足后才能回收。
结构和线程图沿用[26章](26-current-flow-and-load-model.md)。

```text
RTT = client编码/排队 + 请求传输/等待 + server解析/排队/业务/编码
    + 回复交接/传输/等待 + client解析/完成
```

这是定义，不是本轮可相加的测量值。N只有RTT、近似资源窗CPU和独立10秒采样；没有同一请求的各阶段关联。
CPU工作可能与其他请求重叠，排队与睡眠不是CPU。原语t_avg也不是RPC网络区间：参考实现中SEND/WRITE为半往返、
READ为本地完成，目标工具与参考源码同版尚未证明。
N的QPS×平均RTT约3.95，与C上限4接近，可支持闭环在途解释，不能反推出精确队列等待。
本轮无需为了完成首版参考表强行追加全景app打点；以后针对具体交接优化再做同请求阶段采样。

## 6. 优化处理：已采用、保留实验和暂不修改的原因

| 优化方向 | 本轮决定 | 依据与后续验收 |
|---|---|---|
| URMA中大包注册编码、RX借用、WRITE/READ | 作为v1既有能力保留 | L同批收益明确；计数零仅证明适配器范围，不声称整个RPC零分配 |
| 小包短timer/shared1 | 保留K已验证配置，作为独立调优附录 | 均值/CPU改善但尾延迟和实际合批有代价；不跨负载改全局默认 |
| Core同步回调合批 | 默认false，显式能力保留 | M实际命中0，Rocket真实写入在同步范围外；不人为增加凑批等待 |
| TCP TX池 | 默认false，不扩容、不再做完整对照 | M/N机制命中、缺页下降，却无稳定CPU/QPS收益 |
| TCP RX池 | 不把它当移除内核复制的优化 | RX IOBuf跨CPU队列引用；需引用归还、背压及跨线程释放设计，普通池仍有copy_to_user |
| TCP接收零拷贝 | 作为独立TCP实验，不混入URMA v1 | 本地Folly已有TCP_ZEROCOPY_RECEIVE，但Rocket当前callback没有启用，需页池/寿命/回退及目标内核能力验收 |
| MSG_ZEROCOPY发送 | 本轮不启用 | 领先热点是接收copy_to_user；发送完成语义与页寿命变化，需要独立测试 |
| 把serialize_cpu改成echo/EVB或跳过string构造 | 不修改现有负载 | 会同时改变对象、编解码及线程合同，应另建场景，不叫同负载优化 |
| SDK SEND波动 | 只做三次原参数定点复测，补轻量进程资源证据 | 三次argv/实际配置已一致；不再重跑18项或扫描参数 |
| 基线维护 | 交付可复算v1与哈希校验，区分各版本/配置 | 缺项、混制品、采样层混入均拒绝；不靠手工挑最快结果 |

Folly的`TCP_ZEROCOPY_RECEIVE`需要页面映射及fallback缓冲，不能由TCP TX池开启自然获得。
当前默认parser为strategy；已有parser memory resource仅控制另一种allocating策略，直接切换会改变
布局及resize复制，不能声称仅替换分配器。这里没有把可实现的方向当作“不可能”；它们需要独立合同，
不在没有目标兼容验证时更改v1的TCP比较对象。

本章当时只推进归档和SDK定点诊断，没有解决主要URMA性能差距。该工作范围不足以满足用户目标；
后续按49章继续源码分析、局部时延测量、真实Part/WR/post计数及SEND gather候选，不把缺少新profile当作停止研究的理由。

## 7. 下一版怎样验收

专项穿刺只运行相关负载的同版对照；完整替换v1则保留四负载×四传输×三次及同轮TCP。
先验身份、窗口、错误/超时/取消、传输与资源寿命，再比较QPS、平均RTT、P99桶、max、CPU/RPC和保留内存。
所有重复、失败及范围均保留，没有业务SLO时不自动设置5%之类的通过阈值；波动内差异记为未证实。
若修改方法、线程或轮询合同，另立配置版本。新增一次record或BPF只有在具体假设需要时进行，
不作为每轮修改的默认全量步骤。
