# UrmaLab C++ SDK 0.3.0 / UrmaLib C SDK 0.1.0


## 同包交付的两个传输接口

`UrmaLab::core/native`保持0.3.0、C++ ABI3和UBL1 wire v3，原RPC调用、默认配置及收发实现不改。
新增`UrmaLib::transport`是0.1.0、C ABI1的独立C运行时，公共头在`<urmalib/...>`。
它从已有Redis URMA传输提取通用字节流、注册对象池、客户端驱动、完成与退役、日志/PROF；
`compat/redis_runtime`名称表示旧线协议的来源，不依赖Redis、RESP、SDS、robj、Folly或Thrift。
C运行时保留`ub_*`接口和原wire 1–6，不能与UBL1 v3按相同版本号互通。
两种接口可以同包构建和安装；当前仍是两套协议实现，不声称已经合并context或注册池。
C的对象源/最终目标能力没有自动加入旧C++ Core，原RPC的IOBuf fast path也没有改为调用C复制接口。

C运行时已经提供：

| 公开头 | 已有能力与约束 |
| --- | --- |
| `ub_stream.h` | 已接受控制fd的建链、短读写、源引用、注册TX reserve/release、WRITE与READ offer、最终注册目标、事件源、初始化/关闭/隔离维护 |
| `ub_client.h` | 数字地址connect、异步/同步推进、绝对deadline、prepared源、借用RX；通知fd不能直接收发业务字节 |
| `ub_registered_pool.h` | READY-only分配/free/capacity、后台扩容注册、统计；backend/context/segment/pin结构不公开 |
| `ub_resource_config.h` / `ub_limits.h` | 保留原配置解析、准入预算及软件上限；不是硬件最大传输能力声明 |
| `ub_prof.h` / `ub_stats.h` / `ub_log.h` | 原采样与资源/传输计数；禁用采样的C热路径仍只有原单次relaxed load |
| `ub_stream_adapter.h` / `ub_client_adapter.h` | 高级绑定的同调用fresh-PID接口；不得缓存PID、跨回调沿用或绕过owner检查，普通应用优先使用普通API |
| `identity.h` | 版本、ABI、provider、wire、源码哈希，结构大小和provider一致性校验；无设备初始化 |

注册对象源可以跨兼容context内的连接共享，但源必须来自公共对象池、内容和地址保持不变。
任意外部allocator的多region注册、统一跨两种协议后端的MemoryOwner/TransferHold接口仍是后续设计；
不能把现有对象池当成任意地址均可零拷贝。源retain/release钩子运行于绑定owner，只做引用记账；
不能阻塞、fork、执行应用回调或重入stream。最终目标跨EAGAIN保留设备访问寿命，
调用者不得移动/复用或读取未完成目标。结果失败与安全释放仍是不同事件。

### C运行时构建、安装和消费

```bash
cmake -S urmalab-source -B build-c-mock \
  -DURMALIB_TRANSPORT=ON -DURMALIB_PROVIDER=mock \
  -DURMALAB_NATIVE=OFF -DURMALAB_FOLLY=OFF \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_INSTALL_PREFIX=/opt/urmalib-mock
cmake --build build-c-mock --parallel 4
ctest --test-dir build-c-mock --output-on-failure
cmake --install build-c-mock
```

真实provider改为`-DURMALIB_PROVIDER=native`，并给出`URMA_INCLUDE_DIR`和`URMA_BOND_INCLUDE_DIR`，
分别包含部署版本的`urma_api.h`、`urma_ubagg.h`。C runtime与旧C++ Native可独立启用，
`URMALAB_NATIVE=ON`控制后者；没有device时不会把native变成mock。
推荐native/mock使用不同安装prefix。库名也分开：
`liburmalib_transport_native_v1` / `liburmalib_transport_mock_v1`，SONAME为`.so.1`。
C ABI1冻结当前公开结构；未来不兼容变化必须改ABI代号，不能只覆盖同名so。

```cmake
find_package(UrmaLib 0.1.0 EXACT CONFIG REQUIRED COMPONENTS transport native)
target_link_libraries(my_c_application PRIVATE UrmaLib::transport)
```

