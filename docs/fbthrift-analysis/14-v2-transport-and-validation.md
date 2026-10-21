# 14. URMA v2：大块传输、完成与资源寿命

批量提交、选择性 CQE、通知合并、忙轮询/自适应轮询、大块 WRITE/READ、业务 payload 直接编码到注册内存，均属于本轮实现范围。这里替代第 6、10 章早期方案中“先 staging、以后再做直接传输”的实施顺序。真实 UB 双机性能仍以目标环境的原始测量为准。

实现入口：[Core.h](../../thrift/transport/urmalab/Core.h)、[Core.cpp](../../thrift/transport/urmalab/Core.cpp)、[NativeProvider.cpp](../../thrift/transport/urmalab/NativeProvider.cpp)、[UrmaAsyncTransport.cpp](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。

## 14.1 配置、建链与内存布局

```cpp
enum class TransferMode { Send, WriteImm, Read };
// 省略其他配置字段
uint32_t batchSize = 16;       // <= 32
uint32_t signalEvery = 16;     // 每批末尾另强制signal
uint32_t maxParts = 0;        // 0选择txSlots，启动时固定分配
uint32_t sendChunkBytes = 4072;
```

`slotBytes` 是注册输出容量，`sendChunkBytes` 是 SEND 单帧 payload 上限。SEND 的 TX 大槽和 RX 小槽独立计算 stride；WRITE/READ 使用大块目标槽。另有固定控制槽和在途描述符。内存在连接交给 owner EventBase 前分配和触页。

```text
SEND:  [TX large slots][RX small frame slots][fixed control/header slots]
WRITE: [TX serializer output][RX exported write windows][fixed control slots]
READ:  [TX exported serializer output][RX read destinations][fixed control slots]
```

Native 冷路径注册本地 arena；WRITE/READ 再注册需要暴露给远端的窗口，权限限制在相应区域。建链交换固定 160 字节 Endpoint，包含模式、容量、会话代次、Jetty 和 segment/token/window 描述；使用网络字节序，不传 C++ struct 布局。外部控制握手为 `URMARPC2`，旧版本不会被当作新 Endpoint 解析。[TransportFactory.cpp](../../thrift/transport/urma_rpc/TransportFactory.cpp)。

```cpp
// setup executor：可能阻塞，只在冷路径运行
prepare_arena_and_queues();
register_local_arena();
register_exported_window_if_bulk();
exchange_fixed_endpoint_over_control_connection();
validate_mode_capacity_generation_and_rights();
import_remote_segment_and_jetty();
bind_and_prepost_receives();
handoff_to_connection_eventbase();

// owner EventBase：无按请求注册/import
acquire_preallocated_lease();
serialize_into_registered_output();
post_prepared_work();
```

`max_msg_size`、CTP SEND 完整帧上限、`max_read_size`、`max_write_size` 分别核对。MTU 不能当作 WRITE/READ 总长度上限。实现不修改全局 provider 参数或系统库。

## 14.2 批量 post 与选择性完成

```cpp
// 控制逻辑伪代码；实际字段布局见NativeProvider。
for (i = 0; i < batch.count; ++i) {
  wr[i].next = i + 1 == batch.count ? nullptr : &wr[i + 1];
  wr[i].complete_enable =
      (i + 1) % signalEvery == 0 || i + 1 == batch.count;
  wr[i].comp_order = 1;
}
post_jetty_send_wr(batch.head);
```

每个 signaled WR 关联其覆盖的同批前缀。只有成功的顺序完成才释放该前缀。READ 使用相应 fence，不能用后续控制 SEND 的完成提前回收仍被 READ 使用的源。

批尾强制 signal，所以低并发可能仍然每 WR 一个 CQE。这是完成和资源释放的要求，不能为了降低统计比值而让最后一个请求等待下一批。接收 repost 也使用 WR 链。

```cpp
switch (post_result) {
  case Accepted:  keep_all_sources_until_completion(); break;
  case Unposted:  roll_back_only_proven_unposted_work(); break;
  case Uncertain:
    stop_new_posts();
    fail_callbacks_exactly_once();
    retain_dma_resources();
    // bad_wr不是通用的已接受前缀凭证；不重放业务字节。
}
```

错误 CQE 即使对应 unsignaled WR，也必须进入失败路径。重复或不属于有效在途记录的完成不能再次归还 lease。native 通知合并与选择性 CQE 是两个不同控制，见[第 12 章](12-v2-performance-design.md)。

## 14.3 三种传输路径

| 模式 | 热路径数据操作 | 远端信息来源 | 源内存可复用条件 |
|---|---|---|---|
| SEND | 注册大 buffer 子区间与预注册 header 组成 SGE，分片 post | 建链 Jetty | 覆盖所有片段的本地成功完成 |
| WRITE_IMM | header + 注册 payload 两个源 SGE，直接写入既有远端窗口并通知 | 建链 segment/window，运行时计算槽偏移 | 本地写完成；远端窗口复用另需接收方归还 credit |
| READ | offer 携带源 offset、length、source ID、session；接收方直接 READ 到注册 RX 目标 | 建链 segment + 当前 offer | 本地 offer 完成且对端累计 READ 完成确认 |

WRITE_IMM 不在每个大块发送前请求目标地址或申请目标内存。credit 表示可以使用的既有目标窗口，只有上层释放 RX lease 后才能归还；收到 CQE 不等于应用已经用完数据。

```mermaid
sequenceDiagram
    participant S as 发送方 owner EventBase
    participant N as URMA设备
    participant R as 接收方 owner EventBase
    participant A as Rocket与业务
    Note over S,R: 建链已完成窗口注册、描述交换与import
    S->>N: batch WRITE_IMM(header SGE, registered payload SGE, window offset)
    N-->>S: selected TX CQE
    N-->>R: WRITE_IMM notification
    R->>A: movable IOBuf(RX lease)
    A-->>R: 最后一个引用释放
    Note over R: 归还连续已释放窗口的credit
    R->>S: 反向数据header捎带credit；无反向数据时控制帧
```

READ offer 已携带本次读取所需信息，不再查询 descriptor。READ 本身仍有控制发送、远端读取和源释放确认几个阶段，不能描述成与 WRITE_IMM 相同的通信次数。累计确认优先捎带反向消息，没有反向流量时单独发送，保证单向流量能继续。

```mermaid
sequenceDiagram
    participant S as 发送方 owner EventBase
    participant R as 接收方 owner EventBase
    participant N as URMA设备
    participant A as Rocket与业务
    S->>R: OFFER(source offset, length, ID, session, watermark)
    R->>N: batch READ(remote source, registered RX target)
    N-->>R: successful ordered CQE
    R->>A: movable IOBuf(RX lease)
    R->>S: 累计READ完成确认，优先捎带反向消息
    Note over S: offer本地完成且remoteDone，才能复用TX源
    A-->>R: 业务引用释放，复用本地RX目标
```

READ 源释放与接收侧业务释放是两个事件。READ 完成后数据位于本地目标，源可以释放；业务仍可持有本地 RX lease。WRITE 则覆盖对端窗口，须等对端业务释放才可再次使用该槽。

模式由 `--urma_transfer_mode=send|write_imm|read` 选择，双方一致。目前没有按消息长度自动混用三种模式；对比测试分别记录模式和实际 WR 计数。

## 14.4 关闭、错误与隔离

SEND 收到对端 FIN 后禁止新业务发送，只等待本地**已经发布**的 TX WR 完成。
对端读完响应与本地应用取到发送 CQE 不是同一事件，不能在 FIN 到达时直接取消尚未取到 CQE 的成功发送。
正常顺序为本地 TX CQE、write success、EOF；期间保留注册 lease。不向已经发出终止通知的对端补发 FIN 或新业务数据。
未发布完的业务数据明确失败，错误 CQE 仍报错；迟迟没有本地 CQE 时由 adapter 的发送超时终止，未设置时使用 5 秒上限，并沿退役路径保留不确定 DMA 的资源。

Rocket 收到 EOF 时也必须遵守注册分配器生命周期：传输已不可接受新发送，就不再为可选关闭通知申请注册缓冲区；关闭通知分配失败不得越过 `noexcept` 读回调终止整个进程。
这不改变普通业务响应的失败语义，也不采用普通内存/TCP 回退。标准 TCP 半关闭及背压路径保持原有逻辑。
本次现场、源码链路和回归入口见[故障说明](16-two-host-troubleshooting.md#urma-首项完成收发后服务端-bad_alloc--sigabrt)。

正常大块关闭分成 STOP 和 QUIESCED。一个 FIN 不足以证明安全：本地暂时没有工作时，对端仍可能有 READ offer 在途；若 FIN 后继续处理该 offer，会在已宣称停止后发起 DMA。

```cpp
drain() {
  stop_accepting_new_application_writes();
  finish_existing_outbound_data_and_source_release();
  send_STOP(final_stream_offset);
}
on_peer_STOP(final_offset) {
  finish_receiving_and_reading_through(final_offset);
  wait_until_no_data_or_read_flight_remains();
  send_QUIESCED();
  prohibit_all_subsequent_dma_posts();
}
on_peer_QUIESCED() {
  provider.peerQuiesced();
  // 本地QUIESCED完成后，才能完成双方正常关闭。
}
```

取消、超时、设备错误和不确定 post 不会产生远端停止证明。退役线程执行 ERROR/flush/unbind/delete/unimport/unregister；失败的资源闭包保留在有界隔离容量中，不释放仍可能被 DMA 访问的内存，也不重新发请求。

正常关闭使用 adapter graceful 路径，继续驱动 EventBase 直至停止协议结束；客户端性能窗口结束后再做该步骤，单独记录关闭成功/失败。`closeNow()` 是中止路径。业务仍持有的 IOBuf lease 也会延长 arena 寿命。

## 14.5 资源与验证

SEND 2 MiB 以 4072 字节分片，协议开销前需要 516 个接收片段。当前计划以 1024 个小 RX 槽做 C1 功能验证，要求硬件 JFR/CQ 深度允许；不满足时明确记录该计划跳过。WRITE/READ 的 2 MiB 用 4 MiB 槽容纳编码/headroom，并配置较少大槽。

固定容量限制仍存在，超过配置就返回明确容量错误；消除硬编码 16 节点上限不等于无限链、无限并发。容量、连接数、应用持有时间和回调进度共同决定峰值内存。

```text
Core FakeProvider:
  批量/选择性完成/部分提交、SEND分片/WRITE/READ
  credit和源寿命、交叉关闭、重复与错误CQE
Folly + generated Thrift:
  注册输出来源、超过16节点、64KiB/2MiB逐字节校验
  strict adapter、EVB公平性、callback和关闭寿命
Native SDK shim:
  C ABI参数、WR链、操作/权限、moderation、import/cleanup
  不证明真实设备行为与硬件性能
UB server1 + agent1:
  实际native功能、压力、TCP对照和perf/BPF
```

上列是分层验收内容，执行状态以[工程状态](engineering-status.json)及原始日志为准，不能把测试目录存在当作测试已通过。

入口 [run-server1.sh](../../tools/fbthrift-build/run-server1.sh) 继承 Redis 双机环境，运行新功能计划后运行短 TCP/URMA 对比。[v2_plans.py](../../tools/fbthrift-lab/v2_plans.py) 另提供并发扫描、轮询/batch/signal/moderation 消融及应用/perf/BPF 计划。验收检查真实 transport、模式、两端复制计数、错误和完整捕获；缺证据记 unverified。

`send_wrs` 是 Core 所有 TX 提交 WQE 总数，需结合 `write_wrs/read_wrs/control_wrs` 分解；`send_cqes` 同理。`raw_*_bytes` 是传输逻辑数据及控制字节，不能当作 NIC 线上字节或 UB 协议头开销。
