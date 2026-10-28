# 拆库后的功能、稳定性与应用回归测试计划

核对日期：2026-10-28。本页是后续SDK与应用接入的开发交接方案，**不是首版AA新增验收项，也不要求现在启动测试**。首版带已知缺陷的交付保持完成，原严格性能目标保持未通过；见[最终交付62](62-20261027-ab-final-baseline.md)。构建、双机运行、采集寿命和打印方法见[65](65-developer-performance-manual.md)。

这里区分三个对象：

|对象|已知事实|不能据此推断|
|---|---|---|
|独立`UrmaLab::core/native` 0.3.0、ABI3|有源码包、安装/迁移后的consumer、fake/shim软件测试；[Y验证记录](validation/20261027-y-integration.json)保存native共享库7项CTest及consumer检查|Redis已接入、任意应用兼容、真设备长稳或产品安全完成|
|fbthrift当前适配|`UrmaAsyncTransport`和Rocket factory仍在fbthrift工程；已有指定双机功能与AA/AB测量|所有原生Thrift测试已通过URMA、stream/sink等全部北向能力已验收|
|原生Redis 8.10.2|本地tag固定为`498ecd0d6d007db11ddb3aea9428552598a78622`；该提交没有URMA adapter|当前已改Redis的测试能力属于原生版本，或能直接链接C++ SDK|

同级Redis当前`d06076e7ac125b41bf938220af15cf0238be37af`是另一套C stream/provider的URMA适配经验。下文原生场景按8.10.2固定提交读取，现有URMA专项按该修改版读取，二者不合并。C ABI、通用事件驱动层和新Redis桥尚未交付；接口边界见[64](64-urma-sdk-application-integration.md)、[32](32-independent-urma-sdk.md)。

## 1. 先标明测试经过了什么路径

每项结果都应留下这样的记录；这是后续测试记录结构建议，不是现有工具的新CLI：

```json
{
  "suite": "existing_case_name",
  "application_revision": "exact_commit_and_dirty_manifest",
  "sdk_version": "0.3.0",
  "binary_sha256": {"server": "actual_sha", "client": "actual_sha"},
  "requested_transport": "urma",
  "observed_transport": "urma",
  "provider": "fake_or_shim_or_native",
  "path": ["client_adapter", "Core", "native_provider", "server_adapter", "parser"],
  "expected_fault": null,
  "assertions": {"payload": "passed", "completion_once": "passed", "close": "passed"},
  "resource_before_after": "artifact_reference",
  "excluded_cases": [],
  "status": "passed"
}
```

`requested_transport`、非零数据面计数、两端实际provider和结果正确性应同时成立。TCP用于URMA hello控制交换是预期行为；仅看TCP端口建立成功，不能证明RPC/RESP正文走URMA。fake、SDK ABI shim和native设备结果分别登记。协议单元测试、MockRequestChannel或内存中调用没有经过adapter，也单独登记。

应用相同用例应保留原业务断言，只参数化传输创建、资源配置和必要的事件推进。测试不能在URMA失败时改走TCP；不确定提交不得自动重放非幂等业务。只有预先声明的条件可跳过，并打印具体原因；未接入与失败都不能算通过。

## 2. 分层及最小回归集合

|层|推荐触发时机|最小内容|判读范围|
|---|---|---|---|
|安装与ABI|每次SDK接口/打包变化|静态/共享、原安装与迁移目录consumer、旧版本EXACT拒绝、无Folly/Thrift依赖|证明包可消费，不证明网络|
|Core/native软件|每次传输修改|确定性fake状态机、NativeShim SDK参数/错误、池和退役|证明实现合同及错误分支；不证明DMA/设备顺序|
|应用adapter软件|每次桥接修改|缓冲区寿命、短读/短写、回调重入、读暂停/恢复、事件迁移、关闭|Folly/Redis各测自己的适配层|
|真设备功能|新SDK/provider/驱动或数据面变化|同一字节断言覆盖SEND/WRITE_IMM/READ、三种poll策略、有限多连接|记录实际能力/页型/路径，不全排列所有参数|
|应用语义回归|新应用接入及协议变化|下面选出的RPC/RESP场景，TCP和URMA共用业务断言|只接受实际经过目标adapter的用例|
|稳定性与故障|候选发布前的新任务|有限soak、churn、慢消费者、被动断开、资源预算、故障注入|检查长期资源及正确失败，不用QPS替代|
|安全/部署合同|产品接入前|peer认证授权、畸形控制面、边界检查、权限域、密钥及日志|未完成须保持限制，不由性能基线豁免|

