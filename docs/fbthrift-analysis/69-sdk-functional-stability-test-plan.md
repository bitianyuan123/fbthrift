# 原生用例盘点与 app on URMA 工程验收

核对日期：2026-10-28。**原生用例可以构成应用语义验收主体；修改测试连接设施后才能验证 URMA。原生 benchmark 可复用负载生成，但不能单独完成注册内存、设备故障及长期资源稳定性验收。** 本页明确“已有用例、采用方式、补充断言”，不把未接入等同于缺少测试能力。

本页不增加 AA 交付前置条件，不声明以下用例已经执行。基线见[第 62 章](62-20261027-ab-final-baseline.md)，构建及人工采集见[第 65 章](65-developer-performance-manual.md)，Redis 适配修改点见[第 68 章](68-native-redis-sdk-migration.md)。

## 1. 源码范围与测试分类

|对象|固定源码与范围|用途|
|---|---|---|
|fbthrift 原生|`ed498f3ec3500706322fe761a69513d72a8e9a70`；本页选取的原生测试和 benchmark 文件与当前树一致|协议、RPC、流、超时、负载与重复场景|
|Redis 原生|8.10.2，`498ecd0d6d007db11ddb3aea9428552598a78622`，以 `git show` 读取|RESP、命令、连接、缓冲、持久化、benchmark|
|本工程新增|`thrift/transport/urmalab/tests`、`thrift/transport/urma_rpc`、`thrift/benchmark/transport_lab`|URMA 状态机、注册内存和当前 RPC 验证；不称为原生 fbthrift 用例|
|历史修改版 Redis|同级工作树 `d06076e7ac125b41bf938220af15cf0238be37af`|仅参考旧适配经验；不计入原生 Redis 覆盖|

- **EventBase** 是 Folly 事件循环对象；本页写“IO 事件线程”。源码 `_eb` 表示在该线程执行，`_tm` 表示工作线程执行。
- **测试连接设施（fixture）** 是建立服务端、客户端、连接、故障注入及清理资源的代码。
- **完成队列项（CQE）** 是设备完成通知；应用响应完成、CQE 到达与最后缓冲引用释放不是同一事件。
- **采用**表示确定列入后续验证；**已通过**必须有实际执行证据。本页只确定前者。

```mermaid
flowchart TD
    A[已有用例与原始断言] --> B{是否只访问内存中的协议对象}
    B -->|是| C[直接复用<br/>验证协议，不计为传输覆盖]
    B -->|否| D{断言是否要求 socket 专属行为}
    D -->|是| E[保留 TCP 原用例<br/>以 URMA 信用或完成事件补等价状态]
    D -->|否| F[参数化建链、事件推进与关闭<br/>保持业务输入和断言]
    F --> G{两端是否实际使用 URMA 数据面}
    G -->|否| H[判定未覆盖<br/>不得回退 TCP 后报通过]
    G -->|是| I[执行原断言<br/>追加完成次数和资源寿命断言]
    I --> J{排空或故障隔离是否满足合同}
    J -->|是| K[计入所选应用功能覆盖]
    J -->|否| L[报告适配或传输缺陷]
```

## 2. 原生测试总体范围与充分性

以下是目录族和代表入口的盘点，不声称统计了每个动态生成测试实例。Redis Tcl 的循环、参数化标题及标签会改变实际执行数，必须以运行时选取清单为准。

|工程与原生目录族|现有场景|对 app on URMA 的作用|
|---|---|---|
|fbthrift `thrift/test`、`cpp2/protocol/test`|协议编码、截断输入、字段演进、分段 IOBuf、对象共享/释放|直接复用无网络断言；注册缓冲的设备寿命另测|
|fbthrift `transport/rocket/test`|request/response、oneway、metadata、超时、批量写、stream、取消、连接关闭、背压|替换 fixture 后作为 RPC 功能主体；socket 故障设施需改造|
|fbthrift `async/tests`|sink、协程、异常、取消、订阅和对象释放|采用与产品声明一致的北向能力；unary 通过不能覆盖 sink|
|fbthrift `cpp2/test/e2e`|interaction 有状态会话、创建/终止、串行执行、流延长会话寿命|产品声明 interaction 支持时加入，不以连接复用代替会话语义验证|
|fbthrift `cpp2/test`、`test/benchmarks`、`conformance/stresstest`|协议/API 微基准、串行 RPC、stream、并发与开放到达负载、固定次数/时长/连续模式|复用负载；CMake 注册和外部依赖见第 4 节|
|Redis `tests/unit`|RESP、认证/ACL、连接、事务、订阅、阻塞、query/reply buffer、输出限制、内存、过期、脚本、functions、各数据类型|首批采用与传输边界直接相关集合；完整业务回归保留其他命令语义|
|Redis `tests/integration`|RDB/AOF、重写竞争、复制/PSYNC、IO 线程、failover、shutdown、CLI/benchmark|验证持久化/多进程共存；不能默认认为复制链路已改 URMA|
|Redis `tests/unit/moduleapi`、`tests/modules`|模块事件循环、线程阻塞、命令、数据类型、fork、持久化|按模块支持范围加入；不只跑 GET/SET|
|Redis `tests/cluster`、`tests/sentinel`、`unit/cluster`、`unit/tls.tcl`|分片、迁移、故障切换、复制选举、监控与 TLS|初期保留 TCP/TLS 并测 URMA 客户端共存；链路转换需独立适配|

