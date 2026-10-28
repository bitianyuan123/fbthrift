# 68. 原生 Redis 接入 UrmaLab SDK：修改范围、接口合同与工作包

2026-10-28开发交接设计。**可以复用当前 SDK 的 Core/native，但还不能把它直接链接到原生 Redis 就获得 URMA 连接。**
需要新增 C 桥、通用事件驱动、Redis `ConnectionType`、客户端入口和内存所有权适配。
本章只定义这些工作；未修改 Redis 或 SDK 运行时代码，未执行新的设备实验。
fbthrift AA 已知缺陷版本继续保持已完成、严格性能目标未通过、本版剩余候选/必需采集为0；
普通copy只是先建立可调试的功能/对照台阶，注册输出、GET pin和SET最终存储仍列入本章最终开发工作，不因先跑通copy就无限推迟。
本章是新应用的开发范围，不重新打开[最终基线](baselines/fbthrift-urma-rpc-v1-final.json)。

## 1. 原生源码基点与证据边界

选定本地 `../redis` 仓库中可核验的原生 tag **8.10.2**：

```text
原生 tag/commit：8.10.2 = 498ecd0d6d007db11ddb3aea9428552598a78622
src/version.h：REDIS_VERSION "8.10.2"
原生树：无 src/urma.c、src/urmatransport/
经验实现 HEAD：d06076e7ac125b41bf938220af15cf0238be37af
SDK：UrmaLab 0.3.0 / C++ ABI3，wire v3
```

这里的“原生”指该 tag 的 git 对象，**不是当前已改 URMA 的工作树**。核验时无需切换分支、覆盖文件或下载依赖：

```bash
# 在 fbthrift 仓库根目录执行；全部只读。
REDIS_NATIVE_REF=498ecd0d6d007db11ddb3aea9428552598a78622
git -C ../redis rev-parse '8.10.2^{commit}'
git -C ../redis show "$REDIS_NATIVE_REF:src/version.h"
git -C ../redis ls-tree --name-only "$REDIS_NATIVE_REF" src/urma.c src/urmatransport
git -C ../redis show "$REDIS_NATIVE_REF:src/connection.h"
git -C ../redis show "$REDIS_NATIVE_REF:src/iothread.c"
git -C ../redis diff --stat "$REDIS_NATIVE_REF" d06076e7ac125b41bf938220af15cf0238be37af -- src deps/hiredis tests
```

下文以“原生路径＋函数名/行号”引用此固定对象。工作区链接到 Redis 时只作当前实现导航，不能用其修改后的内容替代原生证据。
[旧研究基点记录](../../../redis/docs/URMA-source-baseline.json)也保存了该原生 commit；
[当前 Redis 说明](../../../redis/docs/URMA.md)、[SET/GET 实测基线](../../../redis/docs/urma/performance/baseline.md)
仅用于经验对照，不能当成新 SDK 的移植结果。若目标换成另一个 Redis/Valkey 版本，先比较连接函数表、I/O 线程、回复存储、fork 和 hiredis；不能只改版本号继续沿用本估计。

## 2. 现有 SDK 能复用什么，缺什么

| 范围 | 0.3.0 已有 | 迁移必须补齐的部分 |
|---|---|---|
| 独立库 | `UrmaLab::core`、可选 `UrmaLab::native`；Linux/C++20/Threads，native 编译需SDK头 | Redis是C工程；新增C ABI或本项目内部的C/C++桥，并明确版本/链接/异常边界 |
| 有序传输 | Core 的 SEND/WRITE_IMM/READ、信用、批量、选择性完成、固定描述符、退役 | `Core::write`不等于socket短写；需要有界队列和可写恢复语义 |
| TX/RX内存 | 同Core TX lease、移动RX lease、进程池与本连接配额 | 无任意外部注册源提交；无Redis SDS/robj allocator、GET pin和SET目标接管 |
| 推进 | `progress`、CQ/release/async fd、`PollingPolicy` | 通用`ConnectionDriver/LoopPort`和C事件驱动未导出；ae绑定须另写 |
| 建链 | native `prepare/endpoint/connect`、资源和segment导入 | 无通用listener、地址解析、控制握手、认证、连接超时器或预备连接管理 |
| 退出 | drain、业务取消、设备退役、不确定DMA隔离 | 无Redis fork/PID合同；无应用释放后仍维持drain的C连接壳 |
| 示例/验证 | fake/shim测试；安装consumer；进程内SEND `stream_consumer` | 当前包无已交付的真实双机Core benchmark和原生Redis应用fixture；不能从示例推定硬件/应用验收 |

