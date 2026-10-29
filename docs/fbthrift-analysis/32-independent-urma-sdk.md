# URMA 传输组件的独立交付：现有代码、接口与应用接入

当前机制与接入边界见[72独立机制](72-independent-mechanisms.md)：通用Core/native、Folly驱动及Prepared资源已迁到独立库。本章的流程/历史性能证据保留；此前标为待提取的能力以72章和公开头为准，不作为新制品硬件结果。

**当前实现入口：[71独立库接入](71-installed-library-integration.md)。C公共运行时和Redis安装库接入已实现，原C++Core仍保持原接口；本文有关统一domain/任意外部region的内容是设计，不是新增已交付能力。软件回归与真实设备验收分开记录。**

2026-10-27交付复核：当前可交付的是**不依赖Folly/Thrift的Linux C++20 core/native SDK 0.3.0/ABI3**。
完整`UrmaAsyncTransport`、RPC factory与预备连接管理仍在fbthrift工程；本章32.6的
`ConnectionDriver`、`LoopPort`、`BufferBridge`是尚未提取的设计名称，不是SDK导出类。
可直接执行的导出/安装/consumer步骤及事件、线程、内存合同见[64章](64-urma-sdk-application-integration.md)。
首版已知缺陷定版见[62章](62-20261027-ab-final-baseline.md)；以下日期记录不重新打开已结束实验。

