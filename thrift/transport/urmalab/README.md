# URMA AsyncTransport：代码、合同与验证边界

本页描述 2026-10-21 的实现，验证状态于 2026-10-22 核对。`Core`、`UrmaAsyncTransport` 和 native provider 已支持 SEND/RECV、WRITE_IMM、READ、批量提交、选择性成功 CQE，以及可选的进程级注册池。改前 ARM/UB 双机已有功能、重复基线和 319 次全景执行完成记录；最新槽位管理优化仍待目标机复测。FakeProvider 与 SDK ABI shim 的结果不能用作 TCP/URMA 性能比较。

当前状态见 [工程与性能上下文](../../../docs/fbthrift-analysis/CURRENT_STATE.md)，续测入口见 [全景性能采集](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md)；首次环境准备见 [双机操作](../../../docs/fbthrift-analysis/16-two-host-workflow.md)，进程池、短连接和内存预算见 [第 15 章](../../../docs/fbthrift-analysis/15-process-pool-and-short-connections.md)。旧 `validation/local-20261020.*` 只记录当时版本，不代表当前源码已完成真机验收。

## 1. 当前能力与默认值

| 能力 | 实现与边界 |
|---|---|
| 预分配、预触页、预注册 | 私有 arena 或进程池；耗尽时失败/背压，不在业务发送路径临时 register |
| SEND/RECV | 大注册槽直接以 SGE 切片发送；`sendChunkBytes` 与注册槽容量分离 |
| WRITE_IMM | 建链交换远端 RX window；按信用写入，接收 CQE 通知后交付注册槽 |
| READ | 建链导入 TX 段；offer 含源偏移、长度、session；完成后累计 ACK，源 lease 在确认前保留 |
| 链式 WR 批量提交、RX 批量重投递 | native 调用真实 `urma_post_jetty_send_wr` / `urma_post_jfr_wr`，每批尾强制 signaled |
| event / busy / adaptive CQ 轮询 | 已实现；event 路径 poll-arm-poll，adaptive 可选 timer 或 event 退避 |
| CQ notification moderation | 显式配置 `urma_modify_jfc`；设备拒绝时失败，不能把请求参数当作实际 IRQ 数 |
| 注册 IOBuf 与元数据池 | 独占、同 transport factory 的 IOBuf 可以直接引用注册源；borrowed/shared 输入仍复制或 strict 拒绝 |
| 进程级 context、注册段、remote import cache | 显式使能；TX 全局按需借用，RX/控制区按连接租借固定窗口 |
| prepared connection pool | 可预备尚未绑定的队列；不能提前 import/bind 未知远端 Jetty |
| HugeTLB arena | 私有/进程池均已支持显式大页、预触页、预算与回退；实际页型已在部分硬件运行记录中确认 |
| 共享 CQ/JFR/Jetty、动态缩放 RX window、自动 NUMA 节点策略 | 尚未实现；当前队列仍连接独立，内存遵循进程的 NUMA 策略 |
| TCP/URMA 性能收益 | 改前双机已取得按负载区分的结果；不能宣布所有负载均获益，最新优化的硬件收益仍待复测 |

实际默认值来自 [Core.h](Core.h)、[PollingPolicy.h](PollingPolicy.h) 和 [TransportConfig.h](../../benchmark/transport_lab/TransportConfig.h)：

```cpp
Config{
  .txSlots = 64, .rxSlots = 64, .slotBytes = 65536, .maxWrites = 64,
  .transferMode = TransferMode::Send,
  .batchSize = 16, .signalEvery = 16,
  .maxParts = 0,          // 0 -> txSlots；不是固定 16 个链节点
  .sendChunkBytes = 4072  // 另加 24 B wire header
};
// RPC factory / benchmark 默认：adaptive，idle fallback = timer。
// 直接调用 UrmaAsyncTransport 构造且不传 polling 参数：event。
// benchmark 默认：process_pool=false, prepared_connections=0,
// strict_zero_copy=false, CQ moderation=-1（保留 provider 默认值）。
```

## 2. 构建与验证

从仓库根目录执行；不依赖其他项目目录：

```sh
python3 tools/fbthrift-build/build.py --prepare-only
python3 tools/fbthrift-build/build.py --lab --urma \
  --urma-include /absolute/path/to/deployed-sdk/include \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client

# 独立 Core/native 测试不需要 Folly。
cmake -S thrift/transport/urmalab -B build-urmalab \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo -DURMALAB_NATIVE=ON \
  -DURMA_INCLUDE_DIR=/absolute/path/to/deployed-sdk/include
cmake --build build-urmalab -j2
ctest --test-dir build-urmalab --output-on-failure
```