mock消费者将component `native`改成`mock`。组件不匹配配置失败。
也可使用`pkg-config --cflags --libs --static urmalib`；`--variable=provider`输出`native`或`mock`，
`--variable=library_name`输出实际库名。pkg-config只报告安装元数据，应用启动还应调用
`urmalib_check_abi(URMALIB_ABI_VERSION, sizeof(ub_config), sizeof(ub_stats))`和
`urmalib_require_provider()`；不匹配直接失败，不允许静默回退。

安装的`share/urmalib/examples/consumer`是独立纯C工程：
`urmalib_consumer`验证任意二进制字节、短写与信用；`urmalib_object_consumer`验证同一源在两连接发送，
提前释放业务引用后继续保活，以及READ到最终目标的pending/完成/ACK。
这些数据测试仅在显式mock运行；native消费者只核对身份，并打印未执行设备测试，不能作为DMA证明。
CTest还保留提取的pool、注册源、WRITE、READ目标与native API doubles故障测试。
`c/tests/check_extraction.py --redis-source /path/to/redis`可只读比较冻结Git对象与迁入的C算法，
不要求Redis工作树仍保留原文件，也不是独立构建依赖。

事件集必须在每次推进后刷新；CQ通知由库消费，不由应用read通知fd。
同步客户端只在允许阻塞的调用上下文推进；异步客户端按既有合同至少每10ms维护一次，
用于期限、重试、TX完成和退役。`begin_close`后仍需维护，最终destroy可能转入有预算的隔离。
`ub_stream_destroy[_ex]`通过owner校验后，无论返回0还是`-1/EBUSY`都已接管stream，
调用者不得再访问或重试destroy；只有`ECHILD/EPERM`校验拒绝不会转移所有权，须由原owner清理。
`ub_client_close`在原进程调用时同样消费client，包括超时和隔离失败；fork子进程的`ECHILD`不消费。
暂不宣称新增多I/O线程、任意fork/provider组合或真实设备性能已经验收。
原API及native策略保持，软测试证明提取/ABI/寿命，真实收益还要由同配置硬件对照确认。

C runtime及迁入测试使用各文件保留的BSD-3-Clause，完整条款在
`compat/redis_runtime/LICENSE-BSD-3-Clause.txt`，安装至`share/urmalib`。
原C++ Core/native仍使用原Apache-2.0，不重新标注迁入C代码的许可证。

## 原C++ Core/native接口及后续公共内存设计

Linux、C++20、CMake 3.24+。这是从 fbthrift 工程提取的传输组件，保留
`apache::thrift::urmalab` 命名空间以兼容现有代码；core/native 没有 Thrift、Folly 或 Redis 链接依赖。
本节的Core/native是C++接口原型，要求匹配编译器/标准库ABI；不承诺跨版本二进制兼容，也不是上节C运行时的wire。

2026-10-28开发交接：当前Core/native可用于原生Redis字节流适配，应用内C/C++桥即可调用。
针对C++ Core的公共ConnectionDriver/LoopPort和统一外部内存门面仍未实现；上节新增C运行时已提供独立C合同，不改变本Core的输入限制。
外部数据库对象零拷贝需要扩展当前仅接收本Core TX lease的写接口；普通复制接入不依赖此扩展。
独立Core尚无真实双机性能harness。两个consumer只验证软件接口与寿命，不证明Redis已适配。
事件循环绑定须区分SDK的JFCE通知fd和应用socket读写状态；通知由SDK消费/ACK，实际数据由Core推进取得。
预备未连接资源与复用已建立会话是不同优化，不能由共享注册池推出池命中免握手。
完整后续设计保存在fbthrift仓库`docs/fbthrift-analysis/32-independent-urma-sdk.md`第32.7节及66–70章，
不包含在此独立源码包；本次说明更新不改变API、wire或ABI版本。

## RPC与数据库的内存边界

**本节规定后续扩展的设计要求；表中的外部源、最终目标及新类型尚未实现。**
当前0.3.0可接本Core的TX Lease；`NativeProvider`把本地SGE限定在一个arena，并使用同一注册segment。
仅链接当前库不能把已注册的数据库value直接传给`Core::write()`；其他Core的TX和RX Lease也不能作为该输入。

