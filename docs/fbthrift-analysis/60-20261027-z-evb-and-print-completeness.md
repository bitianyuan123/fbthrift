# 1156-004：EVB写路径、剩余CPU成本和打印完整性

2026-10-27。输入[1156-004](../../tmp_log/20261027/1156-004)，[逐项证据](evidence/20261027-z-results.json)、
[复算](validation/20261027-z-results/README.md)、[源码审阅](validation/20261027-z-transport-review.md)。
旧a8cb制品的EVB两对app和两对record均完成，摘要分页闭合；随后构建流程的31功能摘要通过。
**当前未见新制品的4字节验证＋12control，不能判断描述符池的目标RSS或性能收益。**

## 1. 完成和缺失分别是什么

| 项目 | 1156实际状态 | 后续操作 |
|---|---|---|
| 旧C256 client caller补印 | 4191/4191样本头，解码成功；476空栈，status=partial | 保留有效调用关系；不是缺页，不原样重录 |
| C64 EVB app | TCP/URMA各一次，业务/app/CPU摘要闭合 | 不重采；Top线程明细仍有选择性省略 |
| C64 EVB record | TCP/URMA各一次、四端valid，17961样本，两页闭合 | 不重采；Top之外不是全部明细已打印 |
| 构建后的标准功能 | 22＋7＋2全部passed，missing0 | 不重跑；下一脚本打印31原件核验的双端SHA |
| jobs128再次运行functional | 同目录创建报EEXIST，未开始新31轮 | 保留已有结果；不是先前31功能失败 |
| 新候选reply-retest | 未见执行/打印 | 仅补4字节验证＋12control；原件身份不符则停止 |