每次改动先跑与改动相关的软件层；完整真设备矩阵留给约定发布节点。一个代表负载覆盖正常路径后，用少量正交场景覆盖不同状态转换，不做“尺寸×并发×连接×模式×所有故障”的全排列。

## 3. SDK现有用例与拆库后必须保留的断言

入口为[SDK CMake](../../thrift/transport/urmalab/CMakeLists.txt)，现有测试多为单个`main()`顺序执行的确定性场景，**不是GoogleTest，不支持通用`--gtest_filter`**。

|合同|现有定位|拆库后重点|
|---|---|---|
|批量、选择性CQE、批尾完成|[CoreTest](../../thrift/transport/urmalab/tests/CoreTest.cpp)：`batchSelectiveCompletionAndTail`、`unsignaledErrorDoesNotReleasePrefix`|未完成前缀不早释放；尾批不因未满而永不完成|
|确定未提交/不确定已接受|同文件`callbackBatchUnpostedRetriesAndUncertainDoesNotReplay`、`gatheredSendRollsBackUnpostedAndRetainsUncertainSources`、`gatheredSendAcceptedPrefixSurvivesLaterUnpostedBatch`|区分整个batch未提交、早先已接受前缀、无法证明接受范围；Uncertain不重放并保留DMA资源|
|SG与描述符池|同文件`gatheredSendUsesReadyPartsWithoutWaitingOrCopy`、`fixedPartRingWrapsMixedWritesWithoutMovingFlightSources`|字节顺序、trim、跨Part/帧、环回绕、固定地址和源寿命；不能只断言QPS|
|RX信用与跨线程释放|同文件`bulkCreditWaitsForApplicationLease`、`receiveReleaseRacingFinalArmIsNeverLost`、`concurrentReceiveReleaseRecyclesOnce`|最后引用才回credit；sleep前重查；重复/迟到释放不重复回收|
|乱序、代次、恶意范围|同文件`duplicateReceiveGenerationRejected`、`staleSendCompletionCannotCompleteReusedFlight`、`bulkOverlappingOffsetsAreProtocolErrors`|错误准确归属连接；旧CQE不得完成新操作；范围/溢出/相邻区间分别判断|
|重入、取消、停止|同文件`nestedProgressPreservesOuterCompletions`、`callbackBatchCloseCancelsExactlyOnceBeforePosting`、`bulkClosingControlsMayBeObservedInReverseOrder`|回调恰好一次；内层progress不能覆盖外层CQE；FIN/STOP/QUIESCED顺序变化仍不早退役|
|池共享、资源上限|[ProcessPoolTest](../../thrift/transport/urmalab/tests/ProcessPoolTest.cpp)：`boundedWindowsAndBudget`、`heldReceiveSurvivesConnection`、`uncertainDmaCannotRecycle`|连接配额、全局池、最后lease、隔离预算分别正确；耗尽有界失败|
|系统内存路径|[ArenaMemoryTest](../../thrift/transport/urmalab/tests/ArenaMemoryTest.cpp)、[FreeSlotBitmapTest](../../thrift/transport/urmalab/tests/FreeSlotBitmapTest.cpp)|页型失败/回退、对齐、算术边界、位图跨word；软件mmap wrapper不能证明大页实机可用|
|SDK ABI、异步错误、导入缓存|[NativeLoadTest](../../thrift/transport/urmalab/tests/NativeLoadTest.cpp)：`checkNativeAbi`、`checkProcessPoolAbi`、`checkRegistrationDiagnostics`、`checkGatherSgeContract`|部分失败、errno缺失、实际SGE上限、epoch/cache、队列错误隔离、context错误广播及async consumer死亡隔离|
|事件策略|[PollingPolicyTest](../../thrift/transport/urmalab/tests/PollingPolicyTest.cpp)，adapter的`pollingModesYieldAndDoNotArmWhenPolling`|busy/adaptive/event的订阅、arm后重查、timer/yield预算及无工作时不丢唤醒|