| 使用方式 | 应用负责 | 公共库应负责 | 当前能力 |
|---|---|---|---|
| 临时编码输出 | 编码到最终注册缓冲，完成后不再修改 | 借还注册缓冲、完成与安全退役 | 本连接TX Lease已有；编解码器需接入分配接口 |
| 长期业务源 | 在业务arena分配value；只读引用防释放、修改及移动 | 接受应用arena的注册引用；多连接独立持有同一对象至设备安全 | 外部对象接口尚缺；可先用显式复制完成字节流适配 |
| 最终业务目标 | 预留未发布对象；解析/校验后按业务顺序发布或撤销 | 直接设备写入目标、范围与授权、失败保活和安全归还 | 当前READ目标是连接RX槽；通用最终目标尚缺 |

拟议逻辑对象为`MemoryOwner`（存储所有者）、`RegisteredRegion`（context/权限/代际）、
`RegisteredSlice`（区域内范围）、`TransferHold`（单次设备访问持有）。应用可使用库的可选arena，
也可保留自己的allocator；公共注册服务不能依赖固定TX/RX布局，不判断应用属于RPC还是数据库。
注册按区段进行，对象在区段内二次分配；不按连接复制业务池，也不在GET/SET热路径注册。
同地址在不同设备context中可能需要不同注册；本地SEND源无需自动授予对端READ/WRITE权限。

```text
临时输出：编码 → 封存注册缓冲 → 提交 → 设备安全 → 归还传输引用
长期源：业务对象 → ReadPin → 提交 → 设备安全 → 归还传输引用
        业务/快照的其他引用仍可使对象继续存活
最终目标：WriteReservation预留 → 设备写入 → data_ready → 应用校验与发布
          失败不发布；设备安全前仍保留存储，不重新分配或投递
```

`ReadPin`须保证地址稳定且内容不变；`WriteReservation`须保证尚未发布的目标独占写入。
拟议`on_result`报告一次结果，失败可早于设备安全；`on_safe_release`仅在证明安全后归还传输引用，
无法证明时保持隔离。引用必须独立于结果回调保存，并在应用允许的线程释放；两种回调都可能同步发生。
连接关闭不销毁业务仍持有的对象；长期对象接管接收块后需补充RX容量，不能耗尽固定连接窗口。
数据库还需适配parser、对象接管、更新/碎片整理、命令顺序及fork/provider合同；IOBuf包装不能替代这些规则。

实现扩展需修改Core输入与有界描述符、每SGE注册引用、外部接收目标和必要的协议协商。
READ仍需远端完成依据，WRITE目标须预留授权；控制描述可搭载已有消息，不能省略必要的安全通信。
后续交付须提供临时输出、跨连接长期源、未发布目标三个独立消费者和相应故障验证。
原C++ Core的消费者仍是下述consumer/stream_consumer；它们未覆盖本节拟议的统一外部内存合同。
上节新增的C对象消费者验证C后端已有对象池接口，不能据此宣称Core获得了同一能力。

## 当前版本与传输行为

2026-10-27：Core/adapter将每操作最大Part矩阵改为有界总描述符池，Core对象布局改变，
包升级为0.3.0、ABI代号3。Provider、Config及public write签名不变，wire保持v3，
但旧Core头编译的消费者不能直接链接新库。安装库使用`liburmalab_core_v3`和`liburmalab_native_v3`，
共享库SONAME后缀`.so.3`；不提供无版本或`_v2`别名。
旧0.1.0/0.2.0的CMake EXACT请求均拒绝；所有C++消费者必须使用同版本头重新编译。
导出目标仍为`UrmaLab::core/native`，业务不应硬编码文件名。

Core按连接TX租约配额预分配固定地址Part环；Operation仅保存区间，FIFO完成回收。
不增加Folly依赖，不改变注册arena、协议或每连接TX配额。Folly adapter的暂存lease链池不包含在
独立core/native包内；描述符池不是进程注册池，两者作用不同。性能与目标验证在fbthrift仓库
`docs/fbthrift-analysis/59-20261027-y-dispatch-and-transport-cost.md`记录，独立源码包不携带RPC性能报告。

2026-10-26：`Config::callbackBatchWrites`当前默认false；显式true可开启。在一次已poll CQ前缀触发的同步完成/接收回调内，
`write`先排入有序队列，回调范围结束立即pump；独立write、递归progress和peer FIN前需要的flush仍即时推进。
不等待批满、不跨owner yield；首响应可能等待同批后续回调，使用false可做同制品对照。
`Counters::callbackBatchedWrites`记录被合并即时pump的写次数，不能代替实际WR/post。
1200 RPC对照未命中该范围，默认已恢复false；初次84c交付曾默认true。
初次增加字段时Config/Counters内存布局改变，安装库与C++消费者必须同时重新编译，0.1.0不提供跨提交ABI保证。