实际依据：[Core.h](../../thrift/transport/urmalab/Core.h)、[Core.cpp](../../thrift/transport/urmalab/Core.cpp)、
[PollingPolicy.h](../../thrift/transport/urmalab/PollingPolicy.h)、[NativeProvider.h](../../thrift/transport/urmalab/NativeProvider.h)、
[CMake](../../thrift/transport/urmalab/CMakeLists.txt)、[SDK.md](../../thrift/transport/urmalab/SDK.md)、
[源包白名单](../../tools/urma-package/package.py)。库不需要 Folly/Thrift/IDL；Folly `UrmaAsyncTransport` 和 RPC `TransportFactory` 没有进入独立包。
当前安装库为 `urmalab_core_v3/native_v3`，C++头与库必须同版本重编；后续新增C ABI有自己的版本，不自动继承C++ ABI3稳定性承诺。
构建命令沿用[64章](64-urma-sdk-application-integration.md)，不另造一套依赖说明。

## 3. 适配层怎么分，RESP在哪里保持不变

```mermaid
flowchart TD
    A[Redis命令、RESP parser、回复队列] --> B[Redis C ConnectionType shim]
    C[hiredis / benchmark / Tcl测试channel] --> D[客户端C shim]
    B --> E[拟新增C ABI与ConnectionDriver]
    D --> E
    E --> F[已有Core、Pool、PollingPolicy]
    F --> G[已有NativeProvider / URMA SDK]
    B --> H[Redis ae与线程移交]
    E --> I[应用提供的控制握手、地址和连接超时]
```

公共库负责字节流、缓冲寿命、CQ、信用、事件动作、资源配额与退役；Redis shim 负责C返回值、ae阶段、连接引用、回复/输入存储和线程移交。
命令名、RESP2/RESP3编码、AUTH/ACL、错误回复和数据库执行语义保持。URMA连接有单独控制握手和数据帧；普通TCP客户端仍走TCP listener，不能直接连接URMA端口。
“RESP不变”不等于与已有 Redis URMA wire 互通，也不等于URMA数据面自动具备TLS。

建议先采用**同一份 Core/native＋新增独立C桥**，而不是把整个Folly适配器链接进Redis：

```c
/* 拟新增接口，不是当前SDK头文件；名称待API评审固定。 */
typedef struct urc_connection urc_connection;
typedef struct urc_write_ticket urc_write_ticket;
struct urc_options { uint32_t struct_size, abi_version; /* 有界配置 */ };
struct urc_event { int fd; uint32_t role, mask; uint64_t generation; };

ssize_t urc_writev_copy(urc_connection *, const struct iovec *, int);
ssize_t urc_read_copy(urc_connection *, void *, size_t);
int urc_progress(urc_connection *, uint32_t completion_budget);
int urc_events(urc_connection *, struct urc_event *, size_t capacity);
/* 还需deadline/action、detach/attach、错误、queued_bytes、drain/abort、fork接口。
 * C接口不暴露std::vector/shared_ptr/异常或URMA原生结构；所有回调说明owner和重入合同。 */
```

设计先固定API行为再选库名；`uc_*`/`ConnectionDriver`的旧草案不是已存在入口。
运行时变更需更新源码/制品manifest；新Redis结果另建身份记录，不能覆盖AA快照。

## 4. 原生服务端具体改在哪里

以下行号均对应原生 `498ecd0d...`，用第1节的 `git show REF:path` 可以复核。

