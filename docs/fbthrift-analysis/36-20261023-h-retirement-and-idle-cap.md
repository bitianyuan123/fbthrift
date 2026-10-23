# 36. H轮：双端退役通过，10µs退避上限提高SEND K4吞吐

输入：[1548-016](../../tmp_log/20261023/1548-016)，482行、186392字节。日志入库基点`679aee170b`；本轮只读取返回终端，未访问或修改目标环境。G轮保留在[35章](35-20261023-g-retirement-and-timer.md)。

## 36.1 完整性与版本

工作目录为`/home/bty/fbthrift_diag/retire-final-cap-fDlMFihc`。功能31项、退役6项、control 6项均完成，共43次新执行；481行有`RETIRE_FINAL_CAP_COMPLETE`。功能31由22个v2、7个v3、2个大包组成。退役独立资源验收6/6通过；性能identity/cpu/transport/threads四节全部退出0。

server checkout为`227250e17655dd9ab24a060dd18e937024c9d7f5`且clean。server SHA256为`59d1ad069685052d9d2513d3013ca9613f75ca57f7ef17ec95737b4a847d2fda`，client为`cdb000085bdb8d3e1bad4b44a94514e9a38d0b0c5e10dc1f3fb0a9953012ea36`；退役与control各12份端点身份，无缺失。client无仓库记录，不能把server HEAD当作client独立源码证明。操作者构建`--jobs 128`，不把它写成运行时线程数。

H包含上轮终态观察及metadata空lease优化，不能从H对G差值独立计算metadata收益。G busy仍属a759；H的两个cap使用同一新制品，可直接做本批参数对照。当前没有新app/PMU/record/BPF/OS节，不移用F.2的CPU热点、内存压力或boot窗口。[性能证据](evidence/20261023-h-timer.json)、[退役证据](evidence/20261023-h-retirement.json)

## 36.2 退役：完整观察消除了上轮的不确定性

六个条件每端4连接×5轮，共20次。十二个端点均满足：

```text
retire_completions = 20
retire_notify_fd_empty = 20
connections_active = imported_active_refs = 0
tx_in_use = receive_windows_in_use = 0
quarantined_tx_slots = quarantined_receive_windows = 0
retire_pending_* = 0
async_faults = retire_wait_errors = retire_notify_fd_errors = 0
```

client还有唯一的`after_retirement_wait`快照和`retirement_wait.status=complete`，后台服务待退役数为0；不是只看RPC退出码。

| 模式/pause | client末尾等待，ms | server/client wait调用总数 |
|---|---:|---:|
| SEND/0ms | 573.646 | 76274 / 76272 |
| READ/0ms | 1026.474 | 132011 / 132015 |
| WRITE/0ms | 976.938 | 128087 / 128085 |
| SEND/20ms | 566.446 | 76137 / 76134 |
| READ/20ms | 1042.152 | 134959 / 134956 |
| WRITE/20ms | 988.402 | 129267 / 129265 |

末尾等待是所有worker销毁后的剩余退役窗口，不是每连接建链、关闭或RPC时延，也不能跨两端单调时钟相减。此次证明这六项有限短链测试最终回收；长期连接抖动、长寿命业务引用及故障隔离容量仍需各自验收。

上轮G client没有这个观察阶段，因此G的非零末值应保留为“未观察到终态”；H新结果解决当前版本/场景的验收，不改写G原记录。

### 36.2.1 仍然存在的通知成本

每端wait调用约7.6万或12.8–13.5万，`wait_events == wait_calls`，每次实际只返回1条；调用次数与retire尝试数之比约16。16小批机制生效，但每连接仍需消费几千条通知。`arms=0/cq_wakeups=0`仅属于应用策略，不足以证明驱动从未生成通知。

本地参考SDK bonding实现存在物理wait请求数量为1的路径；参考驱动存在`jfc_arm_mode=0`选择always armed的路径。它们提供核查方向，**尚未证明目标运行模块采用相同值或实现**。下一步仅打印双端实际模块参数与身份，不修改系统参数、卸载模块或重置设备。精确源码依据和限制见[退役审查](validation/20261023-h-retirement/README.md)。

另一个已确认的源码成本是[RetirementService](../../thrift/transport/urmalab/Core.cpp)每次扫描后固定睡眠2ms，即使provider刚消费了一批通知且还有积压。benchmark的1ms观察采样只影响末态观察精度，不决定后台排空速度。按`通知数÷16×2ms`能解释等待量级，不能据此声称每条通知耗时或精确延迟分解。

## 36.3 10µs cap：吞吐提高，唤醒代价也提高

负载为`serialize_cpu`，64B请求/响应，闭环异步，总在途上限64，连接4；每轮2秒warmup及15秒measure。两组各3次，同制品，仅改变两端`idle_poll_max_ns=1000000→10000`；min10µs、spin50/8µs、turn8次/25µs、batch16/signal16保持。下表为逐轮统计的中位，不是合并直方图。

| 指标 | cap 1ms | cap 10µs |
|---|---:|---:|
| QPS | 75,631.8 | 114,114.9 |
| RTT均值，µs | 790.359 | 504.798 |
| P99桶上界，µs | 1081.343 | 679.935 |
| 每轮max的中位，µs | 1726.993 | 5274.158 |
| client近似同窗CPU，µs/RPC | 5.068 | 6.586 |
| client生命周期平均核数 | 0.309 | 0.608 |
| server生命周期平均核数 | 0.632 | 1.013 |
| client业务窗自愿切换 | 111,814 | 568,457 |