fake应能控制“完成到达顺序、未提交、接受范围未知、延迟回调、重复代次、无后续事件”。native shim应核验真实SDK结构和调用顺序，不能仅返回成功。故障注入用例的合格条件是**预期错误被准确报告、业务完成一次且资源不早释放**；不能要求所有错误计数为0，也不能把注入错误当成功RPC。

当前SDK未建立fork/PID/`MADV_DONTFORK`合同，Core/native没有可据此宣称安全的fork用例。新增Redis桥前，必须决定子进程是否允许触碰继承的句柄/注册页、父进程如何保持DMA及快照寿命，再实现测试；不能照搬修改版Redis的epoch保护便称SDK已支持fork。

### 可执行的软件入口

以下是后续开发时运行的命令，本轮仅核对入口；输出均用新路径。`package.py --build`会实际编译和执行软件测试，但不会连接UB设备。版本/头库/编译器合同见[SDK](../../thrift/transport/urmalab/SDK.md)。

```bash
set -euo pipefail
cd /home/bty/fbthrift_experiments/dev-src
LAB_SDK_TEST=/home/bty/fbthrift_experiments/sdk-tests-001
test ! -e "$LAB_SDK_TEST"
python3 -B tools/urma-package/package.py --output "$LAB_SDK_TEST" --build --jobs 2
```

上面core构建有5个CTest。native以新输出目录增加`--urma-include /与运行环境匹配的SDK头目录`，需要共享库时增加`--shared`；native测试共7项，其中`urmalab_native_api_test`加载test shim，**不是打开真实设备**。包脚本还执行迁移安装位置后的consumer、stream consumer、build-tree consumer及旧ABI版本拒绝检查。

若已配置SDK构建目录，可先列举再运行，不能将“0 tests”当通过：

```bash
ctest --test-dir "$LAB_SDK_TEST/build" -N
ctest --test-dir "$LAB_SDK_TEST/build" --no-tests=error --output-on-failure
```

Folly适配器不在独立包中。按65配置新的完整fbthrift Native构建后，额外构建/运行已有目标：

```bash
cmake --build "$LAB_WORK/build" --parallel 2 --target \
  urmalab_transport_test fbthrift_urma_prepared_pool_test fbthrift_urma_rocket_shutdown_test
"$LAB_WORK/build/bin/urmalab_transport_test"
"$LAB_WORK/build/bin/fbthrift_urma_prepared_pool_test"
"$LAB_WORK/build/bin/fbthrift_urma_rocket_shutdown_test"
python3 -B thrift/transport/urma_rpc/handshake_smoke.py \
  --bin-dir "$LAB_WORK/build/bin" --artifacts "$LAB_RUN/handshake-software-001"
```

`handshake_smoke.py`故意使用缺失native库/设备，覆盖不回退TCP、错误magic、半条hello超时、重复准备失败、握手中关闭；它启动本机短时进程，不做成功的URMA数据传输。保留退出码和artifact目录。完整构建常关闭`BUILD_TESTING`，所以这里按已定义目标直接执行，不假定顶层CTest已注册它们。

## 4. fbthrift：复用原生断言，替换传输夹具

### 现有覆盖及误判来源