|验收项|原生能力是否足够|额外工作|
|---|---|---|
|应用正常语义|大部分已有；原生连接仍走 TCP/Unix socket|改 fixture，保留输入与断言，确认实际数据面|
|性能负载|已有常用负载；各工具计时口径不同|双机、同负载 TCP 对照、双端 CPU、注册容量与阶段时间|
|稳定性|已有有限重复、随机、大值、慢读、关闭及持久化竞争|追加 URMA 资源趋势、最后引用、退役和隔离上限|
|设备故障与权限|不足；原生应用不认识 URMA 队列/segment|CQE、部分提交、DMA 停止、设备错误和内存权限专项|

```text
应用语义验收 = 原生断言 + URMA 连接设施 + 实际数据面证据
传输验收 = SDK 状态机测试 + 应用适配层测试 + 真设备边界/故障测试
发布验收 = 上述两项 + 性能对照 + 有界稳定性运行 + 已声明部署能力
```

## 3. fbthrift 原生功能用例的具体选择

### 3.1 无网络用例：直接复用

|源码|准确测试名|现有断言与用途|
|---|---|---|
|[ProtocolTruncatedDataTest.cpp](../../thrift/test/ProtocolTruncatedDataTest.cpp)|`TruncatedList`、`TruncatedSet`、`TruncatedMap`、`TuncatedString_Compact`、`TuncatedString_Binary`|完整输入可解析，截断产生规定异常；保留源码中的 `Tuncated` 拼写|
|[CompactProtocolTest.cpp](../../thrift/lib/cpp2/protocol/test/CompactProtocolTest.cpp)|`ParsesOriginalViaRead`、`ParsesUpdatedViaRead`、`ParsesOriginalManually`、`ParsesUpdatedManually`|字段演进、未知字段与手工解析一致|
|[BinaryProtocolTest.cpp](../../thrift/lib/cpp2/protocol/test/BinaryProtocolTest.cpp)|`IOBufChainProtocolMethodsRoundTrip`、`CompactIOBufChainProtocolMethodsRoundTrip`、`IOBufChainCpp2OpsRoundTrip`|分段 IOBuf 的字节和协议往返|
|同上|`ChainReaderHandlesSplitFieldHeaderAndPrimitive`、`ChainReaderHandlesSplitFloatingPointVectors`|字段头、整数、浮点数据跨段解析|
|同上|`ChainReaderSharesManagedBinarySegments`、`ChainReaderSharesManagedBinarySegmentsWithIOBuf`|受管缓冲共享、最后引用与释放次数；原缓冲并非 URMA 注册内存|

以上 GoogleTest 文件当前没有本工程 CMake 独立目标；采用时补 IDL 生成和构建注册。2–4 GiB 字符串边界测试单列大内存测试，不放入设备快速回归。

### 3.2 连接用例：首批采用集合