### 批量来源的计数

Rocket的异步`writeChain`在client的`FlushManager`和server的`WriteBatcher`合链之后调用；
一条chain可能包含多个RPC的注册Part。Core一次`write`会立即按`batchSize`提交这些Part，
不需要再等待一个轮次或批满；同步CQ回调合批不覆盖这一调用位置。

`Counters`增加以下连接生命周期计数，输出时固定大小，不采集逐请求日志：

- `acceptedWriteOperations`、`acceptedWriteParts`和`writePartsHistogram`：进入Core的有效写及Part数量；
  拒绝写不计数。一条write不是一条RPC，Part也不是WR；大Part可拆成多个SEND WR。
- `acceptedBatchPosts`、`acceptedBatchWrs`和`acceptedPostWrsHistogram`：provider明确接受整批后的次数和WR数。
  `attemptedBatchWrs`包含重试，`unpostedBatchPosts`和`uncertainBatchPosts`单独记录失败类型；
  不确定提交即便有一部分实际进入设备，也不能记为明确成功。
- 两个直方图均为七桶，上界`1,2,4,8,16,32,overflow`。计数包括预热和排空；
  成功post计数包括WRITE/READ的批内控制WR，排除SEND独立FIN，不等于业务窗操作数。

实际成功批量应使用`acceptedBatchWrs / acceptedBatchPosts`；旧`sendWrs / postCalls`还混入
Unposted重试及SEND独立FIN。先用输入Part分布区分上游交付的小chain与传输拆批，再决定优化，
不能仅凭平均值低于`batchSize`认定发生了适配器缺陷。此变更增加`Counters`字段，库和消费者须一起重编译。

### 同一写操作内的多源 SEND

`Config::sendGatherParts`默认1；显式2–12开启多源SEND。benchmark对应
`--urma_send_gather_parts=N`。只取本次`Core::write`已经交付的连续注册Part，
每WR仍有一个24字节流头，后接至多N个payload SGE，总payload不超过
`min(sendChunkBytes, slotBytes)`；默认CTP最多4072字节。不跨写操作、不跨连接，
不等待新Part或批满，不复制payload，不新增协议消息。WRITE_IMM/READ必须保持N=1。

```cpp
// Owner线程；所有descriptor在冷构造期预备。
for (auto& already_ready_operation : submissions) {
  frame = gather_consecutive_parts(already_ready_operation,
      /*parts=*/N, /*bytes=*/min(sendChunkBytes, slotBytes));
  post(header(frame.offset, frame.bytes), frame.registered_spans);
  // Completion: 同一个Flight的每个Part累计自己的completedBytes。
  // Unposted: 按Flight保存的Part/bytes逐项回滚postedBytes。
  // Uncertain: 整批失败，不重放；源Lease保留至安全退役。
}
```

Native需要JFS的设备上限和创建Jetty后实际上限均达到`1+N`；JFR仍为1，
不与独立perftest的收发SGE参数耦合。不支持时建链失败，无隐式复制或降级；
diagnostic包含`send_gather_parts`、`advertised_max_send_sge`和`actual_jetty_send_sge`。
接收端线格式、片段顺序和单连续RX缓冲保持兼容，无需额外SG描述交换。

`gatheredSendWrs/Parts/Bytes`只记录明确接受且合并至少两个Part的SEND；单Part没有假命中。
这些统计不能直接换算RPC：一个Part可跨多帧，Rocket一条chain可包含多个请求。
效果要同时比较实际WR、post、CQE、CPU/RPC、QPS及尾延迟；SG减少WR时WR/post也可能下降，
不能把较低WR/post本身当回退。聚合帧的RX Lease可能被其中多个请求共同持有，仍按最后引用归还。
本地fake/shim验证的是字节、寿命和SDK参数合同。fbthrift已有指定配置的双机gather实测，
但不能据此宣称独立SDK、第二应用或任意负载的CPU/NIC收益与非回退已经验收。

启用时额外冷分配`txSlots * N`个`(Part*, bytes)`完成映射；默认1不分配该表。
`WorkRequest`最多13个span，Native使用固定扁平SGE scratch，只初始化有效前缀，热路径不申请描述符。
`Config`、`Counters`、`WorkRequest`布局均已变化，所有库及C++消费者必须一起重新编译。