QPS提高50.88%，RTT均值下降36.13%，P99下降37.12%，client CPU/RPC增加29.96%。三轮QPS范围分别75,369–76,030和114,006–114,266，无重叠；六轮无业务错误。max没有改善，且单轮极值对偶发调度敏感，不能用P99改善替代所有尾部结论。

client CPU取自应用窗口附近的资源读取，边界偏移约20–58µs；它仍是近似窗口。两端proc约21.5/22.2秒，包含warmup/drain，不能相加或直接除以15秒请求数。所有process major fault为0；本次缺主机OS/PSI/设备队列证据，不能因此宣布主机无压力。

### 36.3.1 时延与线程机制

```text
同一连接的owner EventBase:
  CQ progress → 更新active窗口/turn预算
    → 仍活跃: 有界poll，达到预算后让出到下一轮
    → 无进展且active窗口到期: 安排timer
  timer到期 → 内核唤醒/调度 → EventBase处理就绪事件 → drive入口
    → 消费timerfd → CQ progress → Rocket解帧/业务交接/下一次策略决策
```

原cap1ms下实际请求timer均值：client约89µs、server约74µs；10µs候选两端均精确请求10µs，说明参数真正进入运行策略。观察到的timer迟到均值client约14µs降到5.19–5.82µs，server约19µs降到8.41–9.41µs。迟到的端点是deadline到`drive()`入口，混合内核唤醒、调度与EventBase安排，不能拆成纯网络或纯调度时延。

代价是client timer请求约50.7万→269.7万、server约51.2万→178.0万；client EventBase turn约200万→490万。policy空poll比例仍约98.7%。这些都是4连接寿命累计计数，不能除以15秒RPC数或相加为RTT。

client近似业务窗system CPU中位约1.445→4.541秒，自愿切换约5倍。最忙owner的runqueue累计只有数毫秒，不能据此将每次timer迟到全部归为CPU竞争；睡眠、唤醒及同EventBase事件处理仍须分开。新app阶段没有采集，因此不将504.8µs填入F.2旧阶段表相减，未知残差仍不命名为网络时延。

## 36.4 本轮工程与适用范围

1. **保留已验证参数作为明确配置。** 对已测SEND64B/C64/K4可设置`--urma_idle_poll_min_ns=10000 --urma_idle_poll_max_ns=10000`。不把它推广为全负载默认：真正空闲连接也会频繁醒来，当前未测空闲、多租户及其他消息尺寸的代价。busy保留独立模式。
2. **timer复用策略决策时刻。** `drive()`已为`afterPoll()`读取单调时钟，安排timer时再次读取没有必要。新实现用同一决策时刻生成绝对deadline；保留每poll的时钟读取及turn/spin预算。中间被抢占时已到期timer立即就绪，不再额外推迟一个delay。[实现](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)
3. **后台退役按进展调度。** provider仅在本次实际消耗通知/CQE/flush且仍有积压时报告可快重试；该提示不是DMA安全证明。服务线程保持调用/时间预算和轮转公平性，无进展、错误、peer未静默或外部lease等待仍退避。每次wait先验证FD就绪，最后CQ/flush后的独立判空、ACK、销毁与最后引用合同保留。[Core](../../thrift/transport/urmalab/Core.cpp)、[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp)

第2/3项是H之后的源码修改，本地验证见[清单](validation/20261023-h-integration.json)，目标收益尚未返回。第3项减少固定退避等待，不删除真实通知/ACK工作。32次/250µs预算在两次`Provider::retire()`之间检查；单次retire内部仍可有16次wait/ACK及CQ/flush等调用，预算不是单次provider或SDK调用的硬实时上界。公共Provider接口增加提示，独立SDK及派生provider消费者需一并重建，不承诺旧C++二进制兼容。

快重试会把已有通知处理集中到更短时间，后台CPU及与并行业务的SDK/资源锁竞争仍须实测。六项有限短链终态检查不能替代持续建链、关闭与RPC并发时的容量和尾时延验收。

未直接实现共享EventBase timer、跨连接CQ合并或RPC inflight提示：它们涉及公平性、detach/close、回调重入及等待条件的新合同；现有数字尚不能区分timerfd/read/epoll、SDK轮询和业务交接各自CPU份额。下一项两组定向record正用于作出该决策。未删除SDK锁、改未知libc函数或驱动arm模式，原因是调用/运行身份尚不闭合，而不是忽略已观察到的成本。

## 36.5 下一步：验收新退役调度，采两项定向record

执行[19章I](19-performance-diagnostics-workflow.md)：更新/构建与31功能→双端只读通知参数→六项退役终态→1ms及10µs各一次record。功能和退役失败即停；只回传终态、身份和有界Top8×Top4线程报告，不增加全量OS/stat/BPF或另做六轮control。

record用于解释CPU，不以带采样的QPS替代H control成绩。原F.2 plan仅提供已验证负载和采样合同，新采样绑定当前制品；旧G record不作为10µs路径证据。如果定向record仍无法解释等待，再补单项off-CPU或调用链，不一次扩大所有采集层。
