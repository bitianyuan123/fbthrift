# 普通 unary 响应的 IOBufFactory 接线

源码位于 `fbthrift/thrift/lib/cpp2/`。`transport/core/ResponseIOBufFactory.h`
定义可选 transport capability，未实现该接口的 TCP transport 返回空工厂。

```cpp
// 在连接 EventBase 中取得一次；闭包独立拥有 pool/shared resources。
shared_ptr<folly::IOBufFactory> factory =
    getTransportIOBufFactory(*transport);
Cpp2ConnContext.responseIOBufFactory = factory;
Cpp2RequestContext.responseIOBufFactory = factory;

// HandlerCallback<T>::doResult / HandlerCallback<void>::doDone:
auto serialized = [&] {
  ScopedResponseIOBufFactory scope(requestContext->getResponseIOBufFactory());
  return generated_cp(/* 同步编码 */);
}(); // 此处已经恢复当前线程之前的 factory
sendReply(std::move(serialized)); // 不跨线程携带 TLS scope

// GeneratedAsyncProcessorBase::serializeResponseImpl:
size_t capacity = 128 + serializedSizeZC(response); // size pass 的上界
auto first = factory ? (*factory)(capacity) : folly::IOBuf::create(capacity);
first->advance(128);
queue.append(std::move(first));
queue.setIOBufFactory(factory); // 仅作用于走 IOBufQueue::createBuf 的分配
response.write(writer);
```

`ScopedResponseIOBufFactory` 保存 `shared_ptr`，嵌套 scope 和抛出异常都会恢复
之前的线程局部指针。它只包围同步生成代码；不包围 `sendReply()`、future
回调、协程挂起或 executor dispatch。CPU 线程读取 request 自己持有的
factory，不解引用可能已销毁的 transport。URMA factory 必须自行保证跨线程
取池槽安全，并让未归还的 IOBuf lease 保持注册资源存活。

| 分配位置 | 工厂来源 |
|---|---|
| response 首块预留 | `HandlerCallback` scope → `GeneratedAsyncProcessorBase.h` |
| unary response metadata | `RocketThriftRequests.cpp` → `packWithFds(..., factory)` |
| 初始 SETUP metadata push | `ThriftRocketServerHandler.cpp`、`detail/RocketSetupProcessor.cpp` 的 connection context |
| drain metadata push | 两个 `RocketServerConnection` 实现持有的工厂 |
| Rocket frame header | 两个 connection 实现的 `frame.serialize(factory)` |
| `packCompact` 首块预留 | serializer API 的可选 factory 参数，默认 `nullptr` |

实际 Folly `c517b06` 的 `Cursor.h::QueueAppender::ensureSlow()` 直接调用
`IOBuf::create()`，绕过 `IOBufQueue::factory_`。运行测试发现：只设置 queue
factory 时，空 `ServerPushMetadata` 的一个 STOP 字节仍申请默认 16320 字节
heap buffer。修复是在 factory 非空时，`packCompact` 先按
`serializedSizeZC` 上界申请完整首块，再把 writer growth 限定为该容量。
`serializeResponseImpl` 同样预留上界。默认 TCP 保持原分配分支。
这不等于 Folly 的所有 QueueAppender 增长都已经支持工厂；超出预留容量、
特殊 writer 或插入链节点后的增长还需独立验证。

`RefactoredRocketServerConnection` 的每 EventBase `OutgoingFrameHandler`
目前没有每连接 allocator 参数。有工厂的连接走现存 `WriteBatcher` 分支；
TCP 的空工厂条件保留原分支。因此启用 outgoing-frame-handler 的 TCP 与 URMA
并非完全相同的 batching 实现。对比试验必须记录该开关与实际分支。

`DefaultPayloadSerializerStrategy.cpp::makePayloadWithHeadroom` 保留原实现。
Compact `serializedSizeZC()` 对整数字段给出上界，实际 metadata 可更短；
原代码在 metadata 写入后调用 `IOBuf::advance()`，会移动 metadata 字节，
以便紧贴原 body。这里没有修改 body 内容或长度，也没有声称这次小
`memmove` 已消除。`copied_tx_bytes == 0` 只证明 transport 未执行其统计的
复制，不能证明 metadata、codec、应用或内核没有复制。

当前保障目标是无压缩的普通 unary 成功响应及 initial metadata 的工厂
传播。`HandlerCallbackBase::exception` / `ep_` 不进入上述 scope；
stream/sink 后续消息、异常 payload、压缩输出、TLS 未完整接线或验证。
它们产生未注册 buffer 时，strict 模式应明确拒绝；拒绝不能视为业务通过。
已有 `folly::IOBuf` 二进制值的 clone 仍可共享原 backing，设置 queue factory
不会自动把这些 backing 变成独占注册内存。固定槽还必须容纳 size pass
上界、128 字节 headroom 和 framing；`slot_bytes == body_bytes` 通常不够。
这里必须区分 binary 的 C++ 类型：Compact writer 对 `StringPiece` 的
`serializedSizeZCBinary()` 包含全部字节；对超过 `IOBufQueue::kMaxPackCopy`
的 `IOBuf` 只计算长度字段，body 会作为链节点附加。因此大 IOBuf 不一定
申请同样大的首块，但仍须解决其 backing 的注册、共享、分片和释放时机。

`thrift/benchmark/transport_lab/ResponseFactoryTest.cpp` 验证：

```text
GeneratedAsyncProcessorBase 的实际 serializeResponse 模板选择工厂
默认 TCP 字节与工厂分配字节一致
分配失败抛出，不退回 heap
嵌套工厂、嵌套 TCP 空工厂、异常退出、CPU 线程 TLS 隔离
transport 销毁后 retained factory 仍可使用
Binary/Compact metadata，空/小/较大值，空/非空/链式 body
headroom = 0、size_upper+15、size_upper+16、size_upper+128
unpack 后 metadata/body 字节和 body 长度保持
initial MetadataPush 和 metadataSize=0 的 Rocket framing
```

该测试工厂调用普通 `IOBuf::create` 以追踪分配来源；它不证明 URMA 注册、
DMA 或硬件性能。语法编译证据在
`.build-fbthrift-lab/tool-validation/response-factory/syntax-validation.json`，
最终运行记录在同目录 `runtime-validation.json`。2026-10-20 的修复后测试
退出码为 0，stdout 为 `response factory tests passed`；二进制 SHA256 是
`dbb8be14648c8c2df44afad9702db7b95b96ad0fc5d7b1de20bde3ce01ea9357`。
首次失败、诊断输出和修复后的输出分别保留，没有覆盖失败证据。