`overview complete=true`只代表本次overview选择的摘要完整，不包含制品SHA或完整原始记录。
31功能概要没有打印新SHA，不能直接继承旧a8cb身份。旧制品app/record的两端SHA仍与1055一致。
后续工具同时打印采集状态、摘要完整性、明细省略和证据错误；缺页或可诊断缺项附实际路径/游标的可复制脚本。
打印完整不等于性能分析闭合，见[19.Z](19-performance-diagnostics-workflow.md#z-retest-and-printing)。
按1156原输出回放，record的Top限制省略27个按run/role累计的TID、2247行self符号和3669行children符号。
符号行仅统计已选线程，不能解释为唯一函数数；两类符号行也不能相加解释CPU占比。
这是明确选择的明细裁剪，不需要再次采集；后续仅围绕待验证的函数和调用路径补印。

## 2. EVB性能：额外CPU主要在用户态

C64/K4、64B请求/响应、work0、闭环异步，client1IO、server1IO＋3CPU线程；
方法为`serialize_evb`，仍保留线程配置。资源固定TX/RX/maxParts1040、maxWrites512、slot8192；
URMA SEND/gather8/shared/fixed10µs/active8µs/turn1，与1055对照合同相同。
本表是各一次有仪表的app，不能代替1055三重复control，也不能把差额全部算为仪表影响。

| app指标 | TCP | URMA |
|---|---:|---:|
| QPS | 323432.53 | 246176.00 |
| 平均RTT µs | 183.324 | 218.448 |
| client CPU µs/RPC | 2.259628 | 2.785266 |
| client user µs/RPC | 1.680702 | 2.256259 |
| client system µs/RPC | 0.578925 | 0.529006 |

单位CPU差约+0.525638µs，其中user+0.575557µs、system−0.049919µs。
这修正了把C256 CPU方法中的系统态成本直接套到C64 EVB的解释：此处应优先查用户态传输推进、解析和调度安排。
非零timer成本仍需降低，但当前证据不支持“全部或主要额外CPU来自timer系统调用”。
业务窗client平均消耗约0.731/0.686核，不足以证明client纯CPU饱和；也不能排除单次callback长占用。

1055同方法三重复control的URMA吞吐低24.44%、RTT高20.29%、client CPU高21.76%仍是稳定差距证据。
本轮不新增control，不将单次app读数当成新候选回退或提升。

## 3. 回复交接已消失，等待集中到flush与transport完成

server同请求样本TCP5529、URMA4187，drop0：

| 本地墙钟区间 | TCP µs | URMA µs |
|---|---:|---:|
| replyReady→processEnd | 0.0482 | 0.0530 |
| writeBegin→writeSubmitted | 39.9378 | 61.7134 |
| writeSubmitted→writeEnd | 4.3226 | 15.5072 |
| 六段同请求合计 | 46.3138 | 79.4759 |

EVB直接在IO线程处理回复，跨CPU worker交接确实被移除。
六段总差33.162µs中，提交前差21.776µs、提交后差11.185µs，前四段合计仅差约0.202µs。
局部差主要集中到以下路径：

```cpp
Core::progress(64)
  -> progressWithCompletions
  -> finish / deliver                  // 每16个CQE可推进一次
  -> UrmaAsyncTransport::readDone
  -> Rocket parser / short EVB handler // 同步调用，可含多个RPC
  -> WriteBatcher::enqueueWrite        // writeBegin
  -> EventBase loop callback
  -> WriteBatcher::flushWrites         // writeSubmitted
  -> transport.writeChain / post
  -> CQ completion / writeDone         // writeEnd
```

WriteBatcher interval0仍通过loop callback发送；当前Core、adapter及SharedPollTimer callback未返回时，
flush不能插入任意同步解析点。`pollsPerTurn=1`限制外层progress次数，不限制其内CQE/RPC数；
25µs检查在整次progress之后。SharedPollTimer一次dispatch还可能串行推进多个连接。
这给出需要检验的机制，而不是证明实际每次用满64CQE。

总在途上限64、4连接轮转发出，均匀时约16/连接；没有打印逐连接瞬时在途分布，不能把16当成每连接硬上限。
SG一帧也可含多个RPC。当前没有每progress CQ数量、budget命中率和read callback耗时/bytes分布，
不应直接扫64/32/16并把未命中结果当策略无效。先观察真实返回边界，再用显式预算做单变量对照。
仅把adapter合链阈值16改成1不能保证返回EventBase，反而可能增加parser调用；本轮不采用此修改。

executor wait15.160/13.970µs各自只有1个样本，不能说EVB业务在worker队列排队。
TCP写完成是内核接受，URMA SEND完成含CQE与lease安全回收，提交后差额不是纯网络/设备时间。
不同采样总体的client RTT和server均值不能相减造出网络残差，P99不能相加。

## 4. 热点支持哪些判断

四端record均解码valid，共17961样本。以下是各端原self表的事件权重，不是CPU利用率，也不乘app的CPU/RPC。

| client self分组 | TCP | URMA |
|---|---:|---:|
| kernel DSO | 28.19% | 15.50% |
| `urmalab`字面 | 不适用 | 10.44% |
| SDK DSO合计 | 不适用 | 4.12% |
| `timerfd`字面 | — | 2.81% |
| `malloc` | 4.25% | 2.96% |

URMA server的urmalab8.26%、SDK3.03%、timerfd1.57%、RequestContext7.81%；
CPUThreadPool/ThrottledLifoSem字面权重为0，与EVB移除业务worker交接一致。
URMA client匿名地址仍24.37%，不能自动给未知libc/vDSO地址命名。

URMA server `drive` children72.90%、`progressWithCompletions` children72.21%包含Rocket解析、handler和编码，
不是URMA本体占72%；对应self仅0.37%/0.31%。TCP `processNormalRead` children71.76%同样包含框架业务。
WriteBatcher self TCP0.04%/URMA0.21%不能否定数十微秒排队：等待和执行CPU不同。
`malloc`在两者共有且URMA self份额更低，不能据此宣布URMA staging或注册池回退。

旧C256 caller补印提供具名边：`timerfd_settime ← SharedPollTimer::continueOrArm`242样本，
`malloc ← operator new`222、`malloc ← IOBuf::cloneOneImpl`8。
476空栈和原生符号身份边界使完整事件分母百分比无效；inclusive调用边不能相加。
这些是旧C256路径定位，不是C64 EVB成本百分比。

## 5. 工程修改与下一步

本轮保持C++运行时不变，让已部署描述符候选完成原定对照。主要工程修改是打印和恢复：

- workflow/supplement给出明确摘要状态、Top省略、缺失/解析错误，以及带真实路径/游标的只读命令。
- profile_focus分开输出超预算与调用栈质量partial；超预算给出完整安全引用的重解命令，空栈不引导原样重录。
- 新19.Z一键入口先核验/打印31功能SHA，目录不存在才执行16对；已有完成结果只读打印，失败/中断不覆盖重跑。
- 构建历史脚本在重定向日志前检查目录和日志不存在，避免shell先截断旧日志再触发EEXIST。

[本地验证](validation/20261027-z-integration.json)只证明工具和证据逻辑；本轮没有再次访问测试环境。
下一步16对约206.8秒名义预热/业务，输出不足会打印明确状态和下一条命令，不让操作者猜是否完成。

性能基线继续`not_accepted`：EVB稳定吞吐/CPU差距未闭合，已定位写路径但尚无完整因果归因；
描述符新候选目标内存/性能尚未返回。完成16对后，优先围绕Core→EventBase返回边界和flush开展命中可见的实验，
随后完成同吞吐双端成本、连接/容量扩展、SDK波动和最终制品全负载验收，不再次扩为全景采集。
