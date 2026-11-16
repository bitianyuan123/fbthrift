# 运行配置与资源预算

本页列TransportLab的实际命令行默认值；它们不是所有应用的最优值。定义及转换集中于
[TransportConfig.h](../../thrift/benchmark/transport_lab/TransportConfig.h)、
[client.cpp](../../thrift/benchmark/transport_lab/client.cpp)、[server.cpp](../../thrift/benchmark/transport_lab/server.cpp)。
库层默认与应用默认不完全相同：直接构造FollyTransport可使用event策略，TransportLab/Options默认adaptive/timer。

## 1. C/S与业务负载

| 参数 | 默认值 | 生效端及语义 |
|---|---|---|
| `transport` | `tcp` | 双端；`urma`要求编译时启用，连接后不自动回退TCP重放 |
| `host` / `port` | `127.0.0.1` / `18181` | server监听本机地址；client填写server地址。URMA仍使用此TCP端口交换Endpoint |
| `io_threads` | 1 | 各端分别配置EventBase线程，不是一端线程对一端线程绑定 |
| `cpu_threads` | 1 | server工作执行器；`*_evb`方法仍在事件线程执行 |
| `connections` / `inflight` | 1 / 1 | client全局持久连接数K、在途上限C；均≥client IO线程数，不是每连接并发 |
| `method` | `echo_cpu` | `noop/echo/serialize` × `cpu/evb`；见[测试设计](testing.md) |
| `request_bytes` / `response_bytes` | 64 / 64 | client业务payload长度，两个方向独立，不含RPC或URMA头 |
| `work_iterations` | 0 | client指定handler整数运算次数，不是sleep或固定时间 |
| `iobuf_mode` | `shared` | 两端；echo字段可共享原backing；`serialize_copy`强制将IOBuf内容编码到最终输出，serialize方法使用普通binary |
| `load_model` / `rate_rps` | `closed_loop` / 0 | open_loop需正rate，固定间隔全局到达；C满则计丢弃，不无限排队 |
| `warmup_ms` / `duration_ms` | 1000 / 5000 | client预热/测量；server同名duration默认0，等待信号 |
| `timeout_ms` | 2000 | client单请求超时，包含排空等待；超时不授权提前释放DMA源 |
| `verify_payload` / `verify_request` | false / false | client响应/server请求逐字节校验；功能测试打开，性能对照保持两臂相同 |
| `max_connections` / `max_requests` | 128 / 4096 | server业务准入；与库退役容量不是同一计数 |
| `max_request_bytes` / `max_response_bytes` | 1048576 / 1048576 | server允许的请求/预建响应上限；2MiB实验须同时调大 |
| `max_work_iterations` | 100000000 | server业务工作上限 |
| `connection_rounds` / `connection_round_pause_ms` | 1 / 0 | client同进程建链→负载→排空→关闭循环；暂停在测量窗外 |
| `tcp_tx_pool_slots` / `tcp_tx_pool_bytes` | 0 / 0 | client普通内存编码池；必须同时为正且transport=tcp；按IO worker分配，不是URMA注册池 |

客户端把连接与请求槽按商和余数静态分配给IO线程，在本线程连接间轮转。没有空闲槽跨线程借用。
`C/K`只是平均值，不构成每连接固定窗口。[架构中的负载模型](architecture.md)说明对CPU和Little定律的影响。

## 2. 设备与传输方式

