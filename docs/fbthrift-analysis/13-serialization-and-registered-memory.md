# 13. 序列化到注册内存与免反序列化

2026-10-27基线核对：注册输出省去后续staging，普通string字段写入编码输出仍有复制。
当前SEND已支持把同一write内已就绪的连续注册Part放入一个WR的多个payload SGE，最多12个，默认1，AA显式8；
WRITE/READ仍要求gather1。这不是任意字段/共享业务对象的零拷贝接口，也不跨write等待凑批。
机制与已测范围见[50章](50-20261026-p-results-and-convergence.md)、[53章](53-20261026-s-spin-window-and-write-handoff.md)；
Cornflakes和共享只读slice研究见[40章](40-cornflakes-scatter-gather-probes.md)。后者的通用共享对象接口尚未交付。

本文区分三个可独立验证的目标。源代码以本仓库快照为准；是否在 UB 硬件上通过，由实验记录决定。

```cpp
// A. 普通协议直接输出到注册内存：本轮实现范围。
encode(object, registered_output);
post(local_segment, registered_output);   // 不先编码到普通堆再搬入TX池

// B. binary字段直接引用已注册、不可变的业务存储：受所有权约束。
encode_metadata(registered_header);
post_sge(registered_header, registered_business_bytes);

// C. 原位访问结构化编码：下一步协议/北向接口研究。
auto view = verify_and_view(received_encoded_bytes);
use(view.field());                       // 不先构造完整C++对象
```

A 不要求修改业务 IDL。B 必须证明业务内存属于当前连接可访问的注册段，并延长其生命周期。C 涉及访问接口、布局和协议协商，不能作为 A/B 的替代，也不应阻塞 A/B。

## 13.1 如何计算“零拷贝”

把字节流分为业务对象、编码输出、设备读取的源内存、接收目标内存、反序列化对象：

```text
业务对象
  └─ 编码写入 ─> [注册的编码输出] ──DMA──> [注册的接收窗口]
                                               ├─ binary view / IOBuf lease
                                               └─ 解码构造业务对象
```

`writeBinary(std::string)` 必须读取原字符串并写出协议中的字节，这属于编码写入。当前目标是消除 `encode -> ordinary heap buffer -> memcpy -> registered TX buffer` 中的第二次搬运。接收侧把注册窗口交给 IOBuf 的 movable callback，可以消除接收缓冲区搬运；之后解码为 `std::string` 仍可能分配和复制。不能把 `copiedTxBytes == 0` 扩大解释为业务、编解码和框架中完全没有 `memcpy`。

验收同时检查：

```cpp
assert(strict_zero_copy);
assert(adapter.copiedTxBytes == 0);
assert(adapter.copiedRxBytes == 0);  // movable接收路径
assert(payload_verified);
assert(no_hot_register_or_import);
// 再用栈采样区分协议编码写入、业务复制、框架metadata复制。
```

普通二进制业务字段和 IOBuf 字段必须分别验证。已有 IOBuf 管理内存时，协议可能直接 clone 共享链，绕开输出分配器；这不自动保证其源地址已经注册。严格模式应该拒绝未注册的传输源，不能悄悄退回 staging copy。

## 13.2 brpc + ubsocket 的可复用设计

[ubiobuf.cpp](/root/redis_dev/brpc/src/butil/ubiobuf.cpp) 把 UBIOBuf block 的申请交给 `ubsocket_iobuf_allocate()`，`UBIOBufAsZeroCopyOutputStream::Next()` 再把这些 block 提供给序列化输出。借鉴点是**编码输出分配接口与传输内存所有权连接起来**，不是替换 `send()` 函数名称。

fbthrift 对应路径：

```cpp
// 建链线程：预分配、触页、注册、创建固定metadata池。
pool = prepare_registered_arena(config);

// EventBase / serializer：只获取预分配槽位。
factory = transport.makeIOBufFactory();
protocol.setOutput(queue_using(factory));
generated_encode(request_or_response, protocol);

// writeChain：确认每个节点是本连接TX lease、独占且不可再修改。
leases = validate_and_take_leases(chain);
core.write(leases, completion);
// completion不能早于覆盖这些源内存的设备完成证明。
```