| 原生位置 | 已有行为 | 新适配工作及归属 |
|---|---|---|
| `src/connection.h:47` `ConnectionType` | C函数表：create/accept/connect、write/writev/read、handler、sync IO、event-loop和pending-data钩子 | 新`src/urma_sdk.c/.h`实现函数表；公共C桥不包含Redis `connection`/`client`类型 |
| `src/connection.c:61` `connTypeInitialize` | 注册TCP、Unix、TLS | 注册URMA类型；新增类型查找。不是运行时加载现成模块即可插入 |
| `src/server.c:3249` `initListeners`，`src/config.c` | 按port/TLS/Unix配置构造listener | 新URMA listener/控制端口和容量配置；启动期校验SDK/模式/不支持组合，配置变更规定是否只影响新连接 |
| `src/socket.c:301` accept；`networking.c:1666` `acceptCommonHandler` | 创建connection，先准入，再`connAccept`，accept回调可能关闭连接 | URMA先得到控制socket，再异步准备/交换Endpoint；只有设备连接就绪才通知CONNECTED，保留refs/close-scheduled语义 |
| `src/networking.c:3893` `readQueryFromClient` | `connRead`填querybuf，再原RESP解析 | copy阶段仅替连接读取；返回已存在RX前缀，不在read里等CQ或现场注册 |
| `src/networking.c:2599` `_writevToClient`、`:2847` `writeToClient` | 拼iov，短写后按`sentlen`/reply队列推进，保留每事件写预算 | copy阶段保持原回复对象；adapter接管已接受前缀的副本，容量不足后安排可写恢复 |
| `src/server.c:1977/2054` `beforeSleep` | pending输入处理在AOF flush前；AOF flush在回复和送I/O线程前 | 接入pending-data钩子和deferred就绪队列，不从CQ回调任意执行命令/回复 |
| `src/iothread.c:334/776` 分配/回收client | client会移交I/O线程，连接可unbind/rebind；主线程执行业务 | 补owner移交和fd/timer迁移；见第6节，不能把Core同时交给主线程与I/O线程 |
| `src/server.c:7485/7497` child清理/`redisFork` | RDB/AOF等fork后清理不用的资源 | 显式fork准备/父恢复/子失效钩子；不能在子进程调用继承的C++退役服务或锁 |
| `src/Makefile`、依赖构建/安装脚本 | C工程及hiredis构建 | C桥单独由C++20编译，Redis仅包含C头；正确链接C++ runtime、Threads/dl并打包版本，不强制所有Redis C文件改用C++ |

原生函数表**没有 `readv` 槽**。需要通用 `readv` 时由C桥按顺序填多段并保存部分RX偏移；不能声称原生Redis已有对应hook。
`writev`必须按iov顺序接受前缀，含跨iov边界的短写、零长度iov、总长度溢出和`int`返回上限；`iovcnt`上限与资源配额均须验证。
地址、`is_local`、protected-mode、ACL来源和错误文本使用真实控制面peer信息；不能把所有URMA连接报告成loopback。
`blocking_connect/sync_write/sync_read/sync_readline`只能在允许阻塞的调用上下文按截止时间等待并推进driver；不得对控制socket调用原`syncRead/Write`来假装访问URMA字节流，也不得在已运行的owner回调中嵌套等待。

## 5. 短写、EAGAIN、完成与关闭合同

### 5.1 同一个“可重试”在三层返回值不同

| 层 | 暂无数据/容量 | EOF/永久失败 | 对已接受输入的保证 |
|---|---|---|---|
| Redis `ConnectionType` | read/write可返回`-1`且state仍CONNECTED；原生调用方按state识别EAGAIN，不应只依赖errno | read EOF为0并转CLOSED；永久错误转ERROR并保留last_errno | 正数是本次接受字节前缀，调用方可释放/复用这一段 |
| hiredis `redisContextFuncs` | recoverable返回0 | fatal返回负数并设置`c->err`；EOF应按hiredis错误合同上报 | write函数消费`c->obuf`的前缀，外层据返回值删前缀 |
| Core | `write`返回Status；拒绝可同步回调且**消费全部输入lease** | Accepted后仍可能设备错误/Uncertain；业务回调不证明DMA停止 | 仅接受同Core TX lease；Status::Ok是操作准入，不是远端命令成功 |

原生依据：`src/connection.h:190–225`、`deps/hiredis/hiredis.h:241`；SDK依据为 `Core.h` 的 write合同与 `Core::writeInput`。
Redis shim可设置`errno=EAGAIN`供兼容诊断，但必须同时保持正确connection state。不能把Core拒绝后已消费的lease当作仍属于调用者，再次提交。

### 5.2 copy阶段的实现顺序

