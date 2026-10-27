# URMA 传输组件的独立交付：现有代码、接口与应用接入

2026-10-27交付复核：当前可交付的是**不依赖Folly/Thrift的Linux C++20 core/native SDK 0.3.0/ABI3**。
完整`UrmaAsyncTransport`、RPC factory与预备连接管理仍在fbthrift工程；本章32.6的
`ConnectionDriver`、`LoopPort`、`BufferBridge`是尚未提取的设计名称，不是SDK导出类。
可直接执行的导出/安装/consumer步骤及事件、线程、内存合同见[64章](64-urma-sdk-application-integration.md)。
首版已知缺陷定版见[62章](62-20261027-ab-final-baseline.md)；以下日期记录不重新打开已结束实验。

2026-10-27 Y：总Part池改变Core对象布局，当前SDK为0.3.0/ABI3。公共Provider/Config/write签名和wire v3保持，
C++消费者仍须同版本头/库重建；库名`urmalab_core_v3`/`urmalab_native_v3`、SONAME3，
0.1.0和0.2.0 EXACT请求均拒绝。Folly adapter的staging池留在RPC工程，未增加core/native依赖。
见[59章](59-20261027-y-dispatch-and-transport-cost.md)与[SDK说明](../../thrift/transport/urmalab/SDK.md)；以下按日期保留历史。

2026-10-26 P结果更新：已有注册Part的多源SEND已在fbthrift双机命中，详见[50章](50-20261026-p-results-and-convergence.md)。
本轮Core空推进轻入口新增两个私有非virtual函数，不改对象布局/公共接口，SDK仍0.2.0/ABI2；
独立安装与消费者已本地验证。RPC硬件收益不能直接算作通用Redis桥或Core独立设备bench的收益。