接口与所有权实现在 [ResponseIOBufFactory.h](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h)、[UrmaAsyncTransport.cpp](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。生成代码到响应序列化的接入见 [HandlerCallback.cpp](../../thrift/lib/cpp2/async/processor/HandlerCallback.cpp) 和 [DefaultPayloadSerializerStrategy.h](../../thrift/lib/cpp2/transport/rocket/payload/DefaultPayloadSerializerStrategy.h)。

池耗尽时报告容量错误或使用已配置的有界排队；不能在热路径注册新内存。大对象的池容量必须包含协议元数据、Rocket frame/headroom 和批量发送时尚未完成的编码输出。2 MiB 业务字段不等于 2 MiB 槽位足够。私有 arena 模式按连接累加；[进程池模式](15-process-pool-and-short-connections.md)将共享 arena 计一次，再按实际窗口和队列容量计量，不能按连接重复累加共享映射。两种模式都需计入控制槽、接收窗口、metadata 及 provider/driver 资源；注册字节数也不等于进程 RSS。

## 13.3 fbthrift 已有的相关能力

| 能力 | 代码能支持的结论 | 不能据此推出 |
|---|---|---|
| `binary` 映射为 IOBuf | 编解码可以保留或传递字节链，避免部分 payload 搬运 | 任意业务 IOBuf 已注册；不存在元数据编码 |
| `@cpp.Lazy` | 大字段第一次访问时解码，并缓存结果 | 已访问字段完全不解码；发送侧无需编码 |
| `EnableIOBufChainSupport` | 可编译接收 Rocket IOBufChain 的解码支持；还需启用 `iobuf_chain` parser，当前限 Binary protocol | 已自动启用；Compact 同样支持；等价于 Frozen 原位结构访问 |
| Frozen2 库 | 带 schema 的连续编码可以原位访问；布局使用相对地址 | 当前公共 Rocket RPC 可以无改动选择 Frozen2 协议 |

来源：[cpp.thrift](../../thrift/annotation/cpp.thrift#L84)、[IOBufChain 注解](../../thrift/annotation/cpp.thrift#L270)、[Frozen.h](../../thrift/lib/cpp2/frozen/Frozen.h#L65)、[协议说明](../../thrift/doc/features/serialization/protocols.md#L460)。

协议枚举明确保留但不再启用 Frozen2 的编号：

```cpp
// thrift/lib/cpp/protocol/TProtocolTypes.h
// The frozen2 protocol is deprecated, but we don't want reuse its ID.
// T_FROZEN2_PROTOCOL = 6,
```

该结论针对 RPC 协议编号，不能解释为整个 Frozen2 库已删除或完全不可用。[TProtocolTypes.h](../../thrift/lib/cpp/protocol/TProtocolTypes.h#L31) 和 [FrozenUtil.h](../../thrift/lib/cpp2/frozen/FrozenUtil.h) 分别提供这两个层面的证据。

Frozen2 仍有构造布局和编码成本。`Frozen.h` 描述的过程会递归访问字段、测量空间，再按布局生成表示。它适合“编码一次、多次读取”以及只访问少量字段的场景，收益需要连同编码端一起测量。[FrozenSerializationBench.cpp](../../thrift/lib/cpp2/frozen/test/FrozenSerializationBench.cpp) 可作为独立格式实验入口。

## 13.4 FlatBuffers 对比及下一步边界

FlatBuffers 仍通过 builder 构造编码表示；接收端可通过生成的访问器直接读取 buffer。接入时需要处理验证、对齐和 schema 演进，不能把包含指针、allocator 或进程内地址的 C++ 对象直接 DMA 给另一进程。[官方教程](https://flatbuffers.dev/tutorial/)、[C++ 文档](https://flatbuffers.dev/languages/cpp/)。

下一步可以保留 Rocket 的连接、请求标识、超时和错误处理，以明确的 binary 字段承载原位格式，在少数方法上约定格式版本。业务使用 view 接口，因此仍属于北向变更。下列是研究接口的伪代码，不是已提供的公共 API：

```cpp
struct ReceivedView {
  RxLease owner;              // view存活期间不能归还窗口
  ValidatedSchema schema;
  ImmutableBytes bytes;
};

ReceivedView decodeEnvelope(RpcEnvelope e) {
  check_format_and_version(e);
  auto lease = retain_receive_window(e.payload);
  verify_offsets_lengths_alignment(lease);
  return {std::move(lease), validated_schema, immutable_span};
}
```

验证器成本、view 跨线程传递、窗口占用和慢消费者必须计入模型：

```text
required_rx_bytes >= arrival_bytes_per_second * view_hold_seconds
                    + burst_bytes + protocol_reserve
```

这只是容量规划下界，不能替代按并发、消息大小和尾时延验证。释放 view 的线程只发布窗口归还，实际 repost/credit 操作仍由连接的 EventBase 执行。关闭连接不能释放仍被业务 view 持有的注册内存。

后续实验应固定业务字段和访问比例，分别测量：

1. Compact/Binary 直接编码到注册输出：当前传输基线。
2. IOBuf binary：区分业务注册存储引用与编码时复制到最终注册输出。
3. Lazy：访问 0%、10%、100% 字段，计入第一次访问及 lease 持有时间。
4. Frozen2/FlatBuffers：分别计编码、验证、访问、响应生成，并报告 wire bytes。

其中 1、2 是本轮零拷贝传输工作；3、4 用于下一步北向接口与格式选择。不能只测读取一个字段，再把该结果作为完整 RPC 的加速比。