|组|原生源码与准确测试名|原断言|修改点|
|---|---|---|---|
|F1 普通 RPC|[RocketClientChannelTest.cpp](../../thrift/lib/cpp2/transport/rocket/test/RocketClientChannelTest.cpp)：`SyncThread`、`SyncFiber`、`ThriftClientLifetime`|返回内容、同步/Fiber 调用、客户端寿命|改 `makeClient()`，服务端接入 URMA routing|
|F2 oneway/metadata|同文件：`SyncThreadOneWay`、`SyncFiberOneWay`、`SyncThriftFrameworkMetadataPropagated`|单向调用、元数据传递|oneway 再加服务端执行次数；仅“调用未抛异常”不能证明服务端已执行|
|F3 超时/大消息|同文件：`SyncThreadCheckTimeoutPropagated`、`LargeRequestResponse`|500 ms 超时传递、客户端超时、0 表示无限；1 MiB IOBuf 逐字节往返|保留原大小与异常断言；窗口不足应分段推进|
|F4 stream|[StreamingTest.cpp](../../thrift/lib/cpp2/transport/rocket/test/StreamingTest.cpp)：`ClientStreamBridge`、`SimpleStream`、`FutureSimpleStream`、`RequestsOrder`|元素顺序、数量、不同消费 API|改公共 TestSetup；RPC requestN 与传输信用分别验证|
|F5 超时/迟到/关闭|同文件：`ChunkTimeout`、`ServerCompletesFirstResponseAfterClientDisconnects`、`ServerCompletesFirstResponseAfterClientTimeout`、`CloseClientWithMultipleActiveStreams`|超时类型、多个流关闭、迟到首响应后无服务对象泄漏|两项迟到首响应测试还含局部 `makeChannel`，不能只改公共 fixture|
|F6 重复取消|同文件：`ClientStreamBridgeStress`|100 次取消、buffer size 1–10；再 100 次完整读取 20 元素，校验顺序/数量|保留循环，追加 SDK 资源快照；有限重复不等于长期稳定|
|F7 sink|[SinkServiceTest.cpp](../../thrift/lib/cpp2/async/tests/SinkServiceTest.cpp)：`SimpleSink`、`SinkChunkTimeout`、`SinkClientCancellation`、`SinkServerCancellation`、`ClientTimeoutNoLeak`|0–100 元素及最终响应、超时、双端取消、订阅释放|改 AsyncTestSetup；`DISABLED_SinkEarlyClose` 仍保持禁用，不计通过|
|F8 interaction|[InteractionServiceE2ETest.cpp](../../thrift/lib/cpp2/test/e2e/InteractionServiceE2ETest.cpp)：`BasicSync`、`SerialInteraction`、`StreamExtendsInteractionLifetime`、`TerminateStressPRC`|状态累加、串行执行、流持有会话；100 次创建/终止|参数化 E2E 客户端工厂与局部 AsyncSocket 创建；追加会话终止后传输资源观测|

F1–F3 是 request/response 接入的第一批。版本若声明 stream/sink 或 interaction 支持，对应 F4–F8 必须进入该版本验收。

### 3.3 不能直接替换的测试与构建修改量

|原生测试/设施|具体依赖|处理|
|---|---|---|
|Rocket `BatchedWriteFastFirstResponse*`、`FailLastRequestInBatch*`、`BatchedWriteRequestResponseWithFastClientTimeout`|[SlowWritingSocket](../../thrift/lib/cpp2/transport/rocket/test/util/TestUtil.h) 继承 AsyncSocket，控制部分字节写与完成|保留 TCP 原测试；新增传输无关的延迟/失败装饰器复用上层断言。URMA 未提交/接受范围未知另测|
|`StreamingTest.ConnectionEgressBufferBackpressure`|5 个 10 MiB chunk，依赖 AsyncSocket 缓冲触发 pause/resume|保留元素数断言；以 URMA 队列或远端信用不足触发背压，确认适配器通知上层|
|[Cpp2TimeoutTest.cpp](../../thrift/lib/cpp2/test/Cpp2TimeoutTest.cpp) 的 3 个 idle timeout 测试；[RequestChannelTest.cpp](../../thrift/lib/cpp2/test/RequestChannelTest.cpp)|前者用 HeaderClientChannel；后者明确 `WithoutRocketUpgrade`|保留 Header/TCP；Rocket URMA 单独复现 idle/working/after-working 状态|
|socket FD、socket option、SSL、半关闭|内核 socket/TLS 合同|保留 TCP/TLS；当前 URMA `shutdownWrite()` 转为 `closeGracefully()`，不能推断独立写半关闭|