```cpp
// 设计伪代码。所有队列/请求节点冷态有界预留；不在这里等待/注册。
writev_copy(iov) {
  guard_connection_lifetime();
  prefix = bounded_prefix(iov, byte_budget, free_tx, free_operation_slots);
  if (prefix == 0) return would_block_and_schedule_future_progress();
  ticket = reserve_request_before_any_callback();
  leases = acquire_same_core_tx_for(prefix);
  if (!all_acquired) { release_all(); release(ticket); return would_block(); }
  copy_prefix_and_set_lengths(iov, leases);
  status = core.write(leases, completion_record_only, ticket);
  // 接受和拒绝都消费leases；completion可能已同步记录，不能再访问旧lease。
  // 拒绝时只对确证未准入的输入返回可重试；Uncertain永久失败，不重放。
  return accepted_prefix_or_mapped_error(status, ticket);
}

on_core_rx(lease) { append_to_bounded_rx_queue(move(lease)); mark_readable(); }
read_copy(dst) {
  copy_available_prefix_and_advance_rx_offset(dst);
  release_only_fully_consumed_leases();
  // 空队列且未EOF：would-block；缓冲数据先读完，再报告正常EOF。
}
```

Core完成回调先更新桥接层状态，再在规定ae阶段通知Redis，不能直接用回调中的失效client指针。
每次write返回的正数是本地稳定接管，不等待CQE；设备故障后来到达时终止连接，不能猜测业务是否执行而重发。
如果Core在同步pump期间已失败，桥接层也要保留“已准入/设备结果不确定”和“未准入”的区别。

资源归还、credit到达、Unposted重试都是进度来源。`releaseFd()`主要用于RX lease归还，**不是全局TX池任意连接释放的通用可写通知**；
公共驱动须维护TX/operation等待者或有界重试调度，不能要求“下一条CQE会自然唤醒”，也不能持续订阅一个永远可写的控制socket。

### 5.3 正常close不能直接映射Core::close

Redis在`CLIENT_CLOSE_AFTER_REPLY`路径认为正数write已把回复交给传输；copy桥此时可能仍有未提交/未完成字节。
立即`Core::close`会失败待发操作，因此正常关闭应：解除Redis回调→传输对象独立保活→`drain()`有界推进→安全退役。
超时/设备错误走abort，回调恰好一次；abort不解除DMA或远端READ源寿命。client可释放，退役对象不得再回调它。
shutdown、正常EOF、错误、close-after-reply分别建状态；不要用一个析构函数混合决定它们。

Redis回复队列在短写成功后缩小，但URMA仍持有复制后的数据。新增transport queued/retained bytes查询与INFO/客户端输出限制记账；
连接、进程、注册arena、待退役和quarantine分别有界，不能把移入SDK的内存从Redis预算中隐去。

## 6. ae和I/O线程：先单owner，再完成受控移交

首阶段配置 `io-threads 1`，验证完整的copy字节流与回压；这只是明确的开发里程碑，不宣称已经支持原生多I/O线程。
随后实现原生8.10.2的移交合同：

```text
旧owner：停止读写/本地重试 -> 撤CQ/release/async watcher和timer -> 排除正在执行回调
        -> 发布{connection, generation, pending readiness, absolute deadline}
新owner：获取移交 -> Core.bindOwner() -> 安装实际事件源 -> 处理已有RX/待写 -> 有界progress
```

`bindOwner()`只记录线程身份，不提供并发锁或安全移交。Core操作必须串行；跨线程可释放RX lease，但这不是允许两个线程同时poll/write。
pending输入、deadline、close请求、最后引用释放和过期fd事件必须携generation并在迁移后继续有进度。
主线程处理命令期间，传输驱动不能从I/O线程再次调用同一个client读写handler；遵守`CLIENT_IO_READ_ENABLED/WRITE_ENABLED`等原生门槛。

原生 `ConnectionType.has_pending_data/process_pending_data`已能承接部分deferred工作，可先复用；必要的新钩子只为明确缺失的阶段增加。
`CONN_FLAG_WRITE_BARRIER`要求同轮读写次序，`appendfsync always`还依赖`beforeSleep`先flush AOF再回复/送I/O线程；
不能仅复制socket.c的回调顺序，却把URMA完成直接接到另一个提前回复的路径。