|场景|可复用源码/断言|当前传输覆盖和工作|
|---|---|---|
|unary CPU/EVB、普通binary与IOBuf|[TransportLab IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、[smoke](../../thrift/benchmark/transport_lab/smoke_test.py)、[v2计划](../../tools/fbthrift-lab/v2_plans.py)|已有真实TCP/URMA入口；两端开启字节校验，另测空/边界/大包及pool miss。CPU/EVB均为异步client调用|
|oneway、同步调用封装、metadata、超时传播|[RocketClientChannelTest](../../thrift/lib/cpp2/transport/rocket/test/RocketClientChannelTest.cpp)：`SyncThreadOneWay`、`SyncThreadCheckTimeoutPropagated`、`LargeRequestResponse`|`makeClient()`当前直接创建AsyncSocket；需要新增URMA fixture，不能用原结果补URMA覆盖|
|超时、请求取消、销毁和晚到回复|[Cpp2TimeoutTest](../../thrift/lib/cpp2/test/Cpp2TimeoutTest.cpp)、Rocket测试、[StreamingTest](../../thrift/lib/cpp2/transport/rocket/test/StreamingTest.cpp)|保留超时/无泄漏/完成次数断言；区分队列超时、执行超时、连接错误和取消。晚CQE不得访问已销毁callback|
|stream、requestN/backpressure、取消|同`StreamingTest`：`ClientStreamBridge`、`ChunkTimeout`、`CloseClientWithMultipleActiveStreams`|夹具依赖`TAsyncSocketIntercepted`，当前TransportLab无stream IDL；属于待移植回归，不能声称不支持或已支持全部语义|
|sink、双向取消及最终响应|[SinkServiceTest](../../thrift/lib/cpp2/async/tests/SinkServiceTest.cpp)：`SimpleSink`、`SinkChunkTimeout`、`SinkClientCancellation`|`AsyncTestSetup`也须检查/替换连接创建；保留原禁用用例状态，不静默启用或算通过|
|RequestChannel错误回调|[RequestChannelTest](../../thrift/lib/cpp2/test/RequestChannelTest.cpp)|明确使用`HeaderClientChannel::WithoutRocketUpgrade`＋AsyncSocket；URMA factory只路由Rocket，不是Header传输替换件|
|EOF、关闭及注册回复寿命|[RocketShutdownTest](../../thrift/transport/urma_rpc/RocketShutdownTest.cpp)：`registeredPeerEof`、`registeredPoolExhaustion`、`registeredDebugPayloadRetention`|fake URMA＋Rocket已有软件路径；`tcpPeerHalfClose`单独走TCP，不是URMA半关闭证明|

`ScopedServerInterfaceThread::MakeChannelFunc`当前参数是`AsyncSocket::UniquePtr`，实现内部也`new AsyncSocket`，只替换Rocket channel名字仍走TCP。定位：[头文件](../../thrift/lib/cpp2/util/ScopedServerInterfaceThread.h)约45行、[实现](../../thrift/lib/cpp2/util/ScopedServerInterfaceThread.cpp)的`newChannel()`。
此外[cpp2/test CMake](../../thrift/lib/cpp2/test/CMakeLists.txt)当前只构建选定`ProtocolBench`；不能编造`cmake --build --target RocketClientChannelTest`等未注册目标。移植测试须显式补测试target、IDL生成、GTest和依赖，不靠打开`THRIFT_TESTS`假定上游所有测试可执行。

### 后续夹具设计

```cpp
// 设计接口，尚未新增到库；业务断言保持原样。
enum class TestTransport { TcpRocket, UrmaFake, UrmaNative };
Future<folly::AsyncTransport::UniquePtr> open_transport(
    TestTransport, EventBase&, EndpointConfig);

// server: serve()之前按模式注册URMA routing handler与资源owner。
// client: 当前EventBase接收open完成，再构造RocketClientChannel。
// teardown: drain请求 -> close协议 -> retirement -> 最后lease -> owner销毁。
run_existing_assertions(client, same_payload_seed, same_expected_response);
assert_actual_transport_and_provider();
```

需要改的是fixture建链和释放、测试server的routing、延迟/故障注入以及观察器；不修改业务期待值来迁就传输。依赖AsyncSocket专有FD、SSL、socket option、内核send-buffer的用例应保留TCP专测，并用URMA信用/未完成WR/读暂停来建立等价状态测试，不能强制类型转换。

`UrmaAsyncTransport::shutdownWrite()`当前调用`closeGracefully()`，不能据API同名推断具有TCP独立半关闭语义；见[适配器头](../../thrift/transport/urmalab/UrmaAsyncTransport.h)。TLS、Header channel、QUIC、流/取消/交互等需要逐项宣告支持范围。TransportLab只有6个unary方法，没有`--method=oneway/stream/sink`开关。

## 5. 原生Redis：先修测试连接，再复用语义断言

固定8.10.2原生源码可只读核对：

```bash
REDIS_REPO=/root/redis_dev/redis
REDIS_BASE=498ecd0d6d007db11ddb3aea9428552598a78622
git -C "$REDIS_REPO" show "$REDIS_BASE:tests/support/redis.tcl"
git -C "$REDIS_REPO" show "$REDIS_BASE:tests/test_helper.tcl"
```

[redis.tcl](../../../redis/tests/support/redis.tcl)的`redis()`和重连路径直接调用`socket`或`tls::socket`；[server.tcl](../../../redis/tests/support/server.tcl)还有启动探测、管理连接；[protocol.tcl](../../../redis/tests/unit/protocol.tcl)的desync用例甚至绕过公共客户端直接创建socket。以上链接便于浏览，原生版本以`git show`固定提交为准。

因此不能只替换`r`的一条连接路径。选择两种后续实现之一，并在测试清单标记实际覆盖：

1. 为Tcl提供符合binary channel、非阻塞read/write、flush、fileevent、EOF和reconnect合同的原生URMA扩展，再替换公共client与散落的raw socket fixture。CQ通知fd不是可直接读RESP的socket，不能把它塞给Tcl原始`read`。
2. 在C/C++桥测试harness复用相同请求生成、payload和响应断言，直接进入SDK及Redis ConnectionType；将未迁移的Tcl用例继续标为TCP。TCP代理转URMA只能测代理组合，不能证明原生测试客户端接入。

原生server的`ConnectionType`与hiredis错误合同不同：server `connRead/connWrite`通过返回−1且连接仍CONNECTED表达可重试；hiredis `redisContextFuncs`的recoverable返回0。桥接测试应分别覆盖，不能共用一层未经转换的errno约定。原生benchmark在EAGAIN分支存在立即重试；若URMA只能靠同owner推进，重试循环可能阻止进展，需测未来事件恢复，不能只跑一次GET/SET证明非阻塞正确。

copy接口报告“已接收N字节”后，正文可能仍在transport队列中。正常Redis关闭不能直接映射为立即失败的`Core::close()`：需按协议实现有界drain、脱离应用对象后保活传输资源，再做退役；异常中止另走错误路径。测试`QUIT`/错误回复后关闭、慢接收端、队列满、应用client先释放，确认已接受回复不静默丢失。adapter中积压的TX内存也应进入Redis输出缓冲限制及客户端内存计费，不能移到库中便逃过上限。

### 场景选择

|组|原生可定位入口|新URMA桥需要的最小断言/限制|
|---|---|---|
|RESP2/3 parser与pipeline|[protocol](../../../redis/tests/unit/protocol.tcl)、[networking](../../../redis/tests/unit/networking.tcl)|任意分片、多个命令合一输入、binary NUL、错误长度、溢出/不完整帧、错误后关闭；每条回复顺序和数量正确。raw socket分支单独改fixture|
|GET/SET与长度|[type/string](../../../redis/tests/unit/type/string.tcl)|空值、短值、跨slot/帧、64KiB和合法大值；SET后GET逐字节比较，覆盖overwrite/delete时源仍在途、借用源不可提前修改|
|事务|[multi](../../../redis/tests/unit/multi.tcl)|MULTI/EXEC、DISCARD、WATCH冲突；断开或Uncertain不重放事务，不能把部分执行宣称原子失败|
|pubsub与阻塞|[pubsub](../../../redis/tests/unit/pubsub.tcl)、[list测试](../../../redis/tests/unit/type/list.tcl)、module blockedclient|长寿命接收、RESP3 push、取消订阅、BLPOP超时/唤醒、慢消费者；验证无新CQ中断时仍推进已缓存数据|
|ACL与认证|[auth](../../../redis/tests/unit/auth.tcl)、[acl](../../../redis/tests/unit/acl.tcl)、[acl-v2](../../../redis/tests/unit/acl-v2.tcl)|未认证拒绝、认证后权限、撤销、错误日志不泄密。应用AUTH不等于URMA peer/segment授权，不提供链路加密|
|重连和连接迁移|`tests/support/redis.tcl`、[networking](../../../redis/tests/unit/networking.tcl)|关闭后重连、旧epoch、owner移交/解绑与可读可写恢复；SELECT/订阅/事务状态不得被静默假定恢复|
|RDB/AOF及fork|[rdb](../../../redis/tests/integration/rdb.tcl)、[aof](../../../redis/tests/integration/aof.tcl)、[aof-race](../../../redis/tests/integration/aof-race.tcl)|先实现并验收fork合同。测试parent继续IO、child快照字节、继承锁/后台线程、老epoch在途DMA及pin释放；无合同前保持未支持/未验收|
|replication与cluster|[replication](../../../redis/tests/integration/replication.tcl)、[replication-psync](../../../redis/tests/integration/replication-psync.tcl)、[cluster harness](../../../redis/tests/cluster/run.tcl)|普通客户端走URMA不代表复制连接或cluster bus走URMA。分别选择支持的链路，保留其余TCP对照；full sync/RDB、PSYNC、failover不可默认计入覆盖|
|module与TLS|[moduleapi](../../../redis/tests/unit/moduleapi)、[tls](../../../redis/tests/unit/tls.tcl)|模块回调、blocked client、后台线程/可写对象指针逐项测；原生TLS套件仍是TLS socket。当前fbthrift hello不支持加密路由，SDK也未提供通用TLS替换|

下面是**原生TCP语义参照**的真实入口。`REDIS_TEST_SRC`必须是专用测试checkout，测试会启动临时server并写测试目录；不要指向现网服务。当前没有原生`runtest --urma`开关：

```bash
cd "$REDIS_TEST_SRC"
./runtest --help
./runtest --list-tests
# 后续实际运行；默认客户端仍是TCP。
./runtest --single unit/protocol --single unit/type/string --single unit/multi \
  --clients 1 --dont-clean
```

其他组按`--single`逐个选择；`--host/--port`只是外部TCP服务地址，不是URMA selector。原生测试过滤标签会改变总体，须输出被选/被跳过清单。不要用`--loop`无限执行代替有结束条件的稳定性计划。

修改版Redis已有[tests/urma/integration.py](../../../redis/tests/urma/integration.py)与[hardware_smoke.py](../../../redis/tests/urma/hardware_smoke.py)，可借鉴RESP、pipeline、事务、实际provider检查和有界清理。前者明确要求`BUILD_URMA=mock`，后者调用实际C CLI并默认要求native；它们**不是原生Redis8.10.2现成SDK测试，也没有链接UrmaLab**。只读了解入口：

```bash
python3 -B /root/redis_dev/redis/tests/urma/integration.py --help
python3 -B /root/redis_dev/redis/tests/urma/hardware_smoke.py --help
```

## 6. 真设备功能、长稳与故障的有限矩阵

以下时长和次数是**后续提案，未在本轮执行，也不是历史实测结论**。每个新接入应用先选固定业务/字节种子，保存失败输入；故障注入只能在专用设备/测试进程进行，不提供会影响其他任务的设备reset命令。

|组|最小选型|必须观察|
|---|---|---|
|数据与边界|SEND/WRITE_IMM/READ各做单连接与有限多连接；0/1/64字节、帧边界前后、64KiB和允许的2MiB；按容量过滤不适用组合|字节、顺序、尾批、分片、源pin、严格路径copy计数；超限明确拒绝|
|事件与背压|每模式选event和adaptive/timer；另选SEND busy。暂停读取/持有RX lease→信用满→释放→恢复|无漏唤醒/无死锁、未满批能完成、Unposted未来可重试；busy有界让出|
|容量/预备池|进程池开/关；prepared命中与故意耗尽；固定最大active/retiring/quarantine|预注册不热扩容，空prepared明确失败，补充线程不会无界追赶；预备Core一次take，不是peer rebind|
|churn/被动关闭|每种传输至少一组connect→短负载→drain→close；再做peer正常退出、半条hello断开、业务中退出|回调恰好一次、异常关闭不标成功、旧CQE/epoch不串连接、FD/窗口/导入引用收敛|
|短soak|建议30分钟固定负载＋每5分钟空闲/恢复，业务校验开启|资源趋势和周期末快照；空闲后可恢复，后台退役未积压|
|发布长稳|建议24小时，稳定小包/混合尺寸/慢消费者按阶段切换，不每个组合各跑24小时|0非预期业务错误、无丢失/乱序/重放、无持续增长；故障阶段与正常阶段分开计数|
|mesh/故障|先少量3–4进程成网，再按预先内存/连接/导入上限扩展；队列/context错误、peer重启、SDK失败按可控注入|不能以双机K条连接替代N×N；隔离和准入有效，耗尽有界，权限域不串用|

帧边界不能只按“4072字节应用payload”推导：RPC/RESP编码头、wire头、slot和控制区都有容量影响，应使用计划/SDK实际限制并记录编码后字节。SEND gather只接受同一write中已就绪的注册Part，WRITE/READ要求gather=1；不把非法组合记成设备故障。

现有短连接计划可仅生成、不运行。先按65得到新的完整`manual-base.json`，再执行：

```bash
python3 -B tools/fbthrift-lab/connection_pool_lab.py prepare \
  --base "$LAB_RUN/manual-base.json" --output "$LAB_RUN/connection-plans-001" \
  --connections 1,4 --rounds 20 --repeats 1 --modes send,write_imm,read
python3 -B tools/fbthrift-lab/run.py "$LAB_RUN/connection-plans-001/churn.json" \
  --output "$LAB_RUN/churn-001" --validate-only
```

生成器还产生functional/active/churn-pause/prepared计划；先读index的实际运行数和容量，不默认执行`RUN-CONNECTIONS.sh`。这些是同进程rounds，不是多个独立peer的mesh。现有client的`urma_retirement_wait_ms`还要求URMA进程池且prepared=0，不能与prepared对照随意拼接。

## 7. 合格、排除与资源收敛

正常功能/稳定阶段要求：预期请求数、成功数、响应数/顺序及字节一致；0非预期error/timeout/cancel、0重复完成、0协议校验错误；停止后无仍被执行的用户回调。oneway不能以“没有响应”判丢失，应由server执行次数/业务结果核对。

故障阶段要求：每个预期故障产生定义好的错误，未提交与不确定接受分别处理，未发生静默重放；无法证明DMA停止的资源进入有界quarantine。**允许正确隔离不等于允许无界泄漏**：正常关闭后资源回到声明的池基线，故障后隔离量可解释且达到上限时拒绝新工作，不早释放来满足“归零”。

至少保存active连接、预备ready、TX/RX lease、retiring、quarantine、segment import active refs/cache容量、FD、线程、RSS/PSS/HugeTLB和registered/reserved字节。进程池空闲缓存可以保留，不能要求所有注册字节为0；RSS也不等于注册容量。比较同一阶段/生命周期端点，不能把不同峰值直接相加。

稳定性合格和性能合格分别判定。ASAN减速、逐字节校验、故障注入和profiler扰动不进入无采样性能表。每份结果必须附`known_exclusions`：未接入suite、TCP专属语义、缺设备能力、未支持TLS/fork/replication等，避免用“全套通过”覆盖这些空白。

## 8. Sanitizer与安全边界

ASAN/UBSAN适合fake/shim及adapter软件：回调销毁、Part/Lease环回绕、越界、对象寿命、整数/对齐。TSAN适合跨线程lease释放、元数据复用、准备/退役竞争；owner-only API本来不允许并发，测试不得用并发乱调来替代合同。独立sanitizer构建使用新的build/install，所有相关库采用兼容配置。

Sanitizer看不到设备DMA写入的全部行为，TSAN也不能证明驱动、CQ顺序或pin/unregister安全；native运行时还可能与其地址空间/内存注册约束冲突。软件无报告≠硬件寿命正确，假设备无法复现实际fork pinned页COW或设备错误。保留真实异常、工具不支持及已知误报，不笼统屏蔽整个模块。

产品安全必须单列：当前RPC hello只做版本/端点交换，`canAcceptEncryptedConnection()`返回false；见[TransportFactory](../../thrift/transport/urma_rpc/TransportFactory.cpp)。后续至少测试未授权peer、篡改/重复endpoint、错误epoch、segment权限/范围/长度溢出、跨domain访问、握手洪泛预算、日志不泄密及认证失败清理。Redis ACL验证业务权限，但不补齐控制面身份、DMA授权或传输加密。

本页不把未完成的身份认证、TLS、fork和故障恢复称为“以后优化”；它们是特定部署范围的支持条件。可先交付范围明确的软件SDK与测试桥，产品启用时按实际暴露能力完成对应验证。

## 9. 本页核验范围

只读核对了SDK CMake、package脚本、Core/Native/Folly/Rocket用例函数、Thrift原生fixture，以及固定Redis8.10.2的测试helper和代表用例。测试命令来自现有入口；新fixture接口、长稳时长和mesh矩阵均明确为后续设计。
本轮不执行新的软件测试、目标负载、设备故障注入或系统配置修改，不改变AA选定制品、默认策略或首版交付状态。

本地检查：7个Bash块语法通过，50处相对链接目标存在；6个Python入口help及Redis`runtest --help/--list-tests`成功。3个完整工程测试target与CMake定义匹配；短连接示例完成`prepare`及`churn.json --validate-only`，返回14个有效case，未执行。该计划生成检查借用本机已有完整base的路径/SHA，不构成新制品或目标端验证。
