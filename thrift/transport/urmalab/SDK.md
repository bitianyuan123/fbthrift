# UrmaLab core/native SDK 0.3.0

Linux、C++20、CMake 3.24+。这是从 fbthrift 工程提取的传输组件，保留
`apache::thrift::urmalab` 命名空间以兼容现有代码；core/native 没有 Thrift、Folly 或 Redis 链接依赖。
当前交付是 C++ 接口原型，要求匹配编译器/标准库 ABI；不承诺跨版本二进制兼容、C ABI 或与 Redis 线上协议互通。

2026-10-28开发交接：当前Core/native可用于原生Redis字节流适配，应用内C/C++桥即可调用。
公共ConnectionDriver/LoopPort、稳定C ABI和Redis连接绑定尚未实现；前两项可减少重复适配，但不是接入前提。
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
现有源包只有下述consumer/stream_consumer；它们未覆盖这些新增合同，不能证明数据库业务对象零拷贝。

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