公共驱动需要：CQ event消费/ACK、arm后重查；busy/adaptive-timer不订阅CQ fd；release/error事件保留；next-turn重试和绝对timer；
有界完成数/时间/写字节及跨连接公平性。不要在一次 `progress()` 内递归驱动整个Redis业务循环。
共享timer可作为后续策略，但不直接套用fbthrift实验参数：AB的server16→1虽提高吞吐，P99回退22.37%，未被采用。
[已实测的调度反例](62-20261027-ab-final-baseline.md)、[一般事件合同](27-reusable-urma-adapter-design.md)

## 7. 客户端、benchmark和测试连接也必须修改

仅服务端新增 `ConnectionType` 不足以形成可测应用。原生客户端使用hiredis，不经过服务端函数表：

| 入口 | 原生事实 | 迁移交付 |
|---|---|---|
| hiredis连接/读写 | `redisConnectWithOptions/redisConnectNonBlock`选TCP/Unix；`redisContextFuncs`提供read/write；reconnect仍按connection_type分支 | 独立URMA context工厂、C桥privctx、读写/close/reconnect、阻塞和异步适配；保持RESP reader和错误合同 |
| `redis-benchmark.c:625` `createClient` | 直接`redisConnectNonBlock`；多个位置用`context->fd`注册AE_READABLE/WRITABLE | 增加显式transport参数、注册真实多事件源或经过验证的聚合通知；不能把CQ fd当RESP可读socket |
| `redis-benchmark.c:555` `writeHandler` | `cliWriteConn`短写推进；EAGAIN路径可在while中立即重试 | URMA容量暂缺时返回事件循环，等待未来progress；否则同owner不能消费释放容量的CQ，形成自阻塞 |
| `src/cli_common.c:125` `cliWriteConn` | 先追加`c->obuf`再走hiredis；有回滚/剩余后缀处理 | 普通copy路径先保留语义并验证短写；注册输出优化另立入口，不能把可修改请求偷偷视为immutable |
| `redis-cli`及同步命令 | 可以在同一连接上AUTH/SELECT后请求 | 支持显式URMA连接、超时/取消和受控同步推进；事件线程中禁止嵌套阻塞wait |
| `tests/support/redis.tcl:57` | 直接Tcl `socket`/`tls::socket`，另有reconnect/raw/blocking/deferred | 新Tcl channel或测试client bridge接URMA；保留原TCP基准，打印真实transport及字节路径 |

hiredis原生`read/write`的recoverable=0与benchmark外层EAGAIN转换须逐层核对，不能复用服务端的-1规则。
阻塞客户端可以在**自己的阻塞上下文**等待事件并推进Core；这不授权服务端ae业务回调阻塞。

最早可用独立C/RESP测试client做PING/SET/GET/二进制值/流水线功能，不必先改全部Tcl；但这不等于`runtest`全套已走URMA。
本估计采用“先独立RESP client，随后Tcl直连channel适配”的方案；需要预装对应Tcl开发环境，并实现阻塞、fileevent、raw读写和reconnect。只交付代理不满足后续原生直连测试范围。
使用TCP→URMA代理跑原有测试，只能标为代理集成覆盖，不能作为直连延迟、短写或owner事件合同的验收。
测试层次及已有用例复用以[69章](69-sdk-functional-stability-test-plan.md)为准；本章不追加fbthrift基线测试。

## 8. 从copy接入走向注册输出、GET源与SET最终存储

### 8.1 阶段A：普通copy合同先正确

服务端 `connWrite/writev`将稳定前缀复制到本Core TX，RX复制到原querybuf；数据库对象和RESP parser保持原生分配方式。
这一步不是零拷贝，但能独立验证wire、信用、异步推进、关闭及两端连接入口。计量TX/RX copy、WR/CQE、队列、CPU与延迟，不隐藏兼容路径成本。

### 8.2 阶段B：直接生成注册输出

为RESP前缀、reply block和客户端输出提供reserve/commit或注册allocator，将最终编码写到可提交TX。
需要改Redis回复构建/`_writevToClient`及hiredis输出管理；只改连接函数发生得太晚，不能删除已写进普通SDS的复制。
保持普通append“返回后输入可修改”；prepared不可变模板作为不同API/负载记录。小回复不为节省几字节而新增每请求注册/堆分配。

### 8.3 阶段C：外部注册源与GET pin