`build.py` 同时支持仓库根源码和历史 `ROOT/fbthrift` 布局。离线准备可传 `--dependency-cache /path/to/prepared/deps --offline`。真实 provider 经 `dlopen(NativeConfig::library)` 加载 `liburma`；没有链接 Redis、datasystem 或 ubsocket。缺设备、缺符号或能力不匹配会失败，不自动改为 TCP，不重放不确定的 RPC。

| 测试 | 覆盖范围 |
|---|---|
| `urmalab_core_test` | 排序、批量/选择性 CQE、SEND 分片、WRITE/READ、协议错误、DMA lease、关闭 |
| `urmalab_process_pool_test` | 全局 TX 借用、窗口保留、并发分配、隔离容量 |
| `urmalab_polling_test` | 轮询预算、退避、状态转换 |
| `urmalab_transport_test`（需 Folly） | serializer/factory、IOBuf、EventBase、graceful close、回调重入 |
| `urmalab_native_load_test` | 缺库/缺符号/非法策略拒绝 |
| `urmalab_native_api_test` | 真实 SDK ABI 结构、WR 链、opcode/flags/SGE、注册/import 次数、缓存与异步事件路由；使用测试 `.so`，不模拟设备 DMA |

测试使用显式检查，`-DNDEBUG` 不会删除 connect 等步骤。ASAN/UBSAN 证据按具体构建记录；不能据模块测试宣称生产 provider、固件和未插桩的 Folly 静态依赖也已验证。

## 3. 建链、线程与池

[TransportFactory](../urma_rpc/TransportFactory.cpp) 在控制执行器准备和导入资源，握手完成后交给 owner EventBase。共享池路径的调用关系如下：

```cpp
auto memory = std::make_shared<ProcessMemoryPool>(poolConfig);
auto nativePool = std::make_shared<NativeProcessPool>(nativeConfig, memory, importLimit);
nativePool->prewarm();  // 进程启动冷路径：context + 注册段；不创建每连接队列

auto core = std::make_unique<Core>(
    queues, makeNativeProvider(nativeConfig, nativePool), memory);
// cold: create JFC/JFR/Jetty; lease RX window; exchange Endpoint once;
//       import remote segment if cache misses; import/bind remote Jetty; prepost.
core->connect(peerEndpoint);
// owner EventBase: bindOwner(), progress(), write/read callbacks.
```

[ProcessMemoryPool](ProcessMemoryPool.h) 中连接 `txSlots` 是配额；TX payload 槽在序列化/发送实际需要时从全局位图借用。RX 与控制区为连接保留固定窗口；空闲窗口仍是预分配常驻容量。WRITE 的 peer credit 指向该固定窗口，不需要每 RPC 请求远端地址。READ offer 使用实际全局 TX 偏移，不能按连接本地槽号重算。

[NativeProcessPool](NativeProvider.cpp) 共享一个 context、一个全 arena 的 local segment，以及 bulk 模式的一个导出段。remote import cache 按本地 context、peer poolEpoch、完整段描述、token 和权限匹配；连接 session 与窗口偏移不在缓存键中。缓存命中只增加活跃引用；miss 在冷路径 import，空闲条目有界保留。metadata 短锁与 SDK miss 锁分开，慢 miss 不挡住已有条目的 hit；异步事件分发使用独立的成员锁，ACK 时不持该锁。

共享池仅用于同一受信应用/权限域。整段硬件访问权大于单连接窗口；软件 range 检查不是跨租户硬件隔离。异常连接的旧窗口和仍可能被访问的 TX 源不能重新分配给其他连接。

`RetirementService` 在连接准备前预留容量，后台退役。设备退役成功后，外部 IOBuf/factory 仍持有 `Resources` 时，窗口和名额继续保留。池耗尽不能用临时 malloc/register 绕过预算。服务与 NativeProcessPool 应由进程持有，不能逐请求构造/销毁。

## 4. wire、批量提交和大包

外层协商魔数为 `URMARPC3`；[Endpoint](Core.h) 固定 160 B，字段显式大端编码：

```cpp
// 0..63: magic/version=3, Jetty EID/UASID/id/token, slot/rx count,
//        TP/priority, headerBytes, transferMode, per-connection TX quota
// 64: session (u64)
// 72..119: exported segment EID/UASID/attributes/base/length/token id/token
// 120: stride (u64); 128: sendChunkBytes (u32)
// 132: poolEpoch (u64)
// 140: receiveWindowOffset (u64); 148: receiveWindowBytes (u64)
// 156: reserved (u32)
```

SEND 不导出数据段。WRITE 导出 RX 区，post 前检查连接 window 范围并加 window offset；READ 导出 TX 区，按整个导出段边界验证 offer。握手内已有完整描述，cache miss 不需要额外询问远端句柄。