|需要修改的文件/接口|修改单位|
|---|---|
|[ScopedServerInterfaceThread.h](../../thrift/lib/cpp2/util/ScopedServerInterfaceThread.h) / [实现](../../thrift/lib/cpp2/util/ScopedServerInterfaceThread.cpp)|1 组公共建链接口；当前参数为 `AsyncSocket::UniquePtr` 且内部 new AsyncSocket，增加通用 AsyncTransport 工厂并保留 TCP 入口|
|RocketClientChannelTest.cpp|1 个公共 `makeClient()`；SlowWritingSocket 子集单独处理|
|[Rocket TestUtil.h](../../thrift/lib/cpp2/transport/rocket/test/util/TestUtil.h) 及实现|1 组 server/client fixture：routing、建链、关闭；分离 `TAsyncSocketIntercepted&` 专用回调|
|StreamingTest.cpp|2 个局部 `makeChannel`；背压和事件线程迁移测试逐项检查|
|[async/tests/util/Util.h](../../thrift/lib/cpp2/async/tests/util/Util.h)|1 个 `AsyncTestSetup::connectToServer()`；当前模板最终仍装入 AsyncSocket 指针|
|interaction E2E fixture|声明此能力时增加该组客户端创建、服务端配置与局部建链替换；不强制把有状态会话放入无状态连接池|
|CMake/IDL|按上述协议、Rocket、Streaming、Sink 4 类注册实际目标与依赖；声明 interaction 时增加第 5 类。不能只打开测试开关就认为已可执行|

修改量按接口、文件和场景核对，不估算人周。[cpp2/test/CMakeLists.txt](../../thrift/lib/cpp2/test/CMakeLists.txt)目前只为该目录选定 `ProtocolBench`，不存在可直接运行的原生 Rocket/Streaming/Sink CMake 目标。

## 4. fbthrift 原生性能与稳定负载

|原生入口|负载模式/统计|采用方式|
|---|---|---|
|[ProtocolBench.cpp](../../thrift/lib/cpp2/test/ProtocolBench.cpp)|内存中的协议读/写/往返；无网络|编码成本参照；现有 CMake 在 `THRIFT_BENCHMARKS` 下注册 `ProtocolBench`|
|[ClientBench.cpp](../../thrift/lib/cpp2/test/ClientBench.cpp)|Sync/Future/SemiFuture/协程、oneway；计时主体用 DummyChannel 返回预制响应|客户端 API 微基准，不能称为网络 RPC 测量|
|[RpcBench.cpp](../../thrift/lib/cpp2/test/RpcBench.cpp)：`Rocket_tm_Rpc_Bench`、`Rocket_eb_Rpc_Bench`|同进程 client/server、1 个持久连接、同步串行；建链/预热在计时外；工作线程/IO 事件线程分别执行|改 fixture 后作局部成本对照；不覆盖双机、短连接、并发极限。Header 两项保持 TCP|
|[StreamBench.cpp](../../thrift/lib/cpp2/test/benchmarks/StreamBench.cpp)|完整消费一条流后发下一条；1/100/10000 元素；100 元素时单元素 64 B/1 KiB/64 KiB；另有工作量循环|首选 `Rocket_ServerStream_100_Bench` 和 payload 64 B/64 KiB 两项；`doNotOptimizeAway` 不是内容正确性断言|
|[conformance/stresstest](../../thrift/conformance/stresstest/example/ExampleScenarios.cpp)|`Ping`、`Echo256b`/`Echo64k` 及 `_eb`、`StorageRead_64k`/`StorageWrite_64k`、`SinkAndStream`；多线程、多连接、多逻辑客户端，闭环/开放负载|复用场景；[ClientFactory](../../thrift/conformance/stresstest/client/ClientFactory.cpp) 当前无 URMA 分支，需要 client 工厂与 server routing|

原生 stress 的负载定义来自 [ClientConfig](../../thrift/conformance/stresstest/client/ClientConfig.cpp) 与 [ClientRunner](../../thrift/conformance/stresstest/client/ClientRunner.cpp)：

```text
T = client_threads; K = connections_per_thread; L = clients_per_connection
连接数 = T × K
闭环：每个逻辑客户端 await 当前 workload 后才执行下一次；
      单 RPC workload 的并发上限约为 T × K × L。
开放负载：gen_load 使用 Poisson 到达，target_qps 控制生成率；
          workload 可包含多个 RPC，workload 数不能直接作为 RPC 数。
停止：runs_per_client 或 warmup_s + runtime_s；
      continuous 必须配置外部停止条件。
```

[统计实现](../../thrift/conformance/stresstest/common/StressTestStats.cpp)有成功/失败、QPS、P50/P99/P100、阶段性线程分配内存、条件性的 CPU cycle。没有自动覆盖注册容量、设备队列和完整双端时延分解。开放负载还需检查实际发出率、生成队列和过载时未完成请求上限。

**构建状态**：`RpcBench`、`ClientBench`、`StreamBench`、stress 均未注册到当前 CMake。stress 还引用 `common/services/cpp/security/SecureThriftUtil.h`、`common/network/NapiId.h` 等工程外依赖；不能只增加 target 就承诺可构建。首批双机对照继续使用已可构建的本工程 [TransportLab](../../thrift/benchmark/transport_lab/README.md)，再按需要移植原生 stream/stress。TransportLab 是新增工具，只有 6 个 unary 方法，没有 stream/sink/oneway 开关。