现有Core拒绝任意外部注册区和另一Core TX；GET现成DB对象不能直接构造成当前`Lease`。
公共库需另增注册region/source引用合同，至少校验domain/context、epoch、generation、offset/length、访问权限，并独立预留有限描述符及完成映射；不能只接收任意span绕过容量。
本地source pin、业务对象引用、设备在途计数分开：删除/覆盖/过期只是减少DB引用，物理源须等本地完成覆盖或安全退役。

Redis侧修改 `src/networking.c` 的引用回复与iov展开、`src/object.c`的对象释放、SDS/对象池分配路径。
主线程的`robj`引用计数不能假设可由任意I/O/CQ/退役线程修改；最后release回到合法owner，或者采用经过验证的独立线程安全pin账本。
小RESP头/CRLF可以由注册TX提供，正文由注册对象SGE提供；不能把它写成当前SEND gather已经支持任意业务对象。

外部源会打破“Part不多于本连接txSlots”的现有容量依据，必须重新设计总descriptor上限；不得恢复`maxWrites×maxParts`矩阵。
[当前有界描述符与容量证据](validation/20261027-y-transport-review.md)、[原Redis对象池经验](../../../redis/src/urmatransport/ub_registered_pool.h)

### 8.4 阶段D：SET接收最终存储

有限循环RX窗口不能长期充当数据库value池，否则少数长寿命key就耗尽credit。可选路径需明确：

1. 兼容路径继续RX→querybuf/对象物化，计量复制；它是保底，不冒称零拷贝。
2. 新直接路径由独立注册对象池提供最终目标，parser识别bulk长度后异步READ入该目标，完成后沿原语义接管为argv/value。
   READ pending期间不得grow/trim/move目标；语法错误、NX/XX失败、断连、超时均须独立释放业务引用和DMA pin。
3. 若选择替换RX buffer loan给DB，则需新RQ目标和credit协议，以及租约/对象池容量分离；不是只把现有RX指针交给SDS。

当前Core READ模式已有offer/ACK，但目标是其传输RX资源；没有公开“READ到Redis任意最终对象”的接口。
阶段D因此要新增公共destination lease/异步完成接口和版本化控制描述，复用建链segment信息；业务消息携offset/length/epoch，避免再发地址查询RPC。
源ACK与本地描述完成共同决定源释放，READ有额外完成依赖，不能宣称无控制开销。保留本地READ进度资源，防双向源都占满等待ACK。
RESP命令/回复保持原样；传输层控制扩展两端必须协商，不兼容时明确拒绝，不能在不确定已执行后切TCP重放。

已有Redis大SET证明直接最终存储有收益，但限定于其旧实现、单机真实UB、prepared输入和固定布局；
256KiB阈值、1MiB/C4成绩、owner预算不能直接移到新Core。
[旧SET时序/IPO](../../../redis/docs/urma/reference/set-read.md)、[负载与方法](28-app-on-urma-performance-method.md)

## 9. fork、RDB/AOF和部署功能边界

当前Core/native没有已交付的PID/fork guard，`ArenaMemory`也未设置`MADV_DONTFORK`；不能把旧Redis实现的guard当成SDK能力。
Redis的RDB/AOF后台子进程需要DB快照，而不会继承父进程所有线程；在子进程调用继承的mutex、退役线程、SDK析构或设备操作可能失去进度。

**copy阶段的实现方向：** 数据库对象保持原生堆/COW；transport使用单独映射及经provider核验的fork策略。
fork前停止连接迁移/提交入口，形成可验证的资源快照；父进程恢复owner；子进程把继承连接标成不可用，只做允许的fd/映射处置，绝不走父设备销毁/正常C++退役路径。
若采用DONTFORK，必须覆盖独立整页arena而不是对普通堆中一段误操作邻接对象，并验证目标SDK的注册/映射/句柄语义；这仍是待开发和待验证的方案。
copy里程碑未完成这项前，显式关闭fork能力或拒绝该配置；禁用范围包括自动save/AOF rewrite、复制fullsync和module触发，不能只拦BGSAVE/BGREWRITEAOF命令。
普通AOF追加/flush与后台rewrite分别验收；此阶段不能宣布支持完整RDB/AOF后台维护。