2026-10-28设计修订：**独立库的目标同时覆盖临时编码缓冲与长期业务对象，不能以连接TX/RX池作为唯一内存模型。**
[32.7](#rpc-database-delivery)给出模块、修改单元和交付条件；[70章](70-shared-registered-memory-model.md)定义内存与访问寿命合同。
本次只修订设计。当前0.3.0/ABI3仍不支持任意注册业务对象直接收发，未新增导出接口或设备验证。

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
这是 **Linux C++20 core/native SDK 原型**；C++接口保持原ABI；同包新增C ABI1及Redis原协议运行时，当前交付见71章。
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
| C ABI / Redis adapter | opaque handle、C 回调、ae/ConnectionType、SDS/source pin | 需要单独接口与故障验收 | C stream及Redis绑定已实现；统一后端设计仍按71章边界 |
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
当前实现：
  domain owns: context + 固定布局注册arena + shared TX slots + import cache
  connection owns: Jetty/JFR/JFC/JFCE + RX/control window + stream/credit state
  operation owns: 本连接TX leases + local completion + remote READ lifetime
  retirement owns: stopped queue closure + pending DMA resources + budget charge

扩展设计：
  application owns: 业务对象、分配器、更新/快照策略
  device domain owns: context + 注册与导入服务，不绑定某种对象布局
  RegisteredRegion holds: MemoryOwner + context/权限/代际
  operation holds: region引用 + ReadPin或WriteReservation；由TransferHold保活
  connection owns: 队列、协议状态、接收承诺；不拥有全部业务对象
```

注册与安全退役属于公共库；对象分配可由库提供可选arena，也可使用应用自己的arena。
当前`ProcessMemoryPool`仍是固定TX/RX/control布局，不能据其进程级共享属性把它视为数据库分配器。
连接不能直接释放仍在使用的注册区，应用不能通过普通 `free` 结束 RX lease。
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
| 缓冲区适配 | 临时输出分配、长期对象只读引用、未发布目标预留，以及接收引用交付 | `BufferBridge`适配IOBuf或业务对象；注册服务独立于具体分配器，详见32.7 |
| 框架连接包装器 | 将框架的异步连接、读写、future 或协程接口映射到上述操作，转换返回值和错误 | 与事件循环适配分开；同一种事件循环也可能承载多种连接接口 |
| 应用协议与业务 | 消息边界、请求关联、编码、认证、超时策略、文件偏移或业务确认 | 留在应用；不要求请求/响应模型，也不要求额外 CPU 工作线程 |

`token` 是应用提供的写入关联信息，可以是队列索引、文件块编号或回调上下文，不限定为 RPC 请求编号。`producer` 只负责生成待发送字节，`consumer` 处理收到的字节；两者可以运行在同一事件线程，也可以通过明确的任务交接使用其他线程。接入需要持续推进机制，可以使用现有事件循环，也可以使用应用的专用循环；不强制采用某个事件框架或新建线程池。

连接准备与数据推进也要分开。地址解析、认证、设备资源准备和 `Endpoint` 交换可由控制线程完成，检查 `Prepared` 并成功 `connect()` 后，再移交事件线程。通用推进层可以接收已经连接的 `Core`，不强制应用增加一种 TCP 握手。两端仍须使用兼容的 Core 线协议和配置；C++ 接口相似不代表能与现有 Redis URMA 协议或 UBSocket 直接互通。

源码依据：[SDK 依赖范围](../../thrift/transport/urmalab/SDK.md)、[独立构建目标](../../thrift/transport/urmalab/CMakeLists.txt)、[当前适配器的继承关系](../../thrift/transport/urmalab/UrmaAsyncTransport.h)、[事件推进实现](https://gitcode.com/m0_55516326/urmalib/blob/main/FollyTransport.cpp)。

### 32.6.2 拟提取接口：应用提供字节，公共代码推进连接

下面是设计接口，不是可编译的当前 SDK 示例。`output` 和 `input` 均包含数据引用，不能仅保存一个裸指针。
提交始终消费输入引用；准入返回值、操作结果和安全归还分别定义，回调允许同步发生。
源/目标类型及拒绝路径遵循[70章第3节](70-shared-registered-memory-model.md#3-分离四个对象)。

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
  pin_source(application_object)           -> SendSource / 无法直接发送
  reserve_target(metadata)                 -> ReceiveTarget / 无法直接接收
                                            # 后两项属于应用扩展，不由字节流自动推断

ConnectionDriver
  attach_connected_core(core, loop, callbacks)
  try_output()                            -> output / 暂无容量 / 已关闭
  submit(parts, token)                     -> 消费 parts；返回准入结果
  submit_copy(bytes, token)                -> 显式复制到注册输出
  request_progress()                      -> 合并投递一次后续推进
  close(mode, deadline)                    -> 停止新写入并完成关闭

callbacks
  on_bytes(input)                          -> 应用解析，允许保留未消费数据
  on_result(token, status, bytes)           -> 操作结果恰好一次；错误可早于设备安全
  on_safe_release(transfer_id)              -> 安全后归还本次传输引用；不等于销毁业务对象
  on_closed(status)                        -> 已登记操作的结果已交付；不再主动交付读数据
```

关闭后若晚到producer显式调用`submit()`，仍按拒绝合同消费输入并同步报告结果；
不能将`on_closed()`解释为以后任何显式调用都不会触发回调。
`TransferHold`不依赖结果回调上下文；`on_result()`不能释放仍供设备访问的存储。
`on_safe_release()`通过独立寿命管理执行，可晚于连接关闭；释放执行器也必须活到引用归还。
无法证明设备或远端访问结束时保留并计入隔离预算，不能承诺有限时间内必然归还。
`on_closed()`不表示注册内存已释放。定时任务取消后，迟到回调仍检查任务代际和连接状态；
共享底层timer不能把取消某连接任务实现为取消所有连接任务。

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

on_result(token, status, bytes):
  更新应用状态，释放业务结果上下文；TransferHold独立保留存储
  若应用仍有待发送数据，安排下一轮尝试

on_safe_release(transfer_id):
  在合法应用线程归还传输引用；其他业务或快照引用继续有效
```

实际 `Core::write()` 还有同步返回值。包装器可以利用返回值更新内部状态，但不能在处理其回调之外再完成一次应用操作。`Status::Ok` 表示核心接受操作，不表示 WR 已提交、对端已读取或业务已完成。若 provider 确认本批完全未提交，核心保留操作以便后续推进；若无法确认提交范围，则按错误处理，不能自动换连接重放。

当前 `Core::writeCopy()` 已支持普通字节输入：它申请本连接的注册 TX、复制数据，然后进入 `write()`。
临时编码输出可通过当前TX分配接口消除该复制；已有业务对象则需要拟议的外部源接口，不能先复制到TX再称为对象零拷贝。
`submit_copy()`、`submit()`及新增回调都是设计名称，不是现有通用连接类的导出符号。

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

源码依据：[Core 的提交、复制与归还](https://gitcode.com/m0_55516326/urmalib/blob/main/Core.cpp)、[轮询决策与 CQ 订阅条件](../../thrift/transport/urmalab/PollingPolicy.h)、[进程池范围](../../thrift/transport/urmalab/ProcessMemoryPool.h)、[Native 共享注册范围](../../thrift/transport/urmalab/NativeProvider.h)。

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

Redis 的真实接口与示例验证范围见[33 章](33-generic-sdk-redis-review.md)；跨应用设计取舍见[27 章](27-reusable-urma-adapter-design.md)。Redis安装库接入现已实现，硬件与生产验收仍需独立进行。

### 32.6.6 提取顺序和验收边界

1. **先固定两类内存合同。** 以32.7与70章为边界，独立定义区域注册、对象源/目标、设备安全归还；不再以“输入必为连接TX”约束公共接口。用短寿命编码输出和跨连接长期对象两个消费者审查接口。
2. **提取连接推进与注册服务。** 从`UrmaAsyncTransport`提取调度、重试和关闭；从`NativeProcessPool`分离context/注册服务与固定槽分配。两项可分开实现，保留现有Lease路径回归。
3. **实现源与目标扩展，再绑定应用。** 先完成外部源、每SGE注册引用和有界描述符；最终对象接收另补目标预留、授权、提交及协议协商。Folly包装对接IOBuf，Redis桥对接业务引用与解析器，不把数据库语义写入公共库。
4. **按能力交付和验证。** 当前字节流包、外部对象源、最终对象目标分别记录软件与设备结果；后两项未完成时，不将包标为数据库业务对象零拷贝交付。具体断言见[69章](69-sdk-functional-stability-test-plan.md)，不新增本版基线采集。

现有交付方式仍见 32.4 和 [SDK.md](../../thrift/transport/urmalab/SDK.md)：Linux C++20 源码、静态/共享库及 CMake package，vendor runtime 另行安装；C ABI1另由UrmaLib导出，不与C++版本混用。对旧Core接口，其他应用可按现有 Core 接口自行接入，也可以先复用源码包和软件示例验证数据流程。

<a id="rpc-database-delivery"></a>

## 32.7 RPC与数据库共同约束的独立交付设计（2026-10-28）

本节是后续库版本的实现要求；不是当前0.3.0已实现能力。按**数据所有权与表示方式**选择接口，
不在库内添加`ApplicationType::RPC/Database`分支；RPC缓存对象也可能长期存续，数据库协议头也可能是临时输出。

### 32.7.1 数据路径与模块边界

```mermaid
flowchart TD
    P[库提供临时arena或应用提供业务arena] -->|MemoryOwner保活存储| G[冷路径：独立注册服务校验context、范围与权限]
    G --> C[区域准备完成：可分配对象或取得已有对象的注册范围]
    C --> R[RPC：编码到最终输出，封存为SendSource]
    C --> D[GET：取得value的ReadPin，构造SendSource]
    C --> W[SET：预留未发布value，构造ReceiveTarget]
    R --> V[公共准入：范围与额度校验，保存TransferHold]
    D --> V
    W --> V
    V --> X[公共传输：SGE、批量提交、完成与退役]
    X -->|成功或失败结果| A[应用处理结果；SET按原顺序校验与发布]
    X -->|设备及相关远端访问已结束| H[归还本次传输引用]
    H --> L{业务、快照或其他传输仍有引用?}
    L -->|有| K[对象继续存续，不由连接回收]
    L -->|无| F[分配器回收对象或缓冲；区域可继续注册]
```

图中两类分配器共用注册与传输机制；传输完成只减少本次引用，长期对象可以继续存续，**不必重新注册或再次搬运**。
结果失败可能早于设备安全，图中结果与引用归还不能合并。区域注销还须等待该区域全部对象与设备访问结束。

| 模块职责（逻辑划分，不是新增CMake目标） | 库负责 | 应用负责 |
|---|---|---|
| 设备域与注册服务 | context、注册/注销、权限/范围/代际检查、有界远端导入缓存 | 选择设备、NUMA、信任域，提供可保持地址稳定的存储 |
| 可选内存分配器 | 临时缓冲池、长期arena的通用二次分配设施及容量接口 | 可直接使用自己的分配器；对象布局、版本、快照和回收策略 |
| 源/目标引用 | `RegisteredSlice`、`TransferHold`、提交配额、结果与安全归还 | `ReadPin`保证地址稳定且内容不变；`WriteReservation`保证目标未发布且独占写入 |
| 传输与推进 | SEND/READ/WRITE、批量/CQE、流顺序、轮询策略、错误隔离与退役 | 绑定已有事件循环；消息语义、认证和业务超时策略 |
| 应用绑定 | 共用驱动的接口合同与参考实现 | RPC编码/IOBuf；Redis连接、RESP解析、对象接管、执行顺序和fork策略 |

业务arena按进程、NUMA、设备context或权限域组织；注册粒度为区段，分配粒度为对象/size class。
连接持有所需引用，不复制一份业务池。外部源不需要先借TX槽；协议头、完成映射和描述符仍需有界预算。
同一对象可被多连接并发只读发送，但更新/移动必须等待相应引用结束或创建新版本。

### 32.7.2 两类应用的接入与不可省略的约束

| 接入路径 | 拟议接口组合 | 应用修改 | 验收判断 |
|---|---|---|---|
| RPC编码输出 | 临时allocator → RegisteredSlice → SendSource | 输出allocator/IOBuf及最后引用；IDL可保持不变 | 编码直接写注册区，无额外TX搬运；不声称无序列化写入 |
| 数据库GET | 应用arena注册 → ReadPin → header/value/trailer分散发送 | value分配器、回复引用、覆盖/过期/删除/碎片整理约束 | value无需临时TX槽；连接关闭不释放业务仍持有的对象 |
| 数据库SET最终目标 | reserve未发布value → ReceiveTarget → data_ready → 原执行阶段publish/abort | 长度解析、对象布局/接管、命令顺序、条件提交与回滚 | payload直接落入最终对象；失败不可见，设备安全前不可复用 |
| 普通字节流迁移 | 现有Core::writeCopy与RX解析 | 连接、事件、错误/背压映射 | 可先完成功能接入；按复制路径记录，不称为业务对象零拷贝 |

GET的本地源注册不自动授予对端读取或写入整个数据库的权限。READ源、WRITE目标另有授权、范围和远端访问寿命。
WRITE最终目标必须预留并让对端获知；READ须保持源至远端完成。段描述随建链或已有控制消息携带，
不能以“无额外通信”为由省略必要授权/完成信息，也不能假定未知目的地址无需协商。
只有透明字节流接口时，库无法推断任意数据库对象布局和命令提交点；最终目标需要应用协议/分配器接点。
fork/COW与注册页、DMA并发的规则须由应用和provider联合验证，不能从通用引用接口推出已支持。

### 32.7.3 修改单元、交付物与验证顺序

| 修改单元 | 对应现有文件或边界 | 必须完成的修改 |
|---|---|---|
| 注册与分配解耦 | `NativeProvider.h/.cpp`、`ProcessMemoryPool.h/.cpp`、`ArenaMemory` | context/注册服务接受应用存储；原固定槽分配器保留为一种使用方式 |
| 输入与完成引用 | `Core.h/.cpp`的Lease、writeInput、Part/Flight、close/retire | 接收外部源/独占目标；保留TransferHold至安全；新输入需独立描述符准入，不能沿用“数量≤TX槽”作为唯一证明 |
| 每段注册信息 | `Span/WorkRequest/ReceiveRequest`、Native `postBatch/receiveBatch` | 携带每段注册引用并校验；单context多region/SGE能力按设备验证，不能仅凭结构中有tseg字段宣称支持 |
| 远端范围与兼容 | Endpoint、Core READ/WRITE控制帧、Native远端窗口 | 新目标/区域描述、权限与代际；协商能力与协议版本；本地源扩展不强制改变SEND线上格式 |
| 公共推进与绑定 | `UrmaAsyncTransport`、RPC factory、独立examples | 提取推进/关闭；保留Thrift扩展；交付长期对象参考消费者，再接原生Redis连接与内存 |

以上按文件组和接口变化评估修改量；不是仅增加一个Redis连接文件，也不要求一次改写全部数据库分配器。
实现可分提交，但长期业务源和最终目标是设计验收项，不能因RPC示例先通过就从独立库目标中删除。

| 交付物 | 当前状态 | 后续交付内容 |
|---|---|---|
| 源码/头/静态或共享库/CMake package | core/native 0.3.0已可导出 | 扩展内存接口、实现及兼容表；涉及布局时新ABI，两侧协议变化时单独标记wire版本 |
| 分配与引用说明 | 当前连接TX/RX规则已提供 | 自有arena与库arena两种接入示例，线程与安全归还合同，注册/保留/隔离预算 |
| 应用绑定 | fbthrift内已有Folly/Thrift绑定；独立包未含 | 纯Folly绑定及Redis应用内C桥/ConnectionType/ae绑定，按所支持能力分别标注 |
| 独立参考消费者 | 现有consumer与stream_consumer为软件示例 | 临时编码输出、跨连接长期对象源、未发布最终目标三个示例；不得依赖Thrift内部头 |
| 验收材料 | 已有软件测试与限定fbthrift实测 | [69章](69-sdk-functional-stability-test-plan.md)的设备寿命断言、应用原生语义、对应双机功能/稳定性/性能证据 |

源包自带的[SDK.md](../../thrift/transport/urmalab/SDK.md)必须说明当前能力和以上缺项；不能只链接源包未携带的仓库章节。
现有打包器仍只导出现有代码，本次不增加空模块、虚构目标或修改包版本。

热路径验收同时记录：注册/import调用、隐式复制字节、描述符占用、额外保留对象字节、CPU/操作、吞吐与尾时延。
严格路径的同步注册、临时描述符分配或隐式搬运次数应为零；容量不足返回背压，后台扩容完成且访问权限就绪后才发布。
复用同源RPC负载确认新抽象未引入锁/分配开销；数据库增加覆盖/删除/慢读者/最终目标失败场景。
小对象显式复制可作性能对照，不能替代严格路径验收；本节不把既有AA结果推广为新公共接口已达标。