## 5. 原生 Redis 功能用例的具体选择

文件链接便于浏览；标题与断言以固定 8.10.2 对象为准，不用修改版 `tests/urma` 代替。

### 5.1 首批连接与协议

|组|原生文件与准确标题|现有断言|采用方式|
|---|---|---|---|
|R1 协议边界|[protocol.tcl](../../../redis/tests/unit/protocol.tcl)：`Handle an empty query`、`Wrong multibulk payload header`、`Out of range multibulk payload length`、`Protocol desync regression test #$c`|空输入、错误格式/长度、失步时的响应和关闭|复用；desync 直接创建 socket，必须迁移原始字节连接|
|R2 RESP3/流水线|同文件：`RESP3 attributes`、`raw protocol response - deferred`、`Regression for a crash with blocking ops and pipelining`|类型、延迟读取、混合命令正确|复用公共 Tcl channel；补任意分片，不假设一个 CQE 对应一个命令|
|R3 值与二进制|[type/string.tcl](../../../redis/tests/unit/type/string.tcl)：`SET and GET an item`、`SET and GET an empty item`、`Very big payload in GET/SET`、`Very big payload random access`、`DIGEST with binary data`|4,000,000 B 往返；随机 100 对象/1000 次读取；二进制|保留原大小和字节断言；4 MB 字节流跨多个注册窗口，不能按单个 TX 槽裁减|
|R4 正常关闭|[quit.tcl](../../../redis/tests/unit/quit.tcl)：全部 3 项，包括 `Pipelined commands after QUIT must not be executed`|先收到 OK、再 EOF；QUIT 后 SET 不执行；重连验证|优先采用，可检出库接受回复但应用关闭导致回复丢失|
|R5 连接恢复|[networking.tcl](../../../redis/tests/unit/networking.tcl)：`Multiple clients idle timeout test`、`Pending command pool expansion and shrinking`|10 客户端 idle 关闭后 PING 正常；阻塞＋16 条流水线触发命令池扩缩|复用；Redis 命令池不是 URMA 连接池|

### 5.2 状态、背压与内存

|组|原生文件与准确标题|现有断言与采用判断|
|---|---|---|
|R6 事务|[multi.tcl](../../../redis/tests/unit/multi.tcl)：`MULTI / EXEC basics`、`DISCARD`、`EXEC fail on WATCHed key modified (1 key of 1 watched)`、`If EXEC aborts, the client MULTI state is cleared`|结果、冲突、状态清除直接复用；连接失效后不得自动重放未知执行结果|
|R7 订阅/阻塞|[pubsub.tcl](../../../redis/tests/unit/pubsub.tcl)：`PUBLISH/SUBSCRIBE with two clients`、`Mix SUBSCRIBE and PSUBSCRIBE`；[list.tcl](../../../redis/tests/unit/type/list.tcl)：`BRPOPLPUSH timeout`、`Unblock fairness is kept while pipelining`|推送、订阅、超时、唤醒顺序；补无新通知时继续处理已有缓存|
|R8 认证|[auth.tcl](../../../redis/tests/unit/auth.tcl)：`Arbitrary command gives an error when AUTH is required`、`AUTH succeeds when binary password is correct`；[acl.tcl](../../../redis/tests/unit/acl.tcl)：`ACL LOAD only disconnects affected clients`|未认证拒绝、二进制凭证、权限变更关闭指定连接；不替代 URMA 对端认证/内存权限|
|R9 输出限制|[obuf-limits.tcl](../../../redis/tests/unit/obuf-limits.tcl)：`Client output buffer hard limit is enforced`、`No response for multi commands in pipeline if client output buffer limit is enforced`、`Execute transactions completely even if client output buffer limit is enforced`|慢消费者、规定关闭、事务执行语义；SDK 排队 TX 必须纳入应用预算|
|R10 共享回复寿命|同文件：`zero-copy referenced reply bytes are reflected in memory stats`、`shared reply bytes are tracked as unshared after the key is deleted`|100,000 B 值共享/独占计费、发送后 shared 归零、删键后回复引用；原生已具备，优先采用。另补 DMA 仍引用时不可释放/修改的断言|
|R11 缓冲复用|[querybuf.tcl](../../../redis/tests/unit/querybuf.tcl)：`query buffer resized correctly`、`Client executes small argv commands using reusable query buffer`；[replybufsize.tcl](../../../redis/tests/unit/replybufsize.tcl)：`verify reply buffer limits`|缓冲伸缩、复用、上限；零拷贝改变归属后补总计费观测，不能删除上限断言|