**注册DB对象阶段还多一项实质问题：** 这些页是子进程快照需要的数据，不能全部DONTFORK。
父进程CPU写触发COW后，虚拟地址对应页可能变化，原注册/pin可能仍指向旧页；设备DMA写又可能绕过CPU页写保护/COW，破坏子进程所见快照。只加`getpid()`不能解决。
必须选定并验证目标provider支持的fork/COW注册合同，或实现明确的快照/不可变对象替换策略、独立元数据与页生命周期，确保DB读值和DMA源一致。
一种需要实现和验证的方案是按fork epoch冻结旧数据页：fork前排空对旧epoch的DMA写，旧DB数据页在child存活期间禁止CPU/DMA修改；
父进程更新分配到child不共享的新epoch，SDS trim/realloc和共享对象修改转为复制到新对象，元数据不能与冻结payload共用会被写的注册页。
旧页继续供child读取及父GET只读发送，只有子进程快照引用、DB引用和DMA pin全部结束才回收。
这还要审计`dismissMemoryInChild`、子进程对象释放、主动碎片整理和所有修改命令，计量双epoch驻留与复制，不能仅增加一个pin引用计数。
若目标环境不支持所选合同，则注册DB直接路径只能以“禁用fork的明确运行配置”单独交付，普通copy路径仍须完成完整RDB/AOF后台维护支持；
不能把它包装为全功能零拷贝Redis。新增的快照复制/驻留/暂停时间也计入代价。

以下范围分别记录，避免“SET/GET通过”升级成全Redis能力：

| 功能 | 本迁移计划的处理 |
|---|---|
| RESP2/3、AUTH/ACL、二进制值、pipeline、普通命令错误 | copy阶段保持既有语义，直连客户端/功能证据必须覆盖 |
| AOF写屏障、RDB/AOF fork | 普通copy完整交付内的工作包；注册DB需额外fork合同 |
| I/O线程 | 单线程里程碑后完成owner移交；未完成前拒绝未支持配置 |
| replication、cluster bus、Sentinel | 初期保留原TCP/TLS路径，测试与URMA客户端共存；改这些链路为URMA是额外工作，不由客户端端口适配自动获得 |
| TLS和不可信网络 | TCP/TLS保持；URMA endpoint token不是TLS替代。若需URMA加密/认证，另定义数据面与控制面方案 |
| modules、主动碎片整理、对象编码转换、fork扩展 | 普通copy尽量沿用原行为；涉及注册对象移动/释放者必须逐类覆盖或显式禁止，不假定allocator替换天然兼容 |

## 10. 工作包、人周与依赖

下列是**代码审阅后的工程估计，不是工期承诺**；1人周按1名合适工程师5个工作日计算，包含设计、实现、自审和相应软件回归。
假设使用上述固定Redis基点、Linux同一目标架构和稳定SDK/驱动；能复用Core/native，设备和两台测试机按计划可用；
不包含采购/排队、未知vendor缺陷修复、跨版本移植、TLS数据面、把replication/cluster改URMA或全部模块兼容。
原生测试总方案由[69章](69-sdk-functional-stability-test-plan.md)维护，下面P7/Z5是执行与修复预留，不能再与69重复相加。
公共C桥/驱动若由SDK团队交付，P1只计一次，Redis团队消费其产物。

