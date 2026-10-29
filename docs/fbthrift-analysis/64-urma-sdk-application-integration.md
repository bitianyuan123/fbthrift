# 新应用接入URMA：当前SDK、适配位置与可执行示例

当前机制与接入边界见[72独立机制](72-independent-mechanisms.md)：通用Core/native、Folly驱动及Prepared资源已迁到独立库。本章的流程/历史性能证据保留；此前标为待提取的能力以72章和公开头为准，不作为新制品硬件结果。

**当前实现入口：[71独立库接入](71-installed-library-integration.md)。C公共运行时和Redis安装库接入已实现，原C++Core仍保持原接口；本文有关统一domain/任意外部region的内容是设计，不是新增已交付能力。软件回归与真实设备验收分开记录。**

2026-10-27源码复核。当前独立产物是Linux C++20的 **UrmaLab 0.3.0、C++ ABI3**，
提供有序字节流、设备资源和内存寿命管理；不是socket替换库，也没有自动适配任意应用。
fbthrift首版已按[62章](62-20261027-ab-final-baseline.md)带已知缺陷定版。
本章解释现有产物和新应用的接入工作，不新增运行时代码，不重新打开本版性能实验。

2026-10-28修订：[67章](67-connection-pooling-and-event-loop.md)给出事件推进与连接池状态机；
[68章](68-native-redis-sdk-migration.md)按原生Redis源码列出修改点；
[69章](69-sdk-functional-stability-test-plan.md)盘点原生功能、性能和稳定性用例。
**现有Core/native可用于Redis适配。公共C ABI和通用事件驱动尚未交付，是复用程度的限制，不是接入前提。**
RPC输出池与数据库业务arena的统一抽象见[70章](70-shared-registered-memory-model.md)：
注册、分配和单次设备访问引用分离；长期业务对象不由连接TX/RX槽寿命决定。
[32.7独立交付设计](32-independent-urma-sdk.md#rpc-database-delivery)将两类使用方式纳入模块、源码修改和产物要求；
当前字节流接入、未来外部业务源及最终对象接收分别验收，不能以RPC消费者通过替代数据库内存合同。

## 1. 先确定拿到的是什么

| 产物/接口 | 现在已有 | 使用边界 |
|---|---|---|
| `UrmaLab::core` | `Core`、`Lease`、`ProcessMemoryPool`、`ArenaMemory`、`PollingPolicy`、`RetirementService` | Linux/C++20/Threads；不链接Folly、Thrift或Redis |
| `UrmaLab::native` | `NativeProcessPool`、`makeNativeProvider()`、真实URMA调用和退役 | 构建需要匹配的SDK头；运行需要liburma/provider/驱动/设备，vendor代码不打包 |
| `UrmaAsyncTransport` | Folly AsyncTransport、IOBuf及两个Thrift扩展接口，实际RPC已经使用 | 留在fbthrift工程，依赖Folly/Thrift；不在独立源包或安装包 |
| RPC `TransportFactory` | TCP控制建链、URMARPC3、setup executor、routing、可选prepared pool | 依赖Folly/Thrift；不是SDK提供的通用listener/bootstrap |
| `ConnectionDriver` / `LoopPort` / `BufferBridge` | [32.6](32-independent-urma-sdk.md#generic-application-integration)设计伪接口 | 尚未导出、没有可链接实现；新应用不能直接include这些类 |
| 公共C ABI / Redis绑定 | 尚未实现 | Redis可先用应用内C/C++桥；再按读写、事件和对象寿命合同适配 |

依据：[CMake](../../thrift/transport/urmalab/CMakeLists.txt)、[导出白名单](../../tools/urma-package/package.py)、
[SDK说明](../../thrift/transport/urmalab/SDK.md)、[适配器继承](../../thrift/transport/urmalab/UrmaAsyncTransport.h)。
namespace `apache::thrift::urmalab`沿用历史名称，不产生Thrift链接依赖。
库文件基名为`urmalab_core_v3`/`urmalab_native_v3`，共享库SONAME主版本3；
业务通过CMake目标消费，不硬编码库文件路径。wire v3与C++ ABI3是两套独立版本；wire兼容不保证旧C++对象布局兼容。

## 2. 导出、构建和运行现成消费者

下列第一段在本仓库根目录执行。Python3、CMake≥3.24、支持C++20的编译器/标准库和Linux开发环境须预先安装。
过程不下载依赖，不构建Folly/Thrift编译器，不生成IDL，不访问URMA设备；默认生成本机架构静态库。

```bash
set -euo pipefail
URMA_PACKAGE_WORK=$(mktemp -d /tmp/urma-sdk-use.XXXXXXXX)
# package子目录尚不存在；打包器拒绝覆盖已有输出。
python3 -B tools/urma-package/package.py \
  --output "$URMA_PACKAGE_WORK/package" --build --jobs 4
URMA_SDK_PREFIX="$URMA_PACKAGE_WORK/package/urmalab-sdk"

# 上面的打包流程已做这些消费者检查；这里展示应用方实际如何消费安装目录。
cmake -S "$URMA_SDK_PREFIX/share/urmalab/examples/stream_consumer" \
  -B "$URMA_PACKAGE_WORK/application-build" \
  -DCMAKE_PREFIX_PATH="$URMA_SDK_PREFIX"
cmake --build "$URMA_PACKAGE_WORK/application-build" --parallel 4
ctest --test-dir "$URMA_PACKAGE_WORK/application-build" --output-on-failure
printf 'SDK和日志保存在：%s\n' "$URMA_PACKAGE_WORK/package"
```

只导出源码时去掉`--build`；另一个环境解压`urmalab-source.tar.gz`后可直接以解压目录作为CMake的`-S`，
使用`-DURMALAB_NATIVE=OFF -DURMALAB_FOLLY=OFF`构建core。详细命令见[33.1](33-generic-sdk-redis-review.md#331-用户拿到源码包后实际怎样使用)。
native构建是另一种选择，须为它使用新的输出目录，并提供实际SDK头目录：

```bash
python3 -B tools/urma-package/package.py \
  --output /tmp/urma-native-package-new --build --shared --jobs 4 \
  --urma-include /path/to/deployed-sdk/include
```

这里的`/path/to/...`必须换成真实路径；编译器默认由CMake选择，可用`--cxx`指定已安装的编译器。
`--shared`选共享库，native软件测试使用ABI shim，不打开设备。构建耗时取决于机器；命令前台运行，失败停止并保留日志。
打包器不部署、不重启应用；x86生成的二进制不能直接放到AArch64，目标架构必须重新构建或使用明确的交叉工具链。

产物中`SOURCE.json`记录逐文件哈希，`manifest.json`记录平台/工具链/SDK头/验证范围；
`--build`还生成`urmalab-sdk.tar.gz`、`urmalab-sdk/BUILD.json`及各步日志。
安装包只含公共头、库、CMake package、文档/许可证和两个示例，不需要原fbthrift/Folly源码树。

现有示例都可编译，作用不同：

| 真实示例 | 验证内容 | 不证明什么 |
|---|---|---|
| [consumer](../../thrift/transport/urmalab/examples/consumer/main.cpp)及其[CMake](../../thrift/transport/urmalab/examples/consumer/CMakeLists.txt) | 安装头、链接依赖和池借还；`TEST_NATIVE=ON`时校验故意不存在的liburma路径返回受控异常 | 不实际加载设备、不收发网络数据 |
| [stream_consumer](../../thrift/transport/urmalab/examples/stream_consumer/main.cpp)及其[CMake](../../thrift/transport/urmalab/examples/stream_consumer/CMakeLists.txt) | 两个Core、SEND字节、Unposted重试、RX跨线程最后释放、取消和保留窗口 | provider以memcpy模拟DMA；不是Redis程序，不证明真实wire互通或性能 |

安装后的应用项目使用如下真实目标；`my_application`须是应用已经定义的target：

```cmake
find_package(UrmaLab 0.3.0 EXACT CONFIG REQUIRED COMPONENTS core native)
target_link_libraries(my_application PRIVATE UrmaLab::native)
# 只需软件Core时改为COMPONENTS core并链接UrmaLab::core。
```

native传递core/Threads及必要动态装载依赖；vendor头仅为native编译私有依赖，消费者不需要这些头。
旧`0.1.0 EXACT`、`0.2.0 EXACT`请求被拒绝，不能只替换库保留旧Core头编译的对象。

[2026-10-27校验](validation/20261027-baseline-document-audit.json)记录了29项导出文件与当时构建清单一致，
以及已有安装目录`/tmp/fbthrift-y-sdk-abi3-clang19`中两个消费者各1项ctest通过。
2026-10-28本轮与[该SDK构建清单](validation/20261027-y-integration/sdk-manifest.json)再比对：28项保持一致，
唯一变化是`SDK.md`说明；本轮只重新导出源码并核对随包文档，未重编译或重跑消费者/设备测试。
历史软件消费者结果不能升级为新应用/ARM硬件验收。

## 3. 接入一个连接的实际工作

```mermaid
flowchart TD
  A[应用控制面：地址、身份、连接超时] --> B[冷路径：预留退役容量，分配触页，prepare/register]
  B --> C[交换160字节Endpoint，connect/import/bind/prepost]
  C --> D[移交唯一owner线程，bindOwner]
  D --> E[应用事件循环：Core progress与PollingPolicy]
  E --> F[RX Lease交给parser，保留到最后引用]
  G[producer编码到本连接TX Lease] --> H[owner Core write]
  H --> E
  E --> I[完成回调，释放TX或通知错误]
  E --> J[drain/close，解除事件源，后台retire]
```

调用名称来自[Core.h](../../thrift/transport/urmalab/Core.h)及[NativeProvider.h](../../thrift/transport/urmalab/NativeProvider.h)：

1. 在控制线程创建/预热共享`ProcessMemoryPool`和`NativeProcessPool`，或选择每连接独立资源。
   在创建可能暴露给设备的连接资源前，通过`RetirementService::reserve()`预留退役槽；容量不足明确拒绝。
2. `makeNativeProvider()`校验并装载SDK；`Core(config, provider, memoryPool)`分配/触页/注册和准备队列。
   检查`state()==Prepared`才交换`endpoint()`；失败Core仍可能持有部分设备资源，也要走退役。
3. 应用提供地址解析、可信控制面及Endpoint交换，随后在冷线程调用`connect(peer)`。
   Endpoint不是IP地址或认证凭据。新应用不必使用fbthrift的TCP hello，但两端必须选相同兼容协议。
4. 独占移交给事件线程后调用`bindOwner()`，安装读/错误回调与对应fd/timer，启动一次有界推进。
   `bindOwner()`只记录线程身份，不提供互斥锁或并发迁移；交接前必须停止旧线程的调用。
5. 所有write/read/progress回调和状态读写在owner完成；CPU worker可产生输出或持有RX引用，
   但不能同时调用同一Core的owner API。

共享池按应用/设备/NUMA策略/权限域划分；本地context和注册段可共享，Jetty/JFR/JFC/JFCE及RX窗口仍属于连接。
Native缓存复用同远端池segment，不能消除不同peer的导入规模。pool export范围不是逐连接硬件隔离边界。
`prewarm()`只准备共享context/注册，不创建完整连接队列；RPC的prepared pool另在TransportFactory中实现。
[池容量与建链字段](15-process-pool-and-short-connections.md)给出完整布局和边界。

## 4. 事件循环不能只接一个可读fd

`PollingPolicy`只接收时间/完成数并返回动作，不读时钟、不创建线程、不执行poll/系统调用。
调度实现目前在[UrmaAsyncTransport::drive](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:996)；
独立应用须将动作映射到自己的事件循环。下面是适配要求，不是新SDK接口：

| 输入/动作 | 使用的现有API | 必须保留的行为 |
|---|---|---|
| 本地写入、需要重试 | `write()`后安排owner推进 | provider完全Unposted时无CQ可唤醒；仍须next-turn或有界timer重试 |
| CQ通知 | `eventFd()`、`consumeEvents()` | 仅`usesCqEvents()`为真时订阅；通过provider消费/ACK，不直接read JFCE fd |
| RX最后引用释放 | `releaseFd()`、`consumeReleaseEvents()` | 消费后progress；它不是跨连接共享TX释放的通用可写通知 |
| 设备异步通知 | `asyncFd()`、`consumeAsyncEvents()` | 有效fd才订阅，失败终止连接；不把故障当普通CQE |
| `Continue` | 同owner再次`progress(cqeBudget)` | 受次数/时间预算限制；budget限制CQ处理数，不是RPC数 |
| `Yield` | 投递下一轮，当前回调返回 | 不递归立即执行，不保证抢占当前parser/业务回调 |
| `Timer` | 适配层定时器，绝对截止时间 | 到期重新推进，定时器fd不交给`consumeEvents()` |
| `ArmEvent` | `Core::arm()`成功后`policy.noteArmed()`，随后再次`progress()` | 这是poll→arm→poll；`Core::arm()`本身只arm，不替调用方完成重查 |
| `WaitEvent` | 已arm且重查后才等待 | 不遗漏已排本地重试；关闭/回调重入后重新核对状态 |

一次turn可用`Core::ProgressBatch`合并RX归还通知处理，但scope必须在返回事件循环/睡眠前结束。
Native连接数据面由owner推进；共享context另有内部异步事件处理和后台退役工作，不能据“单owner”取消SDK内部同步。
`Busy`及`Adaptive+Timer`不订阅CQ通知fd，不等于设备/驱动物理IRQ为0。
收到CQE、观察到CQE、write回调、远端业务完成是不同事件，不能混成同一个完成时间。

默认也须区分层次：`PollingConfig{}`是adaptive/timer、turn8/25µs、spin上限50µs/下限8µs、idle10µs–1ms、共享timer关闭；
RPC `Options`沿用它，而直接构造`UrmaAsyncTransport`的默认参数是event。
server派发预算默认16只存在于Folly适配器/RPC Options，不在独立SDK `PollingConfig`中。
AA的gather8、turn1、固定10µs等显式配置不能自动套用新应用；budget1实测尾部退化，当前不推荐。

## 5. 接入缓冲区与序列化器

真实发送入口为`Core::acquireTx()`、`Lease::mutableData()/capacity()/resize()`和
`Core::write(Lease*, count, callback, context)`，不是任意指针的RDMA写接口。

```text
producer -> 从目标Core借TX -> 将最终编码字节写入TX -> 设置实际长度
         -> owner注册请求上下文 -> Core::write -> 等待恰好一次结果回调

Core read callback -> move RX Lease -> parser保存Lease及消费偏移
                   -> 半包继续等输入/多包按应用协议拆分
                   -> 最后引用释放 -> owner回收RX槽并归还credit
```

`write()`接受和拒绝都会消费全部输入Lease，拒绝或设备错误可同步回调；请求表必须在调用前准备好。
`Status::Ok`表示Core接管操作，不保证已经post，更不代表RPC/Redis命令执行成功。
提交后不能再访问保存的可写指针，内存注册不使字节自动不可变。
`Core::writeCopy()`提供普通span复制路径，可用于保持原应用write语义，但必须如实记为复制。

同一Core的TX可以直接write；同进程池另一Core的TX、RX lease、普通IOBuf、已注册SDS或mmap文件页不能直接write。
当前公开Lease是move-only，无通用clone/slice或外部source-pin API；RX只读，部分解析应保存`Lease+offset`，
不能提前释放整槽。最后RX释放可发生在worker线程，不意味着应用对象析构也线程安全。
静态`Core::acquireTx(resources)`可供producer线程借输出；实际提交仍回owner，关闭标记要通过应用同步协议发布。

fbthrift现有实现可参考：

- [allocateRegisteredIOBuf/makeIOBufFactory](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:471)将TX lease与IOBuf metadata结合；
  factory持有资源，可用于CPU线程同步编码，不在池耗尽时偷偷malloc/register。
- [IOBufFactoryProvider与ScopedResponseIOBufFactory](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h)把factory传给同步生成序列化代码；
  thread-local scope不能跨`co_await`、executor派发或`sendReply()`。
- [BufferedTransport](../../thrift/lib/cpp2/transport/core/BufferedTransport.h)为无AsyncSocket的连接提供可选egress回调/计量，保持Folly原vtable。

这条路径删除普通输出堆到注册发送区的staging拷贝；普通string编码写入、反序列化对象分配仍存在。
好的连接抽象加上allocator/引用寿命抽象，可以让业务IDL不变；只有read/write虚函数而没有存储所有权合同，不能透明获得零拷贝。

## 6. 关闭、隔离与应用错误语义

```text
正常关闭：拒绝新producer/写入 -> drain -> 继续progress及关闭超时
错误/超时：close(reason) -> 业务回调结束；已提交DMA不因此撤销
停止事件：解除CQ/release/async/timer，取消后续任务，等待当前回调返回
冷路径：将resources交给已预留的RetirementService；不在IO热路径执行SDK删除
资源释放：provider证明不会再访问arena AND 最后Lease/factory引用结束
```

`Core::retire()`是可能阻塞的控制API，不能按普通析构调用放到事件线程热路径。
`RetirementService::submit(slot, resources)`只提交已预留槽；服务必须活过任务和资源引用。
provider删除失败、peer静默未知或DMA不确定时保留资源并计入有限隔离容量，不能把false当安全释放。
SDK同步调用也可能阻塞，库的外层预算不能抢占该调用；[15章](15-process-pool-and-short-connections.md)保留此边界。

SEND源要等本地完成覆盖；WRITE远端窗口还受接收侧引用/credit约束；READ源还要等offer本地完成和远端READ完成确认。
业务timeout不能自动重放SET、不能切TCP悄悄重发。Core没有通用逐RPC取消API；按请求关联丢弃迟到结果属于上层协议。
`Closed`不等于所有硬件及外部引用都已销毁；`retire()==true`也不强制释放应用仍持有的RX数据。

## 7. 通用到什么程度，Redis能否使用

能够复用的是Core/native的流协议、注册/导入、批量、选择性CQE、三种传输、窗口和退役；
每个新应用仍要提供控制面、owner事件循环、连接错误/回压映射和缓冲寿命。
未来提取ConnectionDriver后可减少这部分重复实现，但现阶段它仍散布在UrmaAsyncTransport/RPC factory中，
不能把设计图中的类作为已发布库交付。

原生Redis具有C语言的`ConnectionType`和`ae`事件循环；注册SDS/对象持有及旧URMA协议属于本地修改版，
不能当作原生能力。两者的源码基点见[68章](68-native-redis-sdk-migration.md)。

| 目标 | 原因分类 | 实现位置 |
|---|---|---|
| C调用当前C++ Core | 语言适配，无需改变Core | 应用内`extern "C"`桥、opaque handle、异常隔离；不要求先发布稳定公共C ABI |
| 字节流兼容接入 | 应用绑定尚未实现 | `ConnectionType`、ae、短写前缀、接收缓冲、关闭排空和客户端 |
| 通用事件驱动 | 可复用代码尚未提取 | 应用先直接驱动Core亦可；提取后Folly和ae共享推进机制 |
| 外部数据库对象零拷贝 | 当前TX lease接口范围不足 | 扩展注册源/目标、引用寿命和配额；独立于普通复制接入 |
| IO线程迁移/fork | 跨层生命周期实现 | 停止旧线程调用后移交；父子进程与注册页规则单独实现/验证 |

GET引用持久对象、SET接收至最终value需要外部对象接口；不能长期占住连接RX窗口。
已修改Redis的`ub_stream*`不能直接替换为Core指针，但可依据两套接口合同迁移绑定；这不是无法接入的架构结论。

第二个应用若开始接入，应先以现有真实软件示例理解所有权，再在独立适配中明确上述合同；
不能将本次两个软件消费者通过写成Redis已适配、或将AA小包RPC性能写成通用SDK性能保证。
本章没有新增未测试模块、C ABI或通用驱动，既有AA定版与严格性能目标未通过的状态保持。