```cpp
wr.next = next_wr_or_null;
wr.flag.bs.place_order = 2; // strong order
wr.flag.bs.comp_order = 1;
wr.flag.bs.complete_enable = interval_boundary || batch_tail;
wr.flag.bs.fence = transferMode == TransferMode::Read;
// SEND / WRITE_IMM: header + payload, 1..2 local SGEs
// READ: remote source SGE -> local destination SGE
```

每批不超过 32 WR，默认 16；成功尾 CQE 覆盖有序成功前缀，错误 CQE 或部分提交不据此释放未知 DMA 源。每批尾强制 completion，低负载不等待未来批次来释放资源。native post 错误分类为 `Uncertain`，不将 `bad_wr` 当作通用已接受前缀，也不重放。

SEND 的 24 B 帧头包含 magic、payload length、字节流 offset 和 flags；bulk 控制复用同样 24 B 前缀，低 8 位为 type、高 56 位为累计 credit/ACK watermark。READ offer 为 48 B。逻辑传输字节计入这些头和控制帧，但不含 UB 设备协议头，不能当作 NIC wire bytes。

```cpp
sendFrameBytes = min(slotBytes, sendChunkBytes) + 24;
require(sendFrameBytes <= cap.max_msg_size);
if (tpType == CTP) require(sendFrameBytes <= 4096);
require(writeBytes <= cap.max_write_size); // 不使用 SEND 的 max_msg_size 限制 WRITE
require(readBytes <= cap.max_read_size);
```

大注册槽可以切成多个 SEND WR，无需先复制到小槽；RX SEND 槽则按小帧容量分配。大 RPC 被 parser/业务持有时可能同时占用数百 RX lease，必须按编码后字节数和在途数配置 RX 槽。`maxParts` 是冷分配的 IOBuf 链节点预算，不是 SEND 帧数；`slotBytes` 仍限制单次 factory 分配容量。2 MiB 业务还需要编码和 headroom，不能把恰好 2 MiB 的槽当作充足容量。

[NativeConfig](NativeProvider.h) 默认 priority=255，按设备 TP 映射选择。`bonding=standalone-iodie` 要求 CTP，通过 `urma_set_context_opt(..., URMA_OPT_AGGR_MODE, STANDALONE)` 配置新 context；不修改系统全局设置。`none` 不隐式接受 bonding 设备。SDK 头、运行库、设备能力与实际选中 priority 必须在目标机记录。

## 5. WRITE_IMM、READ 与关闭

[Core::pumpBulk](Core.cpp) 的主要依赖如下：

```text
WRITE_IMM:
  reserve credited RX slot -> post WRITE_IMM -> local CQ releases DMA source
  remote CQ -> validate generation/header -> deliver RX lease
  last RX lease release -> cumulative credit -> permit remote slot reuse

READ:
  hold immutable source -> SEND offer(offset,length,sourceId,session)
  peer reserves RX target -> post READ -> successful READ CQ -> publish target
  cumulative READ ACK -> source lease may be released
```

WRITE notification WQE 和 RX 数据槽是两种资源。接收通知长度可以为零；真实 payload 长度以受边界和 generation 约束的窗口头为准。READ 的本地 offer SEND completion 不能证明对端读完；源必须等 READ ACK。READ 增加 offer→READ 的依赖阶段，不能宣称与 WRITE/SEND 有相同通信次数。

credit/ACK 优先随已排队反向数据捎带；没有可捎带数据时发送显式控制帧，计数中保留。固定窗口、慢消费者和不覆盖未消费数据的条件下，不能同时承诺无限单向发送且永不发送反向反馈。

```text
bulk graceful close:
  stop new writes -> drain accepted local work -> SEND STOP
  receive peer STOP + process all accepted data/offers + drain READ/DMA
  -> SEND QUIESCED -> receive peer QUIESCED -> allow exported-memory retirement
```

STOP 之后仍可能收到对端先前的 READ offer，因此 STOP 不等于对端不再访问内存。SEND-only 使用自身 FIN 流程；`closeNow()` 是中止，不伪造 graceful 成功。超时、空 CQ、TCP EOF 或本地 queue delete 都不能单独证明对端已停止访问导出的段。

## 6. IOBuf 所有权与复制边界

```cpp
auto factory = transport->getIOBufFactory();
client_options.setIOBufFactory(factory);
auto output = (*factory)(requiredCapacity); // bounded preregistered slot
serialize_into(output);
transport->writeChain(callback, std::move(output));
```

注册源直发要求同一 transport factory 的合法范围、独占 IOBuf、链节点数不超过配置 `maxParts`，且没有要求归还原对象的 ReleaseIOBufCallback。headroom/trim 后的切片保留原槽 lease。普通 borrowed `write/writev`、共享 clone 和其他来源 IOBuf 使用 staging；strict 模式拒绝需要 staging 的写入。注册只解决设备可寻址性，不能阻止调用者在错误回调后改写借用缓冲。