| 包 | 具体产物与完成证据 | 前置 | 人周估计 |
|---|---|---|---:|
| P0 基点与合同 | source/binary/runtime清单、配置范围、API/线程/存储图、原生TCP构建可复现 | 无 | 0.5–1 |
| P1 公共C桥/驱动 | C头与版本、异常隔离、copy前缀、RX队列、事件动作、drain/错误/有界资源；fake负例 | P0；可与P2/P4设计并行 | 2–4 |
| P2 建链与资源 | 控制listener/connect、Endpoint交换、冷线程准备、失败退役、地址/超时/资源预算 | P0，接口与P1对齐 | 1.5–3 |
| P3 Redis服务端单owner | ConnectionType/config/Makefile、ae pending/barrier、短写/EOF/close-after-reply、内存记账 | P1/P2 | 2–3 |
| P4 客户端与功能入口 | hiredis/cli/benchmark连接与事件桥；最小RESP harness及Tcl入口方案，不是假fd替换 | P1/P2，可与P3并行 | 1.5–3 |
| P5 原生I/O线程 | unbind/rebind、generation、排队移交/关闭/持有RX竞态回归 | P3，P1移交API | 2–4 |
| P6 普通对象持久化 | fork guard、子进程资源策略、AOF屏障、RDB/BGREWRITEAOF及失败恢复 | P3，目标SDK fork合同 | 2–4 |
| P7 copy集成与定点性能 | 原生测试适配、故障/资源/线程组合、双机TCP同合同control、PROF/CPU/阶段、操作指南 | 随P3–P6推进，最终集成串行 | 3–5 |
| Z1 注册输出 | RESP/hiredis reserve/commit、普通/immutable输入分离、copy字节证明 | P1/P3/P4 | 2–3 |
| Z2 外部源＋GET | region/pin/descriptor公共接口、GET对象注册/最终释放、覆盖/删除/慢客户端 | P1，稳定P5所有权 | 4–7 |
| Z3 SET最终目标 | destination lease、READ控制扩展、parser pending/接管、回压和异常寿命 | Z2公共region，P3/P4 | 4–7 |
| Z4 注册DB与fork | 页/注册/COW/快照策略及持久化一致性，明确不支持组合 | P6、Z2；与Z3部分并行 | 3–6 |
| Z5 零复制集成验证 | 真实路径覆盖、混合尺寸/长持有、CPU/内存/尾部取舍、协议兼容与交付记录 | Z1–Z4 | 2–4 |

- **单owner、无fork的copy功能里程碑：** P0–P4，加P7中的首轮1–2人周，约 **8.5–16人周**。这是开发检查点，不是生产完整交付。
- **包含原生I/O移交与普通对象持久化的copy交付：** P0–P7合计约 **14.5–27人周**，已包含前一里程碑，不能重复相加。
- **再完成注册输出、GET/SET最终存储与注册DB fork合同：** Z1–Z5增量约 **15–27人周**，完整计划合计约 **29.5–54人周**；若目标provider不支持方案，先回到已定义的替代设计评审，不无限延长实验。

估计范围较宽的原因可核对：P1目前没有公共驱动/C ABI，P4原生客户端假设单socket，P5原生8.10.2有真实连接迁移，Z2/Z3新增当前Core没有的源/目标合同，Z4依赖设备注册与OS COW行为。
这些不是简单接线工作。每包首个可编译/软件可验证产物完成后更新剩余估计，保留原估计与偏差原因；不把人周除以人数当日期承诺。

建议并行角色：①熟悉URMA/SDK、C++ RAII与DMA寿命的公共库负责人；②熟悉Redis C/ae/I/O线程/回复对象/fork的适配负责人；
③熟悉hiredis/Tcl、双机压测、perf/BPF及窗口计量的验证负责人。P1/P2公共合同先对齐，服务端P3与客户端P4并行；
P5/P6可在所有权接口稳定后分开推进，最终关闭/迁移/fork组合必须联合复核。单人可以执行，但不可按三人并行估计安排。

## 11. 交付件与停止条件

最终交付应可独立复建和复查，至少包含：

1. 固定版本的Core/native源包和安装包；新增C桥/驱动源码、C头、ABI说明与C消费者，独立双机Core测试程序/使用说明另行交付。
2. 基于原生`498ecd0d...`的Redis最小分层补丁：连接/配置/构建、客户端/测试入口、I/O/fork、注册输出/对象分别可审阅；不以当前d060整仓替代迁移补丁。
3. 服务端、cli、benchmark及测试工具制品身份；离线依赖、SDK/provider/驱动要求；控制端口/实际数据面可验证。
4. 每阶段支持矩阵、容量上限、失败/退役状态、计数/PROF位置、原始结果与已知限制。功能成功、软件测试、硬件结果、净性能收益分开记录。

在每阶段开始前选定有限场景、比较合同、候选数量和结束规则；达到该阶段范围即可交付，未测范围明确保留。
copy阶段完成不能称零拷贝；注册输出完成不能称任意GET/SET零复制；fbthrift旧收益不能代替新Redis对照。
若新方向只支持特定运行配置，必须在配置校验和文档同时体现，而不是默认启用后依靠用户避开。
[通用方法与已有反例](28-app-on-urma-performance-method.md)、[SDK接入责任](64-urma-sdk-application-integration.md)、
[现有Redis实现经验审查](33-generic-sdk-redis-review.md)是本章的依据；具体测试总体由[69章](69-sdk-functional-stability-test-plan.md)承接。