## 离线构建与安装

源包不下载依赖。core 只需 C++20 标准库、Linux 用户态接口和 Threads；native 构建另需目标 SDK 的 URMA 头文件。
SDK vendor 代码和 liburma 不包含在包内；native 运行时通过 `dlopen` 加载部署环境的 liburma。

```bash
cmake -S urmalab-source -B build -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DURMALAB_NATIVE=OFF -DURMALAB_FOLLY=OFF -DCMAKE_INSTALL_PREFIX=/opt/urmalab
cmake --build build --parallel 4
ctest --test-dir build --output-on-failure
cmake --install build
```

native 增加 `-DURMALAB_NATIVE=ON -DURMA_INCLUDE_DIR=/path/to/deployed-sdk/include`。
默认静态库；`-DBUILD_SHARED_LIBS=ON` 可构建共享库。构建过程的 tests 使用 fake/shim，不访问 UB 设备。
实际应用需单独校验 runtime/provider/设备/权限和 ABI；`SOURCE.json`、打包器生成的 `BUILD.json` 记录身份。

## 消费者只依赖安装目录

```cmake
find_package(UrmaLab 0.3.0 EXACT CONFIG REQUIRED COMPONENTS core native)
target_link_libraries(my_app PRIVATE UrmaLab::native) # 传递依赖 core、Threads 和 dl
```

core-only 应用只请求 `core` 并链接 `UrmaLab::core`。配置消费者时传 `CMAKE_PREFIX_PATH=/opt/urmalab`。
头文件采用 `#include <urmalab/Core.h>`，可参照 `examples/consumer`；该例验证池寿命和链接，不是网络 benchmark。
消费者不需要 SDK 头文件、原 fbthrift 源码目录或 Folly。

## 应用接入责任

1. 冷启动：配置 pool/domain，准备注册内存和 native context，预留连接和退休容量。
2. 控制面：异步交换两端 `Endpoint`，调用 `connect`；身份认证、地址解析和连接路由由应用提供。
3. 事件循环：一个 owner 驱动 `Core::progress`，映射 CQ/release/async fd、timer、yield；event 使用 poll-arm-poll。
4. 输出内存：从注册池借 lease，编码最终输出，`Core::write` 后不再修改源；拒绝路径也消费 lease。
5. 接收内存：在回调中移动/持有 RX lease；最后引用释放后才归还窗口，跨线程 release 按既有发布协议处理。
6. 关闭：区分业务 timeout、协议 quiescence、provider retire、最后引用析构；不确定 DMA 保持隔离，不能切 TCP 重放。

`Provider` 是设备接口；`Core` 是有序字节流及 SEND/WRITE_IMM/READ 协议；`PollingPolicy` 决定调度动作；
`ProcessMemoryPool`/`NativeProcessPool` 管理进程资源。进程池不等于共享 CQ，也不代表跨权限域隔离。
注册不使普通堆 buffer 自动零拷贝，应用仍须接入编码输出分配与 RX 最后引用。

当前源包不含 `UrmaAsyncTransport`、Rocket `TransportFactory`、Thrift IDL/编译器或 liburma vendor 二进制。
Folly/Thrift adapter 在原工程内验证，仍依赖 Thrift 的 BufferedTransport 与 IOBufFactoryProvider；不能把它当通用 Folly 库。
Redis采用C的ConnectionType/ae接口，可通过应用内C/C++桥调用本SDK；稳定公共C ABI不是接入前置。
仍需连接/事件/缓冲寿命及两端协议适配，不能直接链接旧Redis URMA传输句柄，业务对象零拷贝另按上节扩展。

## 产物与验收范围

- `include/urmalab/`：core/pool/policy 与可选 native 头。
- `lib*/liburmalab_core_v3.a`或`liburmalab_core_v3.so.0.3.0`（SONAME `.so.3`），可选native同规则。
- `lib*/cmake/UrmaLab/`：可迁移安装目录的 CMake package/targets。
- `share/urmalab/`：本文、Apache-2.0 license、外部消费者例子。
- 源码归档、制品归档及 SHA256/构建配置；并非独立仓库发布或稳定 ABI 版本。

本地软件测试和安装目录迁移验收不能证明目标设备性能、错误完成、故障恢复和持续短连接资源稳定性。