[MetadataPool](UrmaAsyncTransport.cpp) 冷分配 IOBuf/SharedInfo 的 PMR 存储，跨 CPU 线程释放时保留 pool 所有权；耗尽不退回普通堆。client 和 server serializer/Rocket framing 已接 factory。普通 binary 序列化仍需把业务对象内容写入最终注册输出；复杂 IDL 解码、压缩、共享 clone 及业务对象转换也可能复制，不能把 transport 的零 staging 当作整个 RPC 无复制。

movable RX callback 接管注册槽；非 movable callback 仍有计数的 memcpy。应用持有 IOBuf 就占用 RX 容量，消费完应及时释放。共享池 TX 槽在 completion/READ ACK 尚不能证明安全时标为 retained，不能因 Core/IOBuf 析构直接返池。

## 7. EventBase、CQE 与异步错误

CQ poll、协议状态和 read/write/EOF 回调仍在 owner EventBase，不增加每次 CQE 的跨线程交接。[PollingPolicy](PollingPolicy.h) 选择：

```text
event:    bounded poll -> arm JFC -> mandatory CQ recheck -> wait JFCE
busy:     bounded poll -> yield to next EventBase turn; 不 arm JFC
adaptive: active polling budget -> timer backoff 或 event fallback
```

RPC 默认 adaptive/timer；空闲时仍按退避计时器探测，不能使用旧版“无事件 pollCalls 永不增长”描述这个默认值。轮询有每 turn 次数和时间预算，timer 请求延迟与实际 wakeup 延迟分别记录。CQ moderation 只影响通知策略，不等于每 CQE 都增加某个固定时延。

JFCE 使用 `urma_wait_jfc(..., timeout=0)` / `urma_ack_jfc()`，不是普通 eventfd。跨线程 RX lease 释放另用合并 eventfd；常规空 CQ 轮询不逐次读空 eventfd。共享 context 的 async fd 由一个后台线程消费/ACK，队列 `user_ctx` 把故障路由到连接的通知 eventfd；连接 CQ 仍各自独立。

已知 async 消费线程不可恢复退出时，`asyncConsumerDead` 阻止后续 SDK delete/unregister，并保留资源。该检查不能取消已经进入 SDK 内部等待的调用；若删除期间发生设备/async 故障，是否有界返回仍取决于驱动合同。正常关闭、队列 flush/delete 和共享池最终注销都必须在真实设备上验证。

## 8. 观测和真机验收

[Counters](Core.h) 记录业务字节、逻辑传输字节、WR/CQE、批量/选择性 CQE、WRITE/READ bytes、offer/ACK、credit stalls、复制、池耗尽、RX 扫描、轮询与错误。[NativePoolSnapshot](NativeProvider.h) 另外记录实际成功 context/register 次数、import 调用/成功次数、cache hit/miss/eviction/failure 和当前引用。

`Core::registrationCalls` 不是驱动注册次数；`NativePoolSnapshot::registeredBytes` 包含 local 段与导出段的重叠注册长度，也不是物理 RSS。cache miss/failure 还包含容量拒绝；`importCalls` 才是实际 SDK import 调用数。

目标机复测与能力扩展重点验证；已有覆盖见[全景结果](../../../docs/fbthrift-analysis/22-panorama-results-and-optimization.md)：

1. 两端 SDK/运行库/设备能力、CTP/RTP 与 priority，以及批量、选择性 CQE、WRITE/READ 实际行为。
2. poll-arm-poll、notification moderation、异步事件 ACK、RX 耗尽与 RNR/credit 背压。
3. 同进程连续短连接的注册/import计数、graceful close、最后 lease 释放和窗口复用；不能每轮重启进程后宣称 cache 命中。
4. 大包 SEND RX lease 预算、WRITE/READ 的源/目标寿命、异常断链和隔离资源上限。
5. 相同 CPU/NUMA 预算下的 TCP/SEND/WRITE/READ 吞吐、时延拆解、CPU/request、RSS、调度与 syscall/IRQ 证据。

当前续测命令、计划和证据目录以 [第 19 章](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md) 为准。

## Arena allocation policy

`Config::memoryMode` selects `System` (default), `HugeTlb` (required), or
`PreferHugeTlb` (recorded allocation fallback to System). `hugePageBytes=0`
resolves the host default; it never assumes 2 MiB. `ArenaMemory` owns allocation,
prefault, size rounding and deallocation for private arenas and process pools.
Registration and remote permissions use the logical layout, not the rounded
mapping tail. DMA-uncertain retirement retains the allocation under the existing
quarantine rules. `Core::memoryInfo()` reports actual allocation; shared cores
report the same whole-pool allocation and must not be summed as private memory.

See [memory configuration and acceptance](../../../docs/fbthrift-analysis/17-memory-allocation.md)
for HugeTLB fallback, NUMA preparation, evidence and hardware test boundaries.