| 参数 | 默认值/范围 | 必须满足的条件 |
|---|---|---|
| `urma_device` | 空 | URMA必填，各端使用本机真实设备名 |
| `urma_eid_index` | 0 | 各端本地EID表索引，不是远端EID值 |
| `urma_library` | `liburma.so` | 动态加载路径；建议实验固定绝对路径及哈希 |
| `urma_tp_type` | 0 | 0 RTP、1 CTP；与设备priority mapping匹配 |
| `urma_bonding` | `none` | `standalone-iodie`要求CTP及SDK相应能力；不是修改全局驱动设置 |
| `urma_transfer_mode` | `send` | `send/write_imm/read`，建链固定，两端一致；不按消息大小自动切换 |
| `urma_strict_zero_copy` | false | true拒绝需要staging的输入；不能消除普通编码写入、对象物化和小metadata移动 |
| `urma_send_chunk_bytes` | 4072 | SEND单帧payload上限；当前CTP连同24字节流头受4096字节限制 |
| `urma_send_gather_parts` | 1，范围1–12 | 同一write内已有Part的SG聚合；WRITE/READ须为1。设备实际SGE上限须≥1+N |
| `urma_batch_size` | 16，范围1–32 | 单次post WR上限；不等待满批，不等于实际平均批量 |
| `urma_signal_every` | 16，范围1–32 | 选择性发送完成周期；每批尾部仍signaled，不能删除尾CQE破坏回收依据 |
| `urma_callback_batch_writes` | false | 合并本次CQ回调内新增write的即时pump；不覆盖所有Rocket FlushManager批量 |

Endpoint携带版本、模式和资源布局等信息，兼容检查以库`Core::connect`/`NativeProvider::connect`为准。
device名称、EID index和库路径允许各端不同；不能据此放松mode、slot/window及协议版本检查。
普通URMA SEND只需本地注册源，不导入远端数据segment；WRITE/READ另有远端段与范围权限要求。
见[设计中的建链和三种数据路径](transport-design.md)。

## 3. CQ推进与事件循环

| 参数 | 默认值 | 意义与成本 |
|---|---|---|
| `urma_poll_mode` | `adaptive` | event等待CQ通知；busy有界轮询并让出事件线程；adaptive活跃轮询后转空闲策略 |
| `urma_idle_fallback` | `timer` | adaptive空闲时选择timer或event；仅event路径订阅CQ通知 |
| `urma_spin_ns` / `urma_min_spin_ns` | 50000 / 8000 | 自适应活跃窗口上限/下限；active/min关系必须有效 |
| `urma_polls_per_turn` | 8 | 每轮Core::progress调用次数上限，不是CQE数或RPC数 |
| `urma_poll_turn_ns` | 25000 | 一轮时间预算，在调用返回后检查，不能抢占SDK内部阻塞或业务回调 |
| `urma_idle_poll_min_ns` / `urma_idle_poll_max_ns` | 10000 / 1000000 | 空闲timer请求区间；请求延迟不是实际唤醒时间 |
| `urma_shared_poll_timer` | false | 同EventBase共享timerfd；不共享CQ，也不跨EventBase调度 |
| `urma_shared_timer_dispatch_limit` | 16，范围1–16 | 每次共享timer回调派发的连接owner数；同EventBase配置必须一致 |
| `urma_yield_after_rx` | false | RX交付后可让出至下一轮；可能改变吞吐/延迟取舍 |
| `urma_cq_moderation_count` | −1 | −1保留provider默认，否则0–65535，配置值不等于观测IRQ次数 |
| `urma_cq_moderation_period_us` | −1 | 同上，时间单位微秒，不与ns参数混用 |

```cpp
// 示意：不能把JFCE通知当作POSIX socket数据可读。
progress(budget);
if (policy_requests_event_wait()) {
  core.arm();
  progress(budget);       // arm之后重查，封闭漏唤醒窗口
  if (still_no_work()) wait_for_notification();
}
// 通知就绪：由SDK wait/ack通知，再poll CQ；不read(JFCE fd)。
```

busy不是独占CPU线程永不退出的无限循环。timer策略不订阅CQ fd也不能证明硬件IRQ为零。
当前性能证据支持按负载比较轮询参数，不支持将单个小包工作点设置为全局默认；
尤其`dispatch_limit=1`的尾时延回退已被测到，见[性能分析](performance.md)。

## 4. 池、注册及连接资源