2026-10-26 P更新：Core/Native增加显式SEND gather候选及实际批量计数，Config/WorkRequest/Counters布局改变，
SDK升级0.2.0/ABI2，C++消费者需同源重建；wire不变，默认gather=1。该候选不新增Folly依赖，也不使Redis可以直接替换库。
机制与目标验收边界见[14.12](14-v2-transport-and-validation.md#1412-2026-10-26同一已就绪链的send-scatter-gather)
和[49章](49-performance-baseline-acceptance.md)。

2026-10-24 更新：[32.6 通用应用接入设计](#generic-application-integration)区分现有 core/native SDK、拟提取的连接推进代码，以及各应用需要提供的事件循环、缓冲区和连接接口。以下历史段落与证据保留；当前工程状态见[CURRENT_STATE](CURRENT_STATE.md)。

2026-10-23 I更新：31功能、六项双端退役、两项record全部通过；退役收尾降到30.5–46.3ms而通知数量级不变。短周期timer系统调用得到采样支持，本轮新增可选同EventBase共享timer，目标收益待J；详见[37章](37-20261023-i-retirement-and-timer-profile.md)。以下H/G/F.2状态按各自版本保留，当时步骤为19.J。

2026-10-23 H更新：六项双端退役终态已通过，SEND K4的10µs cap提高吞吐并增加系统态CPU；本轮新增退役调度/时钟修改尚待设备验收，见[36章](36-20261023-h-retirement-and-idle-cap.md)。Provider新增默认false的重试提示，旧二进制SDK/派生provider消费者须重新编译。

2026-10-23。实现基于本仓库 `thrift/transport/urmalab`，保留原命名空间和 wire v3。
本轮已增加独立源码导出、CMake 安装/导出、静态/共享库构建和迁移安装目录后的外部消费者检查。
这是 **Linux C++20 core/native SDK 原型**；没有新增稳定 C ABI，也没有迁移 Redis 现有协议。
本地验证与目标设备验证分别记录在[验证清单](validation/20261023-modular-optimization.json)。

后续审阅见[33章：构建、独立消费者与Redis差距](33-generic-sdk-redis-review.md)。已修复源码嵌入时的公共头路径，新增字节流/背压/跨线程释放软件例子；F.2当时未通过的资源退役见[34章](34-20261023-f2-performance-and-next.md)，后续I已完成指定六条件退役。设备结果不能由SDK构建检查代替，也不扩展为当前AA全部短链验收。

## 32.1 可独立的部分和必须留给应用的部分

![交付边界与依赖](diagrams/32-01-sdk-boundary.svg)

[图源](diagrams/32-01-sdk-boundary.mmd)。已有 [27 章](27-reusable-urma-adapter-design.md)保留跨应用设计与接口草案；本章只把实际交付和未实现部分分开。

| 产物 | 包含的现有代码 | 构建/运行依赖 | 当前交付状态 |
|---|---|---|---|
| `UrmaLab::core` | Core、Lease、RetirementService、ArenaMemory、ProcessMemoryPool、PollingPolicy | C++20 标准库、Linux、Threads；没有 Folly/Thrift 链接依赖 | 可独立源码构建、安装；静态/共享取决于构建选项 |
| `UrmaLab::native` | NativeProvider、NativeProcessPool、SDK 装载、注册/import、CQ、队列退役 | 编译时目标 SDK 头；运行时 `dlopen(liburma)` 及其 provider/驱动 | 可选构建；公开头不暴露 SDK 类型；vendor 库不打包 |
| Folly/Thrift adapter | UrmaAsyncTransport、IOBufFactory、MetadataPool、EventBase 调度 | Folly + Thrift BufferedTransport/IOBufFactoryProvider | 留在原仓库，不伪装成纯 Folly 通用库 |
| Rocket 集成 | TransportFactory、routing、hello、异步 setup、连接管理 | Thrift/Folly、当前 benchmark/应用参数 | 留在 RPC 工程 |
| C ABI / Redis adapter | opaque handle、C 回调、ae/ConnectionType、SDS/source pin | 需要单独接口与故障验收 | 尚未实现；设计草案不是导出符号 |
| 对象直接搬运 API | registered region、对象 descriptor、完成回调 | 对象寻址、权限和已有控制面 | 尚未实现通用 API；现有 Core READ/WRITE 是字节流协议 |

独立部署仍需匹配 Linux 架构、编译器、标准库 ABI、SDK/runtime/provider。
当前使用`find_package(UrmaLab 0.3.0 EXACT ...)`；库名为`urmalab_core_v3`/`urmalab_native_v3`，共享库SONAME主版本3。
旧0.1.0包没有版本化SONAME，本次也改变库基名以避免旧消费者通过无版本名静默载入新ABI；不承诺跨版本C++兼容。
当前 `apache::thrift::urmalab` 名称是兼容既有调用方的历史命名，不产生 Thrift 链接依赖。

## 32.2 已有 API 怎样接应用

真实接口见 [Core.h](../../thrift/transport/urmalab/Core.h)、[NativeProvider.h](../../thrift/transport/urmalab/NativeProvider.h)、
[ProcessMemoryPool.h](../../thrift/transport/urmalab/ProcessMemoryPool.h)。下列片段说明调用顺序，省略错误处理；不是可直接复制的完整网络程序。

```cpp
// 控制线程：prepare 包括分配、预触页、注册；每个 domain 共享池。
auto memory = std::make_shared<ProcessMemoryPool>(poolConfig);
auto nativePool = std::make_shared<NativeProcessPool>(nativeConfig, memory);
nativePool->prewarm();
auto core = std::make_unique<Core>(config,
    makeNativeProvider(nativeConfig, nativePool), memory);
if (core->state() != State::Prepared) { /* 交退役服务；不交换端点 */ }
Endpoint local = core->endpoint();
Endpoint peer = exchange_and_authenticate_on_application_control_plane(local);
if (!core->connect(peer)) { /* 不能按普通 free 销毁可能暴露的资源 */ }

// 移交应用事件线程后，不再由 setup 线程并发调用 owner API。
core->bindOwner();
core->setReadCallback(on_read_lease, on_error, application);
Lease output = core->acquireTx();
encode_into(output.mutableData(), output.capacity());
output.resize(encodedBytes);
core->write(&output, 1, on_write, request); // 所有返回路径都消费 lease

// 一个有界 turn，可按策略多次推进；离开 scope 时重查跨线程 release。
{
  Core::ProgressBatch turn(*core);
  while (budget_allows()) core->progress(cqeBudget);
}
// 事件模式按既有 arm() 合同重查 CQ；busy/timer 不额外订阅 CQ fd。
```

API 没有隐藏新工作线程来替应用 poll。`RetirementService` 是单独的有界控制服务；setup executor、事件线程由集成方安排。
`Core::progress()` 的内层 guard 保留单次 API 的行为；显式 `ProgressBatch` 必须在返回事件循环或睡眠前结束。
`hasContiguousRead()` 只查询 owner 已持有且连续的 Ready 数据，不执行 poll、不包含 FIN、不允许跨线程调用。

`Core::write()`当前只接受**同一个Core分配的TX Lease**，不是任意已注册地址；同进程池中的其他Core lease、RX lease和Redis注册SDS不能直接作为输入。所有返回路径都会消费传入lease，拒绝时回调可能同步触发；`Ok`也不代表WR已post或对端业务完成。`Unposted`操作由Core保留，调用方必须保证后续有界推进，并处理可能同步发生的回调重入，详见33章的实际示例与源码位置。

应用至少需要六个接入点：

1. **连接/控制面**：解析地址、认证 peer/domain、异步交换 Endpoint、把失败映射到应用错误。当前 hello 并未提供加密认证。
2. **事件推进**：CQ、release、async 错误事件和 timer/yield；buffered work、Unposted 重试不能只等未来中断。
3. **输出分配**：把序列化器或 buffer allocator 接到注册 TX lease；已有普通堆输出只能走显式 copy。
4. **接收所有权**：只读 span 与最后引用一起传递；parser 暂停、对象克隆、跨线程析构都不得提前返还 credit。
5. **回压**：operation、TX、RX、应用输出、连接和退役容量分别受限；池 miss 不现场 register 或无界等待。
6. **关闭**：业务回调完成一次、停止协议、设备退役、外部引用释放分别处理；不确定提交不得换 TCP 自动重放。

因此，连接层和 IOBuf 抽象良好的 C++ 应用可以复用大部分传输实现；只有 `read/write` 虚函数而没有存储寿命和事件调度合同，仍不足以透明获得零拷贝。

## 32.3 内存、传输与退役为什么应在库内

```text
domain = device + transport profile + memory/NUMA policy + permission domain
domain owns: context + registered arenas + shared TX slots + import cache
connection owns: Jetty/JFR/JFC/JFCE + RX/control window + stream/credit state
operation owns: immutable source leases + local completion + remote READ lifetime
retirement owns: stopped queue closure + pending DMA resources + budget charge
```

连接不能直接释放注册区，应用不能通过普通 `free` 结束 RX lease。
SEND 的本地完成、WRITE 的对端消费和 READ 的 ACK 是不同寿命；库内协议统一保持它们。
进程池减少每连接重复注册与同 peer segment import，但不消除 O(N) distinct peer/进程、O(N²) 全网关系，也不让 RX 承诺容量变成共享空闲内存。

本轮退役修复也属于库内：Jetty 转 ERROR 后，先 ACK 有界通知，再推进 CQ/flush，最后独立检查通知 fd 与 CQ/flush 是否排空。
旧“通知不空就拒绝 poll CQ”可阻止自身取得进展。失败或未知状态仍隔离，不能把错误返回当空队列。
该机制及 SDK/JFCE 前提见[15 章](15-process-pool-and-short-connections.md)，目标六场景需验证退役完成及资源归还。

池化的收益和代价必须一起交付：预热耗时、reserved/registered/HugeTLB、连接窗口、prepared 和 quarantine 计数。
普通对象解码到 `std::string` 仍可分配/复制；对象原位访问需要北向类型和协议改变，不能由这个库悄悄替代。

## 32.4 本轮交付文件与操作

从仓库根执行，输出必须是**仓库外的新目录**。前台运行，失败立即退出并保留日志；默认不构建，不访问网络/目标机。

```bash
python3 tools/urma-package/package.py --output /tmp/urma-export-unique
# 本机 core 构建、测试、安装、迁移目录、外部消费者验收。
python3 tools/urma-package/package.py --output /tmp/urma-core-unique --build
# 本机 native 构建；SDK头需与部署runtime匹配。--shared 可选。
python3 tools/urma-package/package.py --output /tmp/urma-native-unique --build --shared \
  --urma-include /path/to/deployed-sdk/include --jobs 4
```

实际寿命取决于本机编译和测试；不承诺固定秒数。静态与共享库使用相同生产源码，不维护另一份传输实现。
源码导出列表排除 Folly/Rocket/Thrift 编译器；不下载依赖、不生成 IDL、不访问 UB 设备。

| 文件/目录 | 用途 |
|---|---|
| `urmalab-source.tar.gz` / `urmalab-source/` | 离线源码、CMake、软件测试、LICENSE、SDK说明、例子及 SOURCE.json |
| `urmalab-sdk.tar.gz` / `urmalab-sdk/` | `--build` 后的头/库/CMake package/share 文档与 BUILD.json；本机架构制品 |
| `manifest.json` | Git基点、dirty状态、逐文件SHA256、平台、编译器、配置、SDK头hash、制品hash和验证范围 |
| `configure/build/ctest/install/consumer-*.log` | 失败定位及本地验收结果；迁移安装目录后只按 CMAKE_PREFIX_PATH 找库 |
| [consumer](../../thrift/transport/urmalab/examples/consumer/main.cpp) | 独立头与链接闭包、池借还、Native加载错误验证；不是RPC benchmark |
| [stream_consumer](../../thrift/transport/urmalab/examples/stream_consumer/main.cpp) | 两端Core、小池、Unposted重试、worker最后RX释放与关闭；软件provider，不是Redis协议实现或设备性能测试 |

使用者只需安装目录：

```cmake
find_package(UrmaLab 0.3.0 EXACT CONFIG REQUIRED COMPONENTS core native)
target_link_libraries(my_application PRIVATE UrmaLab::native)
```

详细离线构建、core-only 和接口限制见[SDK.md](../../thrift/transport/urmalab/SDK.md)及[打包入口](../../tools/urma-package/README.md)。
测试通过仅证明指定软件合同和依赖边界；x86 包不能直接部署到 AArch64，SDK shim 不能替代真实设备验证。
本轮另覆盖`<urmalab/Core.h>`的build-tree嵌入、安装与迁移消费；逐项结果见[SDK/Redis复审验证](validation/20261023-sdk-redis-review.json)。不要求调用方保留源码目录名为`urmalab`。

## 32.5 第二个应用接入与后续独立发布

| 下一项 | 应交付的代码 | 进入下一阶段的条件 |
|---|---|---|
| 独立 C harness | 带版本/长度的 C opaque handles、Lease、进度/事件源、错误回调；异常不跨ABI | C编译、部分接受/不确定提交、重入、跨线程release、close/retire、pool miss、旧epoch测试 |
| Redis adapter | ConnectionType/ae、短写/可写恢复、barrier、SDS/注册对象pin接入 | 与现有Redis实现分开选择；RESP语义、fork/持久化、pipeline、故障/长稳验收；不能直接互连旧wire |
| 纯 Folly adapter | 把通用 AsyncTransport/IOBuf 与 Thrift 两个接口分离；Thrift扩展留薄包装 | 不依赖Thrift头的独立Folly消费者，加当前Rocket功能/生命周期回归 |
| 对象传输 | 与字节流分开的descriptor/region API，复用provider/注册/退役 | 避免重复stream握手；认证、范围、源pin、远端完成规则都有明确合同 |
| 共享CQ | 按连接generation路由、owner调度、公平预算、故障隔离/销毁同步 | 明确测到每连接CQ/FD扩展成本；多连接/异常完成不串账 |
| 独立仓库/版本发布 | 从本次同源包建立CI、版本/兼容表、SDK支持矩阵、发布制品 | 双机原集成与独立链接的同源A/B，设备故障、持续短链与混合负载通过 |

没有在本轮直接重写 Redis 或拆除 Thrift adapter：那会同时改变线上协议与应用生命周期，现有两应用证据无法验证互通和回归。
没有新建只有空类的“通用对象库”；已交付的库边界以可以构建、安装、测试、由外部消费者链接为准。
本版操作状态见[19.AB](19-performance-diagnostics-workflow.md#ab-finalized)，无必需双机复测。
本表是未来独立模块/新应用的工程范围，不是已经发布的产物或本版待办；系统性方法见[28章](28-app-on-urma-performance-method.md)。

<a id="generic-application-integration"></a>

## 32.6 通用应用接入设计（2026-10-24）

现有 SDK 不只适用于 fbthrift。`UrmaLab::core`、`UrmaLab::native` 和头文件中的 `PollingPolicy` 已可独立构建、安装和链接，不要求应用使用 RPC、Folly 或 CPU 线程池。现有完整框架适配器则是 `UrmaAsyncTransport`：它同时实现 Folly `AsyncTransport` 和 Thrift 的两个扩展接口。因此，“核心库可独立使用”和“任意应用已有可直接替换的连接实现”是两件事。

本节提出从该适配器中提取 `ConnectionDriver`，并将事件循环、缓冲区和框架连接接口分别适配。**`ConnectionDriver`、`LoopPort`、`BufferBridge` 及下文的接口名称是设计伪码，尚未作为 SDK 头文件或导出符号交付。** 当前可直接调用的接口仍以 [Core.h](../../thrift/transport/urmalab/Core.h)、[NativeProvider.h](../../thrift/transport/urmalab/NativeProvider.h)和 [PollingPolicy.h](../../thrift/transport/urmalab/PollingPolicy.h)为准；本节没有新增实现或设备验证结论。

### 32.6.1 从应用字节流到设备的分层

```text
应用协议与业务
  RPC 编解码 / RESP / 文件分块格式 / 数据库复制记录
                  │ bytes、producer、consumer、token
框架连接包装器 ─── BufferBridge：应用缓冲区 ↔ 注册输出 / 只读接收数据
                  │
ConnectionDriver：提交、推进、重试、通知、错误与关闭       [拟提取]
                  ├── LoopPort：当前应用的事件循环         [分别适配]
                  │
Core + PollingPolicy + ProcessMemoryPool + NativeProvider [已有]
                  │
liburma → provider → 驱动 → 设备
```

| 部分 | 应负责什么 | 已有代码与需补充的范围 |
|---|---|---|
| 设备与字节流核心 | 注册池、设备队列、SEND/WRITE/READ、流顺序、接收窗口和完成判断 | 已有 core/native；`Core` 提供有序字节流，不提供 RPC、RESP 或对象寻址 |
| 连接推进代码 | 按预算调用 `progress()`，协调写入重试、事件、定时器、回调和关闭 | 拟从 `UrmaAsyncTransport::drive()`、`scheduleProgress()` 等提取；现阶段仍在 Folly/Thrift 适配器中 |
| 事件循环适配 | 订阅/取消 fd、投递下一轮任务、设置/取消定时器、提供单调时钟 | 每种事件循环提供 `LoopPort`；`PollingPolicy` 已独立，但不执行系统调用或创建线程 |
| 缓冲区适配 | 将注册输出交给 producer；将接收数据及其引用交给 consumer | 每种缓冲区提供 `BufferBridge`；IOBuf、SDS、普通指针的处理不同 |
| 框架连接包装器 | 将框架的异步连接、读写、future 或协程接口映射到上述操作，转换返回值和错误 | 与事件循环适配分开；同一种事件循环也可能承载多种连接接口 |
| 应用协议与业务 | 消息边界、请求关联、编码、认证、超时策略、文件偏移或业务确认 | 留在应用；不要求请求/响应模型，也不要求额外 CPU 工作线程 |

`token` 是应用提供的写入关联信息，可以是队列索引、文件块编号或回调上下文，不限定为 RPC 请求编号。`producer` 只负责生成待发送字节，`consumer` 处理收到的字节；两者可以运行在同一事件线程，也可以通过明确的任务交接使用其他线程。接入需要持续推进机制，可以使用现有事件循环，也可以使用应用的专用循环；不强制采用某个事件框架或新建线程池。

连接准备与数据推进也要分开。地址解析、认证、设备资源准备和 `Endpoint` 交换可由控制线程完成，检查 `Prepared` 并成功 `connect()` 后，再移交事件线程。通用推进层可以接收已经连接的 `Core`，不强制应用增加一种 TCP 握手。两端仍须使用兼容的 Core 线协议和配置；C++ 接口相似不代表能与现有 Redis URMA 协议或 UBSocket 直接互通。

源码依据：[SDK 依赖范围](../../thrift/transport/urmalab/SDK.md)、[独立构建目标](../../thrift/transport/urmalab/CMakeLists.txt)、[当前适配器的继承关系](../../thrift/transport/urmalab/UrmaAsyncTransport.h)、[事件推进实现](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。

### 32.6.2 拟提取接口：应用提供字节，公共代码推进连接

下面是设计接口，不是可编译的当前 SDK 示例。`output` 和 `input` 均包含数据引用，不能仅保存一个裸指针。`submit()` 接收后由回调报告结果；即使立即拒绝，也只回调一次，允许同步回调。

```text
LoopPort
  now_ns()                                 -> 单调时间
  watch(fd, events, callback)               -> 订阅句柄
  unwatch(订阅句柄)
  post_next_turn(callback)                 -> 下一轮任务句柄
  schedule_at(deadline_ns, callback)       -> 定时任务句柄
  cancel(任务句柄)                         -> 已派发的回调仍须检查关闭状态

BufferBridge
  wrap_output(registered_output)           -> 应用可写缓冲区
  wrap_input(received_buffer)              -> 只读缓冲区及引用

ConnectionDriver
  attach_connected_core(core, loop, callbacks)
  try_output()                            -> output / 暂无容量 / 已关闭
  submit(parts, token)                     -> 消费 parts，结果仅经 on_write
  submit_copy(bytes, token)                -> 显式复制到注册输出
  request_progress()                      -> 合并投递一次后续推进
  close(mode, deadline)                    -> 停止新写入并完成关闭

callbacks
  on_bytes(input)                          -> 应用解析，允许保留未消费数据
  on_write(token, status, bytes)            -> 一次写入结束
  on_closed(status)                        -> 此连接不再发出读写回调
```

`on_closed()` 不表示所有注册内存已经物理释放；仍由库在设备停止访问且引用归还后回收。定时任务句柄分别对应每个截止时间或重试任务，取消后的迟到回调也要检查任务代际和连接状态。底层可以合并使用一个物理 timer，不能把取消某个连接的定时任务实现为取消所有连接的 timer。

应用侧流程可以写成：

```text
producer:
  output = driver.try_output()
  if 已关闭: 结束本次操作
  if 暂无容量: 返回应用的背压结果，或进入有长度上限的等待队列
  n = produce_into(output.data, output.capacity)
  若已到输入末尾且没有数据，归还 output 并结束本次生成
  检查 0 < n <= capacity，设置实际长度；失败时归还全部未提交输出
  保存 token 对应的上下文                 # 必须先于提交
  driver.submit(output, token)             # 此后不再访问输出或原指针
  driver.request_progress()                # 不能假定提交后必有 CQ 通知

consumer(input):
  解析 input.data[已消费偏移 .. input.size)
  若还需后续字节，保留 input 和偏移；禁止只保留 data 指针
  最后一个引用释放后，由核心重新提供接收空间

on_write(token, status, bytes):
  更新应用状态，释放 token 对应上下文
  若应用仍有待发送数据，安排下一轮尝试
```

实际 `Core::write()` 还有同步返回值。包装器可以利用返回值更新内部状态，但不能在处理其回调之外再完成一次应用操作。`Status::Ok` 表示核心接受操作，不表示 WR 已提交、对端已读取或业务已完成。若 provider 确认本批完全未提交，核心保留操作以便后续推进；若无法确认提交范围，则按错误处理，不能自动换连接重放。

当前 `Core::writeCopy()` 已支持普通字节输入：它申请本连接的注册 TX、复制数据，然后进入 `write()`。这可用于先验证新应用的通信流程；只有将 producer 的输出分配接到注册内存，才能去掉这次复制。`submit_copy()` 和 `submit()` 的设计名称都不能解释为现有通用连接类已交付。

### 32.6.3 事件、线程和缓冲区的实际要求

**一个连接由一个事件线程推进。** `bindOwner()` 记录调用线程；成员 `acquireTx()`、`write()`、`setReadCallback()` 和 `progress()` 等按该归属调用。这个线程可以就是应用已有的事件线程，不必新增专用线程。当前静态 `Core::acquireTx(resources)` 可以供其他 producer 线程申请输出；提交仍须投递回所属事件线程，并在投递前后检查连接是否接受新写入。外部线程使用适配器同步发布的关闭标记，不直接读取所属线程的 `Core::state()`。

`setReadCallback()`、`write()`、`progress()` 中都可能调用应用回调。包装器要防止重复进入推进函数，在回调结束前保持自身和上下文有效，且不能在 Core 的调用栈内直接销毁 Core。回调为 `noexcept`，应用异常应在边界内转换为错误结果。

事件源应按实际用途接入：

| 事件或动作 | 调用与处理 | 不应作出的假设 |
|---|---|---|
| CQ 通知 | 仅 `PollingConfig::usesCqEvents()` 为真时订阅 `eventFd()`；就绪后调用 `consumeEvents()` | CQ fd 不是所有策略都应订阅的通用唤醒源；不能用普通 `read()` 消费 JFCE |
| 接收引用释放 | 订阅有效的 `releaseFd()`，调用 `consumeReleaseEvents()` 后推进 | 它只报告 RX 归还，不报告其他连接释放了共享 TX，也不是通用“可写”事件 |
| 设备异步事件 | 订阅有效的 `asyncFd()`，调用 `consumeAsyncEvents()`；失败进入关闭流程 | 不能将错误事件当普通收发完成继续使用连接 |
| 轮询或重试定时器 | 由 `LoopPort` 消费自身定时器事件，调用驱动的后续推进 | 定时器不是 Core 的通知 fd，不交给 `consumeEvents()` |
| 本地新写入或重试 | 合并投递后续推进；仍有等待操作时安排有界重试 | 完全未提交的 WR 不会自行产生完成通知，不能只等 CQ |
| 纯忙轮询或定时轮询 | 使用次数和时间预算，预算用尽后返回事件循环；定时器使用绝对截止时间 | 不订阅 CQ fd 不等于硬件没有中断；请求的定时延迟不等于实际唤醒延迟 |

`usesCqEvents()` 的当前定义是 `Event`，或 `Adaptive + Event` 空闲策略。`Busy` 和 `Adaptive + Timer` 不订阅 CQ 通知 fd。进入事件等待时必须按 `poll → arm → poll` 重查；`arm()` 成功后立即睡眠会留下通知竞争窗口。一次有界推进中的 `Core::ProgressBatch` 必须在返回事件循环或等待之前结束。

停止新提交与停止推进使用不同状态。下面的 `aborting`、`accept_new_output` 是拟提取驱动保存的状态，不是 Core 新增字段：

```text
开始正常关闭：accept_new_output = false；Core::drain()
running = !aborting && Core::state() in {Ready, Draining}
while running and 本轮仍有预算:
  Core::progress(cqe_budget)
  处理回调后的状态变化，并重新计算 running
错误或关闭超时：aborting = true；Core::close(reason)
```

不能在 `accept_new_output = false` 时直接停掉 `progress()`，否则正常关闭仍需处理的完成和对端消息无法推进。

拟提取的驱动要同时考虑轮询策略和应用等待队列：当写入尚未被 provider 接受，或共享 TX 暂无容量且本连接没有在途操作时，仍需下一轮或有界定时重试。只监听 RX 归还或只遵循“等待 CQ”不能保证这些情况继续运行。注册池耗尽时不现场增加注册、不无限排队；`try_output()` 还须区分容量不足和连接已经停止接收新写入。

当前可直接使用的缓冲区范围如下：

| 输入或输出 | 当前 Core 能力 | 应用适配要求 |
|---|---|---|
| 本连接申请的 TX | `write()` 接受；每项设置实际长度，项数不超过 `maxParts()` | 提交后不再读写已保存的可写指针；拒绝时输入也被消费 |
| 同池其他连接的 TX | `write()` 拒绝；共享注册不等于输出可跨连接提交 | 从目标连接申请输出，或另行设计、实现跨连接对象接口 |
| 任意已注册内存、Redis SDS、mmap 文件页 | 不能直接传给现有 `write()` | 先走显式复制，或新增有权限、范围和完成校验的对象传输接口 |
| 接收数据 | 只读，可以将完整引用移交其他线程；最后释放后归还接收空间 | 保留完整缓冲对象；解析偏移由包装器保存，不能把 RX 改成 TX |
| 普通堆缓冲区 | `writeCopy()` 支持，仍受 TX 容量和 `maxParts()` 约束 | 字节进入注册输出后才能提交；不能将该路径称为零拷贝 |

Core 交付的是有序字节，不保证一次读取对应一条消息：一次输入可能只有半条消息，也可能包含多条。`BufferBridge` 负责引用和偏移，消息拼接与解析仍由应用完成。进程注册池应限定在同一设备、NUMA 策略和权限范围内使用；共享注册本身不提供每连接的硬件隔离。

当前按 EventBase 共享的 timer 已在 `UrmaAsyncTransport` 中实现，但尚不是独立 `LoopPort` 能力。提取时可由某种 `LoopPort` 共享底层 timer，保留每连接截止时间；不能据此声称当前已经共享 CQ 或提供任意事件循环的 timer 实现。

源码依据：[Core 的提交、复制与归还](../../thrift/transport/urmalab/Core.cpp)、[轮询决策与 CQ 订阅条件](../../thrift/transport/urmalab/PollingPolicy.h)、[进程池范围](../../thrift/transport/urmalab/ProcessMemoryPool.h)、[Native 共享注册范围](../../thrift/transport/urmalab/NativeProvider.h)。

### 32.6.4 错误和关闭应怎样从应用传到核心

连接包装器将应用关闭分成停止新操作、结束协议交互、停止事件调用、回收设备资源几个步骤。拟提取驱动应统一这些步骤，框架只负责把结果转换为自身的 EOF、错误或 future/协程结果。

```text
应用请求关闭
  → 拒绝新写入；关闭状态对已经排队的 producer 任务也生效
  → 正常关闭：Core::drain()，继续有界 progress，并设置关闭截止时间
    错误或超时：Core::close(reason)，完成尚未结束的写入回调
  → 停止 fd 订阅、轮询定时器和后续任务；已派发任务检查关闭状态
  → 当前 progress / 应用回调返回后，将 Core 交给控制线程
  → 控制线程调用 Core::retire()
      false：保留相关资源，后续重试；计入有上限的待清理容量
      true ：允许销毁 Core；外部仍持有的接收数据继续有效
  → 最后接收引用释放后，相应接收空间才可重新分配
```

每次回调和推进后还要检查 `Core::state()`。正常 SEND 关闭可以进入 `Closed` 而不触发错误回调，不能仅用应用的 `failed` 布尔值决定是否继续调用。`close()` 完成错误回调不代表设备已停止访问源内存；不能在回调中直接注销或释放注册区。

RPC 请求超时、协程取消或文件块取消也不等于立即取消 DMA。应用可停止等待业务结果，但连接层仍须维持已经提交的数据与上下文，直到对应完成或安全清理。当前 Core 没有通用的逐请求取消 API；是否继续读取、丢弃迟到结果或关闭整个连接，由上层协议决定。

可核对 [Core.h 的关闭接口](../../thrift/transport/urmalab/Core.h)及[独立 stream_consumer 软件示例](../../thrift/transport/urmalab/examples/stream_consumer/main.cpp)。后者覆盖小池、未提交重试、跨线程最后释放与关闭，不是完整网络程序，也不是第二个应用的设备验收。

### 32.6.5 四类应用怎样映射

| 应用类型 | producer / consumer | 接入代码与必须保留的应用职责 |
|---|---|---|
| 异步 RPC | 编码器写入注册输出；解析器读取只读输入 | 框架连接包装器对接 AsyncTransport 或等价接口；请求关联、消息边界、业务调度和请求超时保留在框架。Folly 可优先提取，但纯 Folly 包尚未交付 |
| Redis / 数据库 | 响应编码、日志或复制记录生成器；RESP 或记录解析器 | Redis 还需 C 封装、`ConnectionType`/`ae`、返回字节数与 `EAGAIN` 转换、持久化前后的事件顺序及 fork 处理。已有注册 SDS 不能直接作为 Core TX；长期存储 SET 值也不能无限占用有限 RX 窗口 |
| 文件分块、数据导入导出 | 从文件或数据源生成块；接收端校验并写入目的地 | 需分块格式、偏移、校验、续传和落盘确认。可把文件读入本连接注册输出；Core 的 URMA READ 不是文件 `read()`，也不自动获得文件页直接 DMA 或 `sendfile` 能力 |
| 读写接口、阻塞或协程服务 | 普通字节生产者与消费者 | 以 `writeCopy()` 验证接入后再替换输出分配；包装器转换同步返回值或完成通知。阻塞等待须由其他线程推进连接；协程挂起不能阻塞所属事件线程，恢复位置由应用执行器决定 |

因此，可复用程度取决于应用是否已分离“生成/消费字节”和“连接如何推进”，而不是是否使用 C++ 或 RPC。仅替换连接函数可以建立复制路径；去掉额外复制还需要把输出分配和接收引用接入应用缓冲区。对于需要按对象地址直接访问的应用，应增加与字节流分开的对象接口，不能让现有 `Core::write()` 接收原本不支持的地址。

Redis 的真实接口与示例验证范围见[33 章](33-generic-sdk-redis-review.md)；跨应用设计取舍见[27 章](27-reusable-urma-adapter-design.md)。这两类工作都不意味着迁移现有 Redis 生产实现已完成。

### 32.6.6 提取顺序和验收边界

1. **先提取连接推进代码。** 保持 Core、Native 和线协议不变，从现有适配器移出调度、重试、状态检查和关闭流程；用可控制时钟与事件的测试循环覆盖同步回调、重复唤醒、没有 CQ 的提交重试、共享 TX 暂满以及关闭后的已排队任务。
2. **再分离 Folly 缓冲区与连接接口。** `LoopPort` 对接 EventBase，`BufferBridge` 对接 IOBuf；Thrift 的扩展接口留在薄包装中。验收纯 Folly 消费者不包含 Thrift 头，再运行原 fbthrift 功能和关闭回归。
3. **用第二种应用检验通用范围。** 先提供独立字节流或文件分块示例，覆盖有界背压、消息跨输入边界、跨线程最后释放和错误关闭；若接 Redis，再交付 C 封装与事件接口，单独验证 RESP、pipeline、fork 和持久化顺序。
4. **分别记录软件与设备结果。** 独立包构建、安装、静态/共享链接和软件 provider 测试只能证明接口与相应路径；新适配器还需匹配源码与 SDK 的双机收发、故障、持续连接及内存回收验证。既有 fbthrift 结果不能直接移作新应用的性能或兼容性结论。

现有交付方式仍见 32.4 和 [SDK.md](../../thrift/transport/urmalab/SDK.md)：Linux C++20 源码、静态/共享库及 CMake package，vendor runtime 另行安装；不承诺稳定 C ABI。设计提取完成前，其他应用可按现有 Core 接口自行接入，也可以先复用源码包和软件示例验证数据流程。