### 5.3 持久化、IO 线程和集群

|原生场景|准确入口/断言|采用条件与路径|
|---|---|---|
|RDB 后台保存|[rdb.tcl](../../../redis/tests/integration/rdb.tcl)：`Test FLUSHALL aborts bgsave`、`bgsave resets the change counter`、`Test child sending info`|保留 BGSAVE 的产品必须采用；同时运行 URMA IO，检查父进程服务、子进程快照和缓冲寿命|
|AOF 重写竞争|[aof-race.tcl](../../../redis/tests/integration/aof-race.tcl)：20 客户端、20,000 次 INCR，期间 BGREWRITEAOF；当前及重启后值均为 20,000|原负载显式使用 `redis-benchmark -s` Unix socket，须修改负载入口才覆盖 URMA；普通 AOF append 不能代替|
|IO 线程与复制|[replication-iothreads.tcl](../../../redis/tests/integration/replication-iothreads.tcl)：`Replication data integrity with IO threads`、`Replication reconnection cycles with IO threads`|客户端 URMA、复制 TCP 分别登记。复制线程迁移通过不能代替 URMA 普通客户端 owner 迁移测试|
|停载后的可写空转|同文件：`IO thread does not spin on EPOLLOUT after replica write load stops`|Linux `--accurate` 下已有 CPU 检查，依赖 TCP 复制和 SIGSTOP/SIGCONT。保留原测试；补 URMA 客户端“信用耗尽→恢复→停载”，不能把 EPOLLOUT 直接解释为 JFCE|
|模块事件/fork|[eventloop.tcl](../../../redis/tests/unit/moduleapi/eventloop.tcl)：`Module eventloop sendbytes`、`Module eventloop oneshot`；[fork.tcl](../../../redis/tests/unit/moduleapi/fork.tcl)：`Module fork`、`Module fork kill`|复用模块合同；句柄继承、注册页 COW、DMA 生命周期另测|
|复制/cluster/Sentinel/TLS|[replication-psync.tcl](../../../redis/tests/integration/replication-psync.tcl)、[cluster](../../../redis/tests/cluster/run.tcl)、[sentinel](../../../redis/tests/sentinel/run.tcl)、[tls.tcl](../../../redis/tests/unit/tls.tcl)|初期链路保持 TCP/TLS，验证 URMA 客户端共存；未转换链路不计 URMA 覆盖|

`networking.tcl` 的 port/bind/bind-source-addr、TLS cipher、内核 socket 专用断言继续保留原测试；不能逐项改名为 URMA 测试。

### 5.4 测试设施的修改点与修改量

|位置|现有依赖|修改单位|
|---|---|---|
|[support/redis.tcl](../../../redis/tests/support/redis.tcl)|首次连接/reconnect 调用 socket 或 tls::socket，读写依赖 binary channel|1 个连接工厂＋1 条重连路径；Tcl URMA channel 实现 read/write/flush/fileevent/EOF。不能直接 read JFCE 来解析 RESP|
|[support/server.tcl](../../../redis/tests/support/server.tcl)|启动探测、管理连接、服务参数|集中设置业务 transport；管理连接可以保留 TCP，但不能冒充业务覆盖|
|protocol 等 raw socket 分支|绕过公共客户端|逐处改为原始字节连接工厂，保留分片和畸形输入|
|[support/benchmark.tcl](../../../redis/tests/support/benchmark.tcl)、integration/redis-benchmark.tcl、aof-race.tcl|直接启动 benchmark，竞争测试使用 Unix socket|传递 transport 选择并验证实际路径；原生没有 URMA 参数，该接口需实现|
|后台负载 helpers/复制/集群|独立进程和客户端创建|从所选测试递归检查调用链；不转换的链路标为 TCP 共存|

C/C++ RESP harness 复用同样输入/断言也是可行方案，但未迁移的 Tcl 用例仍是 TCP 覆盖。TCP→URMA 代理验证组合路径，不能代替原生客户端适配。

## 6. Redis 原生 benchmark 的负载与计时口径

[redis-benchmark.c](../../../redis/src/redis-benchmark.c)现有能力：