| 参数 | 默认值 | 容量对象 |
|---|---|---|
| `urma_tx_slots` / `urma_rx_slots` | 64 / 64 | 每连接TX租约额度、RX槽数 |
| `urma_slot_bytes` | 65536 | payload槽容量，实际编码还需headroom/metadata/框架头 |
| `urma_max_writes` | 64 | 并发write操作描述符，不等于RPC并发 |
| `urma_max_parts` | 0 | 0取tx_slots；单write Part上限；当前总Part池有界，不按maxWrites×maxParts全矩阵分配 |
| `urma_process_pool` | false | true启动前显式预热共享注册arena/context；不代表共享连接队列/CQ |
| `urma_pool_tx_slots` | 256 | 共享池总TX槽，仍受每连接额度限制 |
| `urma_pool_rx_windows` | 64 | 同时保留的连接RX/control窗口 |
| `urma_pool_max_bytes` | 1073741824 | 进程注册池上限，不包含所有业务堆、IOBuf元数据、队列或SDK内存 |
| `urma_pool_import_cache` | 256 | 有界远端segment导入缓存；活跃引用不能随意驱逐 |
| `urma_max_connections` | 128 | 退役服务准入容量，覆盖准备中、活动和仍保留资源的连接 |
| `urma_prepared_connections` | 0 | 未绑定Core储备数；命中仍需hello/import/bind/prepost，不是已连会话池 |
| `urma_retirement_wait_ms` | 0 | client最终控制线程观察退役预算；仅process_pool开启且prepared为0时可用 |
| `urma_memory_mode` | `system` | system / hugetlb / prefer_hugetlb；最后者失败可回退，必须记录实际页型 |
| `urma_hugepage_bytes` | 0 | 0读主机默认；仅大页模式可非0，不能默认所有机器都是2MiB |

对应实现：[ProcessMemoryPool](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/ProcessMemoryPool.cpp)、
[MemoryLayout](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/MemoryLayout.h)。

```text
wire_header = 24 bytes; control_bytes = 64 bytes
align64(n) = (n + 63) & ~63
TX_stride = align64(slot_bytes + wire_header)
RX_stride = align64((SEND ? min(slot_bytes, send_chunk_bytes) : slot_bytes) + wire_header)
RX_window = rx_slots × RX_stride
control_window = control_bytes × (tx_slots + rx_slots)
TX_bytes = pool_tx_slots × TX_stride
RX_offset = (WRITE_IMM ? align_up(TX_bytes, 4096) : TX_bytes)
logical_pool = RX_offset
             + pool_rx_windows × (RX_window + control_window)
```

WRITE_IMM的RX起始按4096字节注册权限粒度对齐；此粒度不同于OS页或HugeTLB页。
实际映射按页型取整，另有元数据和设备资源，不能把logical_pool当RSS总量。
连接储备、活动和退役窗口总数必须留在pool_rx_windows与retirement容量内。
准备池miss不应现场创建替代资源；扩容/注册/触页属于冷路径。
默认值组合不保证任意C/K/大payload能通过；按实际编码上界、已就绪Part及未完成写数计算，再观察miss/credit-stall。

## 5. 打点和测量开关

| 参数 | 默认值 | 用法 |
|---|---|---|
| client `sample_every` / `max_samples` | 0 / 100000 | 0关，1全采，N>1按可复现hash约1/N；上限按IO worker，不保证每N个恰好一个 |
| server `enable_observer` / `sample_every` | true / 1000 | 健康计数与时序抽样；control显式设置false/0，只将sample_every置0仍保留健康计数 |
| server `observer_records` | 0 | 同请求阶段时间戳预留条数；0不保存此明细 |
| server `profile_every` | 0 | 生成processor的decode/encode抽样；不等于perf采样频率 |
| server `profile_contexts` / `profile_records` | 4096 / 100000 | 并发抽样上下文/保存条数；不足时记录丢弃 |
| server `scheduler_sample_every` | 0 | 执行器任务与IO loop抽样 |
| server `transport_records` | 4096 | 预留连接传输快照数；连接循环可能超限 |
| `run_id` / `output` | manual / stdout | 各端身份和结果目的地；运行结果默认机器格式，不是待提交文档 |

control、app、perf-stat、perf-record和BPF分轮执行。把额外打点打开的结果与无采样对照混算，会把仪表成本当成传输差异。
每次保留实际参数、样本cap/drop、成功/错误/超时/取消和窗口边界；完整性标记不通过时不填零。
