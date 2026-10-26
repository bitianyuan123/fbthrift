# M 轮能力核对、历史性能结论与两项源码优化

后续结果已见[46章](46-20261026-m-results-and-order.md)：M.1的31功能+12control完成，callback未命中，
TCP池缺页下降但CPU/QPS未改善；SDK默认order成功、显式order3失败。当前执行[19.N](19-performance-diagnostics-workflow.md#n-next)。
本章保留1106分析、初次实现及随后首项bind失败背景；其中默认true是84c历史，当前源码已恢复false。

2026-10-26。新证据是[1106-004](../../tmp_log/20261026/1106-004)的两端帮助与设备能力打印，
没有新增RPC或SDK性能结果。L的48次RPC数据已经完整，K已有共享timer的同制品对照，
F.2保留较早版本的应用阶段与系统证据。本轮据此实现Core回调内提交合并、可选TCP请求编码池；
两项修改已做本地功能验证，目标机吞吐、CPU与尾延迟收益仍待测量。

原计划入口[19.M](19-performance-diagnostics-workflow.md#m-next)包含18对SDK原语与新RPC制品的31项功能及两组各6次control；
首项失败后已改为M.0R有限诊断，M.1独立验证，见第8节。不重跑已完成的L表，不重复帮助查询，
不自动追加全量app、record或BPF。

## 1. 本轮新增证据解决了什么

[M复算证据](evidence/20261026-m-probe.json)与[复核记录](validation/20261026-m-probe/README.md)
保存原文行号、SHA256、原始状态和重新分类结果。两端`urma_perftest`的SHA256相同，
均为`3bafd1548899a3e9fc2d8d5de85ef131945811bac3f8f072bc2e7558a8f67724`。
六个原语命令和19个基线必需选项均已声明；`send_lat --version`不受支持，版本仍为unknown。
旧探针退出2来自版本输出分类，不能解释为设备或通信失败。

```text
已确认：已安装程序可执行；六条件CLI已声明；两端EID和静态能力已返回
未确认：SDK与本地UMDK源码同版；资源创建成功；双机通信成功；SDK性能
下一步：直接复用原probe JSON；首个SEND_LAT/64B同时验证资源创建和通信
失败时：保存两端退出、表头和诊断，停止后续原语；不自动升级SDK或换参数重试
```

两端`/sys/class/ubcore/bonding_dev_0`报告TX SGE=13、远端SGE=31、RX SGE=4，
SEND通用最大消息字段为65536，READ/WRITE最大字段各268435456字节。
这些是静态能力，不是本轮实际资源配置或带宽。没有`bond_mode/bond_level/bw_unit`
帮助声明，不传入这些较新选项，也不据此认定现有bonding设备不可用。
原语的版本、输出单位和统计分母按目标实际打印保留，不能把本地参考源码的窗口或换算
规则直接套到版本未知的目标程序。详细限制见[43章](43-urma-performance-baseline.md)。

## 2. 可以继续使用的性能事实

### 2.1 L：同批四种传输、四个负载点

[44章](44-20261026-l-baseline-results.md)及[完整证据](evidence/20261026-l-complete.json)
给出16条件各3次。下表每格为三次中位数，顺序为`QPS / 平均RTT µs / client CPU µs每RPC`。
各列独立取中位，三次范围不是置信区间。

| payload / 总在途上限C / 连接K | TCP | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| 64B / 1 / 1 | 17591.9 / 56.491 / 7.117 | 47633.3 / 19.722 / 20.901 | 37853.7 / 24.444 / 22.587 | 38320.3 / 24.181 / 25.984 |
| 64B / 64 / 4 | 167687.8 / 351.780 / 2.092 | 75303.5 / 792.812 / 5.130 | 121484.7 / 460.319 / 7.132 | 113000.9 / 500.523 / 6.844 |
| 64KiB / 4 / 1 | 13953.2 / 283.499 / 44.174 | 26936.9 / 136.984 / 24.899 | 52682.3 / 64.392 / 18.137 | 59097.2 / 60.173 / 16.409 |
| 2MiB / 1 / 1 | 185.47 / 5391.713 / 1372.128 | 681.07 / 1422.936 / 529.627 | 1364.47 / 730.606 / 345.205 | 1345.07 / 741.325 / 365.281 |

合同为`serialize_cpu`、闭环异步；client一个IO线程，server一个IO线程与三个CPU worker。
每次预热2秒、测量15秒；URMA为adaptive/timer，idle范围10µs—1ms、每turn最多8次poll/25µs，
batch/signal16。12个URMA条件实际采用2MiB HugeTLB，TCP没有URMA arena。
比较包含传输、缓冲区与轮询策略的组合效果，不能单独归因于协议或大页。

小包C1的SEND平均RTT为TCP约35%，但client CPU/RPC约2.94倍；它用更多用户态工作
换取较短等待。C64/K4的默认SEND吞吐只有TCP约44.9%，WRITE/READ约72.4%/67.4%；
单连接优势不能推广为多连接优势。64KiB READ/WRITE吞吐达到TCP约4.24/3.78倍，
2MiB WRITE/READ达到约7.36/7.25倍；大块直接传输的方向已有应用级证据。

平均值不能取代尾延迟：2MiB WRITE平均RTT略低于READ，但P99桶约1024µs，对应READ约827µs。
小包K4 SEND出现过8.724ms最大RTT。L只有四个离散负载点，不能据此给出完整饱和曲线、
任意连接规模的性能或长期SLO保证。

### 2.2 K：timer成本减少，同时出现批量与调度代价

[K结果](42-20261026-k-results-and-baseline.md)为同一制品、SEND64B/C64/K4、固定10µs，
shared0/1各三次。shared1相对shared0的QPS中位提高7.33%，平均RTT减少10.16%，
client CPU/RPC减少10.11%。system CPU/RPC减少33.47%，user增加5.10%；自愿切换增加74.94%。
shared1单次最大RTT为9.887ms，仍需保留。

同一计数窗口内，client实际WR/post从15.997降至8.887，post/CQE次数增加；
timer settime/read下降，到期续跑计数命中37533。它说明共享调度确实在运行，也说明减少
物理timer调用不保证每类工作都减少。**不能据聚合计数认定即时pump导致了K的全部批量变化，
也不能将空poll比例解释成CPU比例。** 当前未取得同窗完整调用栈、PMU和设备端口数据，
不能确定锁、IRQ、缓存或设备带宽是唯一主因。

K与L的二进制相同，但timer合同不同；F.2是更早制品。三者保留为不同实验，不能混为
重复样本。新Core优化必须在新制品内通过开关0/1比较，不以K/L历史差值记补丁收益。

### 2.3 TCP内存路径有具体候选，但还不能分配全部成本

L的TCP64KiB/C4/K1，client业务窗minor fault为766636、819304、823272，
约3.66—4.05次/RPC；system CPU为35.21—42.25µs/RPC。其他L条件的client minor仅1—3，
major均0。它支持定向检查分配、触页和映射复用；minor fault不是磁盘I/O，不能从数量
直接推导字节流量或将全部fault归因于一个IOBuf。

现有源码已经预构造请求、复用响应string容量，并使用`resizeWithoutInitialization`，
不能把再次添加reserve或去清零当作新收益。请求编码普通IOBuf、RX帧空间和对象物化
仍是不同分配位置；本轮只实现请求编码TX池，以一个局部开关验证该位置的贡献。
TCP2MiB的system CPU约1162µs/RPC，但fault分布不同，不能用64KiB的解释覆盖它。

URMA已打印的adapter copiedTX/RX、pool miss、credit stall和写错误为0，只限定这些计数覆盖
的路径；不等于整个RPC没有分配、序列化写入、缓存失效或内存带宽成本。L没有新的server
同业务窗CPU、主机PSI和UB端口读数，不据此声明主机无竞争或网卡达到线速。

## 3. 当前流程与时延拆解边界

下面是`serialize_cpu`的线程依赖；队列箭头表示交接位置，不表示每个请求都会阻塞。
连接与注册池的准备发生在测量前，图中只展开稳态请求。详细入口见
[26章](26-current-flow-and-load-model.md)、[Core](../../thrift/transport/urmalab/Core.cpp)、
[UrmaAsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。

```mermaid
sequenceDiagram
    participant C as client IO owner
    participant D as URMA设备与远端内存
    participant S as server IO owner
    participant W as server CPU worker
    C->>C: 请求编码到注册TX，Rocket写合并
    C->>D: writeChain → Core.write/pump → postBatch
    D-->>S: CQE可见
    S->>S: poll、顺序校验、RX lease、Rocket解帧
    S->>W: 入CPU executor队列
    W->>W: 参数解码、handler、响应编码
    W->>S: 入IO owner队列
    S->>D: Rocket写合并 → Core.pump → postBatch
    D-->>C: CQE可见
    C->>C: 解帧、响应解码、完成callback、补充请求
    Note over C,S: 每个owner按预算推进；空闲可退避timer；不保证每次跨机请求触发一次timer
```

SEND把协议头和payload提交到接收缓冲区；WRITE_IMM/READ的大块路径有各自的描述、
完成与源内存寿命协议。SEND最大消息、READ/WRITE最大长度、WR数量和RPC payload不是
同一计量对象。序列化直接使用注册内存删除staging搬运，不删除编码本身和业务对象物化。

```cpp
// 负载与观测定义；不能把下面不同总体强行相加。
issue_if(inflight < C);             // 完成后补请求；C是上限，不是恒定平均在途
qps = success_in_window / window;
rtt = request_complete - request_start; // 每个测量cohort请求的wall time
cpu_per_rpc = client_cpu_delta / success_in_window; // 近似同窗，跨线程累计
wr_per_post = lifetime_wrs / lifetime_posts; // 两者同一传输计数窗口
```

`C/QPS`不是实测RTT；CPU/RPC不能从RTT中相减后命名为“网络等待”。executor run包含
解码、handler、编码中的适用部分，不能再与它们相加。timer请求、timer迟到和post完成
各有不同分母；跨连接可重叠，完成也不必等于远端应用已消费。

[F.2 app阶段](34-20261023-f2-performance-and-next.md)
仍能帮助定位工作位置。例如其2MiB WRITE/READ的decode约127/129µs，handler约74/71µs，
encode约101/98µs，executor run约311/306µs。READ server write完成区间约383µs，
WRITE约136µs，client RTT却相近；源内存安全释放边界不能直接视为额外RPC等待。
这些是旧制品、独立app轮和不同抽样总体，不能填进L/K表，不能相减得到当前网络耗时。

后续如果需要可相加的关键路径，应对同一request ID记录同线程阶段、排队和完成，
消除父子区间重叠；跨机先解决时钟关联，或分别报告两机局部span。SDK原语latency/BW
用于给传输层建立参照，不通过`RPC RTT - SDK latency`计算软件耗时。

## 4. 已实现：同批CQ回调中的write合并提交

### 4.1 修改范围与前进条件

此前`Core::write`接受一次写就立即pump；`progressWithCompletions`已经取得的一批CQE
可能连续触发多个read/write callback，每个callback产生新的写，提交便可被拆开。
本轮合并的是**当前Core已经poll到的CQ批中同步回调产生的写**，不等待新请求或凑满batch。
这属于源码可确认的重复提交机会，尚不是K批量下降的因果证明。

```cpp
// Core.cpp的控制流程摘要；异常/关闭和FIN处理见实际实现。
progress_with_completions() {
  pump();                         // 独立write及重入progress仍能立即推进
  poll_and_validate_one_batch();
  previous = defer_callback_pump;
  defer_callback_pump = config.callbackBatchWrites;
  finish();                       // write完成callback
  deliver();                      // read callback；遇FIN前先提交已排队响应
  defer_callback_pump = previous;
  repostReleased();
  pump();                         // 下一次poll、返回或yield之前提交；不另设timer
}
write(data) {
  accept_in_original_fifo_order(data);
  if (defer_callback_pump) {
    ++callback_batched_writes;
    pending_callback_write = true;
  } else {
    pump();
  }
}
```

实现为[Core Config与计数](../../thrift/transport/urmalab/Core.h)、
[Core处理路径](../../thrift/transport/urmalab/Core.cpp)、
[RPC开关](../../thrift/benchmark/transport_lab/TransportConfig.h)及
[实际模式输出](../../thrift/benchmark/transport_lab/UrmaMetrics.h)。
`--urma_callback_batch_writes=0/1`支持同制品对照，默认true；共享timer默认仍false。
该策略不改变池布局、线协议或资源容量，不新增注册、分配和通信次数。

独立write仍立即pump；仅有一个回调也在本批结束提交，不能等到下一次CQE。
重入`progress(0)`也能推进并恢复外层状态。SEND FIN之前提交已排队响应，避免FIN先禁止
发送而丢失前面callback的响应；若pump失败，不再用Draining覆盖Failed状态。
close只取消一次；Unposted保留队列供后续重试，Uncertain不重放且持有源lease，直到provider
退役证明DMA安全。回调接口原有`noexcept`约束不变。

### 4.2 必须单独检查首响应与命中率

**第一个响应会等待同一批中后续同步回调执行完毕，才一起提交。** 不新增EventBase轮次
不等于零等待；callback计算较重、重入或同批工作偏多时，首响应和P99可能受影响。
实际batch仍受配置、空闲flight与接收容量限制，不能保证满16。若Thrift把实际write排到
Core回调之外，本优化可能完全不命中；异步CPU worker的响应并不自动落在此范围。

`callback_batched_writes`仅计接受的非空write中，被省去当场pump、留在上述回调范围内的次数。
嵌套progress、FIN、Unposted都可能拆开提交，因此这个计数不能直接换算为省掉的post、CQE或CPU。
实际`callback_batch_writes`为true且计数为0，是合法的未命中结果，不能据该轮差值给机制记功。

[本地验证](validation/20261026-callback-write-batching.json)包括Release及ASAN/UBSAN，
53个Core场景和28个adapter场景；覆盖单写、8个回调、SEND/WRITE_IMM/READ、完成回调、
重入、关闭、FIN顺序及不确定提交。确定性fake中，8个就绪read callback的8个SEND WR：

| 同一测试程序 | post调用 | signaled WR / SEND CQE | callback_batched_writes |
|---|---:|---:|---:|
| flag0 | 8 | 8 / 8 | 0 |
| flag1 | 1 | 1 / 1 | 8 |

这是机制验证，不是URMA硬件或RPC性能结果。ASAN覆盖Core/adapter对象，链接既有Folly；
既有不确定资源保留用例下关闭LeakSanitizer，寿命与退役另有断言，不能称全依赖泄漏检测通过。

## 5. 已实现：TCP请求编码缓冲区定量复用

[TcpTxBufferPool](../../thrift/benchmark/transport_lab/TcpTxBufferPool.h)通过既有IOBufFactory
接管client TCP请求编码的缓冲区分配。默认`--tcp_tx_pool_slots=0 --tcp_tx_pool_bytes=0`关闭；
试验开为每client IO Worker的16个128KiB槽，即2MiB数据容量。每个connection round重新建池，
分配和逐页写预触发生在该轮测量timeline之前；进程数据池总额限制512MiB。

```cpp
// 每个Worker预分固定池；普通内存，不做URMA注册。
slot = free_bitmap.acquire();
if (!slot || requested_bytes > slot_capacity) throw bad_alloc;
buf = IOBuf::takeOwnership(slot_metadata_pmr, slot_payload, ...);
serialize_request_into(buf);       // 数据、IOBuf节点及SharedInfo的容器可复用
// factory和活动slot各自持有pool；不会常驻clone导致writer看到shared buffer。
release_slot_when_node_and_shared_info_are_destroyed();
```

归还不能只绑定payload free callback：`unshare/coalesce`可能先放弃原data，原IOBuf节点
仍在使用其metadata。实现到PMR deallocate才归槽，并保活pool；跨线程末引用释放、clone
与队列生命周期有测试。池耗尽、请求超槽容量、metadata超512字节均显式失败，不热扩容或回退heap。
metadata计数只含每槽512字节容器，不含全部Slot、vector、控制对象和共享引用开销。

本地验证包括6个池生命周期/并发/队列场景、独立ASAN/UBSAN，以及TCP关闭、开启、双IO线程、
容量不足、槽耗尽5个localhost RPC场景。两种负例退出2，未回退，全部归还且live为0。
故障注入还修复了benchmark异常记账：序列化抛异常时callback析构可能先报告detach，
`issue()`的catch须按active和request ID检查，不能再次完成使无符号active计数下溢。
见[client](../../thrift/benchmark/transport_lab/client.cpp)、
[池测试](../../thrift/benchmark/transport_lab/TcpTxBufferPoolTest.cpp)及
[RPC测试](../../thrift/benchmark/transport_lab/tcp_tx_pool_integration_test.py)。

输出`tcp_tx_pool`记录实际启用、初始化Worker数、获取/归还、miss、oversized、metadata failure、
live、保留字节。计数是该round生命周期，含warmup/drain和退出清理，不可直接除业务窗RPC数；
`peak_live_slots_sum`是各Worker峰值之和，不是同时峰值。

此项只改client请求编码TX，不改TCP RX、server分配或业务string，目标是验证该路径能否
减少缺页和system CPU。不能预先声称消除了L全部minor fault；容量预留也是实际资源成本。
如果开启后fault不变，应转向剩余RX/对象/映射路径，而不是扩大池后继续称优化已成功。

## 6. 其余候选的处理与未改原因

| 候选 | 当前处理 | 继续条件或未改原因 |
|---|---|---|
| Core回调内逐写pump | 已实现，默认开启，有同制品0/1 | 定点验证命中、WR/post、CPU和P99；首响应等待风险必须保留 |
| TCP请求编码分配/触页 | 已实现可选固定池，默认关闭 | 单一64KiB条件验证；不能归因全部fault，也不同时改allocator参数 |
| timer/空poll | 保留已验证实现和原默认 | K已显示收益与代价；没有新的栈或负载证据支持继续盲调预算、扩大busy或删clock |
| 更大batch/更少CQE | 现有batch/signal16不变 | L中K4及2MiB SEND已约15.2/15.64 WR每post；C1无更多就绪写，不能等满批 |
| 删除SDK锁、取消JFCE/通知资源 | 未修改 | 未有同窗锁成本与provider能力证明；通知和不确定DMA退役有安全职责 |
| TCP RX和业务对象池 | 暂不一起改 | TX对照先分离一个来源；RX帧尺寸、别名与异步引用需要独立寿命设计，不能复用还在使用的数据 |
| 共享池继续扩大/免注册所有对象 | 保留现有注册池 | 当前pool miss为0，扩大缺乏收益证据；普通对象并非全部需要设备可见，注册与共享资源另有上限 |
| 多源scatter-gather | 设计与离线probe保留，尚非生产实现 | 当前Native为header+payload两SGE；多源须同时解决part/flight归属、跨slot/frame顺序、lease与错误回滚，不能仅放宽数组长度 |
| 原语SGE对照 | 不混入SDK18 | 目标perftest共同SGE参数受RX4限制，可另做1/2/4；连续内存拆成多SGE不能证明Cornflakes多源免拷贝收益 |
| 免序列化/视图解码 | 后续独立业务原型 | F.2说明物化仍有成本；收益需同时承担IDL/API、别名寿命、可变对象与兼容性约束，不能改变benchmark语义后与原负载直接比较 |
| 规范双机Core基线 | 尚未交付，不冒充完成 | SDK和RPC之间仍缺独立层级；fake功能计数或SDK成绩均不能代替它 |

SG与RPC演进的候选边界见[40章](40-cornflakes-scatter-gather-probes.md)、
[41章](41-rpc-evolution-on-fbthrift.md)。当前生产未交付多源SG，不能把perftest的多个描述符
或离线合法性验证写成Cornflakes方案已使能。未实施的工程项保留为明确交付范围，不用“硬件已支持”
替代数据所有权、错误路径和真实业务验证。

## 7. 初次交付的验证计划（首项失败后按第8节修正顺序）

命令、串行顺序、退出及终端预算见[19.M](19-performance-diagnostics-workflow.md#m-next)。
只需回传终端；原始数据仍保存在目标目录。目标环境空闲且旧runner结束后再执行，避免部署
改变正在采集的制品，或两个负载争用设备。

| 次序 | 数量/合同 | 本轮需要回答 |
|---|---|---|
| SDK原语 | 6条件×3=18对；SEND_LAT64B、SEND_BW64B、READ_LAT64KiB、WRITE_LAT64KiB、READ_BW2MiB、WRITE_BW2MiB | 同已安装SDK与实际选项下的资源/通信和原语结果；保留表头单位、有效参数、两端退出与警告 |
| 新RPC功能 | 双端重建后31项；callback合批默认开启、shared1 | 新制品功能、传输与资源合同；旧K的通过不能替代此次 |
| Core callback0/1 | SEND64B/C64/K4，各3次，固定10µs/shared1，batch/signal16 | 命中后是否减少提交代价；首响应和P99有无退化；同制品只改callback开关 |
| TCP TX池关/开 | TCP64KiB/C4/K1，各3次，0对16×128KiB/Worker | TX池能否降低minor/system/total CPU每RPC，同时保持吞吐、尾延迟与归还 |

SDK工具是[urma_perftest_workflow.py](../../tools/fbthrift-lab/urma_perftest_workflow.py)，
两项RPC对照由[tuning_plans.py](../../tools/fbthrift-lab/tuning_plans.py)的
`--kind callback-batch`和`--kind tcp-tx-pool`生成。SDK18不是SG专项，也没有同窗CPU采样；
不能用其带宽表证明完整RPC零拷贝或找出CPU瓶颈。

同组对照必须校验双端二进制、实际flag、线程/绑核/NUMA、内存模式、负载参数和错误。
同时看QPS、平均/P99/max RTT、client user/system/total CPU/RPC；Core看同窗WR/post与WR/CQE，
TCP池看miss/oversized/metadata failure=0、退出live=0及获取归还一致。旧制品缺字段保持unknown。
三次对照先检查每次值与范围，不能只打印中位，也不能把它称为长期稳定性验收。

若Core计数为0，先定位实际write执行范围；若有命中却P99恶化，只对两臂补同条件app或record。
若TCP fault下降且CPU改善，保留局部收益与固定内存成本；若不变，只补该条件的minor-fault栈、
映射调用汇总或RX/对象分配证据。任何打印超预算只按`baseline_end`补读原目录，不能重跑负载
补终端。没有新的差异或失败证据前，不恢复48条件全景采集。

## 8. M.0首项bind失败后的修正

[原始终端](evidence/20261026-m-sdk-bind-terminal.txt)、[结构化证据](evidence/20261026-m-sdk-bind.json)
和[复算/源码记录](validation/20261026-m-sdk-bind/README.md)保存本轮失败。目标checkout为84c0d0c80e，
原语程序仍为3bafd154…；本轮没有构建/部署RPC新二进制。server已监听控制端口，client启动后
双方返回255，stderr为`Failed to bind jetty: 0!`；执行阶段约0.265秒，无timeout/TERM/KILL。
没有性能表，不能把0/18完成记作吞吐为0；其余17项未执行。

```text
TCP控制连接/资源准备 → import/bind → 数据面post/poll → 统计结果
                           ↑ 本次失败
```

参考源码这行的0是jetty循环下标，实际bind状态/errno未打印。日志只能定位绑定阶段，
不能确认路由、权限、资源、参数或provider哪一层返回错误。双方自动分配2051属于不同EID，
没有据此判断ID冲突的依据；本次更未执行到RPC新合批/TCP池或CQE性能路径。

Redis历史文件`tmp-logs/20261012/2038-011/study.log`具有**相同perftest SHA256**，
复杂配置曾bind失败，随后简化配置成功。成功路径是`-S 127.0.0.1`的localhost，不能替代当前双机。
成功组也有priority7、share_jfr和自动jetty ID提示，所以这些warning本身不构成故障诊断。
历史失败同时改变了order、inline、队列和bond参数，无法凭它单独认定order3是根因。
历史库、provider和当前环境是否一致也没有证明。

本地UMDK参考库将RC默认order0映射OL3；该源码规则不能替代目标未知版本的实际行为。
诊断从最小64B/10000次/inline128开始；第二步仅加order3，第三步恢复正式首项inline0和显式队列。
保持独立端口与相同CPU/NUMA、设备/EID、程序哈希，首失败停止，分别保留配置和结果。
若第一步失败，需要本次PID的provider journal；若仅第二步失败，获得order参数路径敏感证据；
若仅第三步失败，范围是inline/队列组合，仍需隔离。任何一步成功都不自动修改18项基线定义。

这次指南把原语18项成功设为RPC优化验证的硬门禁不合适，现已删除。SDK原语和RPC有不同的
建链参数与资源实现；RPC路径由新制品31项功能独立验收，功能通过才进行两组6次control。
两条实验串行使用设备，各自失败保留，不因perftest失败回滚、禁用或宣称RPC优化失效。
三步诊断、有限journal和后续命令集中在[19.M.0R/M.1](19-performance-diagnostics-workflow.md#m-bind-recovery)。
