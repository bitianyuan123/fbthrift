# URMA 传输组件的独立交付：现有代码、接口与应用接入

2026-10-23 I更新：31功能、六项双端退役、两项record全部通过；退役收尾降到30.5–46.3ms而通知数量级不变。短周期timer系统调用得到采样支持，本轮新增可选同EventBase共享timer，目标收益待J；详见[37章](37-20261023-i-retirement-and-timer-profile.md)。以下H/G/F.2状态按各自版本保留，当前步骤为19.J。

2026-10-23 H更新：六项双端退役终态已通过，SEND K4的10µs cap提高吞吐并增加系统态CPU；本轮新增退役调度/时钟修改尚待设备验收，见[36章](36-20261023-h-retirement-and-idle-cap.md)。Provider新增默认false的重试提示，旧二进制SDK/派生provider消费者须重新编译。

2026-10-23。实现基于本仓库 `thrift/transport/urmalab`，保留原命名空间和 wire v3。
本轮已增加独立源码导出、CMake 安装/导出、静态/共享库构建和迁移安装目录后的外部消费者检查。
这是 **Linux C++20 core/native SDK 原型**；没有新增稳定 C ABI，也没有迁移 Redis 现有协议。
本地验证与目标设备验证分别记录在[验证清单](validation/20261023-modular-optimization.json)。

后续审阅见[33章：构建、独立消费者与Redis差距](33-generic-sdk-redis-review.md)。已修复源码嵌入时的公共头路径，新增字节流/背压/跨线程释放软件例子；F.2目标性能与仍未通过的资源退役见[34章](34-20261023-f2-performance-and-next.md)。这两项不能由旧SDK构建检查代替。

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
`find_package(UrmaLab 0.1.0 EXACT ...)` 不代表任何 0.1.x 之间的二进制兼容承诺。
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
find_package(UrmaLab 0.1.0 EXACT CONFIG REQUIRED COMPONENTS core native)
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
新实现双机复测入口见[19 章](19-performance-diagnostics-workflow.md)，系统性方法见[28 章](28-app-on-urma-performance-method.md)。