|选项|实际含义|首批选择|
|---|---|---|
|`-c`、`--threads`|总连接数；线程分配这些连接，不是每线程各 c 条|单连接与固定总连接数的多线程对照|
|`-P`|每连接一批 P 请求，等待批次回复后继续，闭环流水线|P=1 与 P=16；总在途规模约 c×P|
|`-k 1` / `-k 0`|持久连接/每批完成后重连|短连接先 P=1、k=0；另测建链与首回复|
|`-d`、`-r`、`-t`|数据大小、键空间、命令；默认数据很小且同一键|SET/GET 的 64 B、64 KiB、合法大值；固定预填充、容量和后台任务|
|`-n`、`-l`|有限请求数/无限循环|验收使用有限 n 或明确外层截止，不直接使用无限循环|

原生 [integration/redis-benchmark.tcl](../../../redis/tests/integration/redis-benchmark.tcl)已有负载发生器回归：

|准确测试标题|原参数与断言|采用目的|
|---|---|---|
|`benchmark: set,get`|`-c 5 -n 10 -t set,get`；两种命令各 10 次|确认命令到达服务端|
|`benchmark: multi-thread set,get`|`--threads 10 -c 5 -n 10 -t set,get`；命令次数和键数|确认多线程发送，不作为充分性能样本|
|`benchmark: pipelined full set,get`|`-P 5 -c 10 -n 10010 -t set,get`；各 10010 次|确认流水线计数|
|`benchmark: clients idle mode should return error when reached maxclients limit`|10 连接、maxclients=5，要求错误|容量失败回归|
|`benchmark: no NaN or Inf in latency report with fast requests`|1 连接、1 SET，统计无 NaN/Inf|统计健壮性|

**计时实现**：`writeHandler()` 开始发送一批命令时设置 `c->start`；`readHandler()` 首次处理可读时设置 `c->latency`，随后将该值记入此批回复的直方图。P>1 时不是每条命令分别完成的 RTT，剩余读取和解析时间也不能由此恢复。

```text
P=1：可用于原生低并发时延比较，注明读事件计时边界。
P>1：主要比较吞吐、CPU/命令与资源；不当作逐命令完整响应时间。
短连接：另测 connect_begin → connected → first_command_complete；
        -k 0 的默认直方图不能独立拆出建链成本。
```

benchmark 解析回复和检查错误，不等于 GET 字节正确性检查；用 R3 做功能验证。逐字节校验与 profiler 分离出无采样性能运行。原生工具不提供 CQ、注册内存或调用链，结合[第 65 章](65-developer-performance-manual.md)采集。

## 7. 稳定性：复用现有场景，补 URMA 特有断言

|风险|原生优先集合|现有覆盖上限|额外状态/观测|
|---|---|---|---|
|取消/迟到/关闭|F5–F7、R4/R5|有限重复、应用对象泄漏|写回调恰好一次；迟到 CQE 不访问已销毁对象；正常关闭发送排空|
|慢读/恢复|F4 背压变体、R7/R9/R10|上层信用、输出限制、共享引用|持有 RX lease→信用耗尽→释放→恢复；无新通知也能处理已排队工作|
|对象覆盖/持久化|R3/R10、AOF race、RDB/fork|值和持久化结果|DMA 源仍有效、父/子进程与注册页寿命|
|连接 churn|R5、复制重连原场景|原生不知道 jetty/segment/prepared pool|冷建链、预备命中、已连接会话命中分别测；旧 epoch、FD 复用、导入和退役|
|停止负载后空转|Redis 原生复制 EPOLLOUT 回归|只约束 TCP 复制|URMA 信用恢复后停载，通知/轮询/CPU 回到声明的空闲策略|
|设备/部分提交|无原生等价用例|应用异常不能证明 DMA 已停|确定未提交、接受范围未知、错误 CQE、设备/权限故障；未知结果不重放|
|多进程规模|原生多 client/cluster 组织方式|K 条连接不等于 N 个 peer 成网|先 3–4 进程互连，核对导入、窗口、队列预算后扩展|

当前已有 SDK 软件用例无需重复发明：

|文件|现有函数|
|---|---|
|[CoreTest.cpp](../../thrift/transport/urmalab/tests/CoreTest.cpp)|`batchSelectiveCompletionAndTail`、`callbackBatchUnpostedRetriesAndUncertainDoesNotReplay`、`gatheredSendUsesReadyPartsWithoutWaitingOrCopy`、`receiveReleaseRacingFinalArmIsNeverLost`、`staleSendCompletionCannotCompleteReusedFlight`、`nestedProgressPreservesOuterCompletions`|
|[ProcessPoolTest.cpp](../../thrift/transport/urmalab/tests/ProcessPoolTest.cpp)|`boundedWindowsAndBudget`、`heldReceiveSurvivesConnection`、`uncertainDmaCannotRecycle`|
|[NativeLoadTest.cpp](../../thrift/transport/urmalab/tests/NativeLoadTest.cpp)|`checkNativeAbi`、`checkProcessPoolAbi`、`checkRegistrationDiagnostics`、`checkGatherSgeContract`|
|[RocketShutdownTest.cpp](../../thrift/transport/urma_rpc/RocketShutdownTest.cpp)|`registeredPeerEof`、`registeredPoolExhaustion`、`registeredDebugPayloadRetention`；`tcpPeerHalfClose` 是 TCP 专项|

这些 SDK 测试由 `main()` 顺序调用，不支持通用 `--gtest_filter`。native API 测试加载测试 shim，不是实际打开设备。Folly adapter 测试不包含在独立 SDK 包内。

建议先有限功能循环，再对代表场景进行 30 分钟与 24 小时运行；属于后续试验设计，未执行，也不是 AA 新增前置。正常、故障和恢复阶段分开计数。

```cpp
// 验收伪代码，不是现有 SDK API。
for (const auto& phase : bounded_schedule) {
  run_selected_native_assertions(phase);
  sample(app_errors, callback_count, active_connections,
         tx_rx_leases, imported_refs, retiring, quarantined,
         registered_bytes, reserved_bytes, fds, threads, rss);
}
stop_new_requests();
drain_until_deadline();
assert(no_unexpected_loss_or_reorder_or_replay);
assert(callbacks_complete_exactly_once);
assert(resources_return_to_declared_idle_pool_baseline);
assert(quarantine_is_explained_and_bounded);
```

正常阶段要求无非预期错误；注入故障时要求规定错误、一次完成与安全隔离。不能为“归零”提前释放可能被 DMA 引用的内存；空闲池保留容量符合合同，持续增长或超限不符合合同。ASAN/UBSAN/TSAN 不证明驱动、设备和 fork 的 DMA 安全。

## 8. 可复核入口与执行范围

以下只读命令不启动负载、不切换工作树：

```bash
THRIFT_SRC=/root/redis_dev/fbthrift
THRIFT_NATIVE=ed498f3ec3500706322fe761a69513d72a8e9a70
REDIS_SRC=/root/redis_dev/redis
REDIS_NATIVE=498ecd0d6d007db11ddb3aea9428552598a78622
git -C "$THRIFT_SRC" show "$THRIFT_NATIVE:thrift/lib/cpp2/transport/rocket/test/StreamingTest.cpp"
git -C "$REDIS_SRC" show "$REDIS_NATIVE:tests/unit/obuf-limits.tcl"
git -C "$REDIS_SRC" show "$REDIS_NATIVE:tests/integration/redis-benchmark.tcl"
```

以下是后续在独立 Redis checkout 执行的 **原生 TCP 参照**。原生没有 `runtest --urma`，`--host/--port` 也不是 transport 选择器。`--clients` 是测试调度 worker 数，不是 benchmark 连接数。

```bash
cd "$REDIS_TEST_SRC"
./runtest --help
./runtest --list-tests
./runtest --single unit/protocol --single unit/type/string --single unit/quit \
  --clients 1 --loops 1 --dont-clean
```

`--single` 选整个单元；`--only` 可按标题过滤，但应检查前置测试和状态依赖，不能只运行末端断言。`--accurate`、`--large-memory`、`external:skip` 等改变覆盖范围，保留被选/跳过清单；见 [tests/README.md](../../../redis/tests/README.md)。

独立 SDK 的已有软件入口如下；`--build` 会实际编译和运行测试，本轮未执行。使用新目录避免覆盖旧产物。

```bash
cd "$THRIFT_TEST_SRC"
python3 -B tools/urma-package/package.py --output "$SDK_NEW_TEST_DIR" --build --jobs 2
ctest --test-dir "$SDK_NEW_TEST_DIR/build" -N
ctest --test-dir "$SDK_NEW_TEST_DIR/build" --no-tests=error --output-on-failure
```

core 包有 5 项 CTest，增加匹配运行环境的 URMA 头目录后 native 包有 7 项。完整工程已有 `urmalab_transport_test`、`fbthrift_urma_prepared_pool_test`、`fbthrift_urma_rocket_shutdown_test`；构建见第 65 章。未注册的原生测试必须先接入构建，不提供不存在的执行命令。

本页核验了固定源码、测试名/标题、断言、连接设施、负载生成与 CMake 注册。未执行新的应用用例、软件测试、双机负载或设备故障注入；采用集合不能记作已通过集合。
