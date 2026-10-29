# 68. 原生 Redis 接入 UrmaLab：可复用边界、修改点与接口约束

当前机制与接入边界见[72独立机制](72-independent-mechanisms.md)：通用Core/native、Folly驱动及Prepared资源已迁到独立库。本章的流程/历史性能证据保留；此前标为待提取的能力以72章和公开头为准，不作为新制品硬件结果。

**当前实现入口：[71独立库接入](71-installed-library-integration.md)。C公共运行时和Redis安装库接入已实现，原C++Core仍保持原接口；本文有关统一domain/任意外部region的内容是设计，不是新增已交付能力。软件回归与真实设备验收分开记录。**

2026-10-28 源码审阅。**现有 Core/native 可以用于原生 Redis 接入。尚未完成的是 Redis 适配实现；稳定 C ABI 和通用事件驱动的独立发布不是接入前提。**
本章按文件、接口组与状态转换给出修改量；代码行数在补丁实现后统计。本文方案尚未实施；原生 Redis 接入不改变[已完成的 fbthrift 基线交付](62-20261027-ab-final-baseline.md)。

## 1. 源码基点与术语

| 对象 | 固定版本或含义 |
|---|---|
| 原生 Redis | tag `8.10.2`，commit `498ecd0d6d007db11ddb3aea9428552598a78622`；该树没有 `src/urma.c`、`src/urmatransport/` |
| 当前 Redis 经验实现 | commit `d06076e7ac125b41bf938220af15cf0238be37af`；用于参考，不能当成新 SDK 的移植结果 |
| 独立 SDK | UrmaLab 0.3.0，C++ 二进制接口版本 3，传输协议版本 3；目标为 Linux/C++20 |
| RESP | Redis Serialization Protocol，Redis 请求和响应的字节编码 |
| `owner` | 对某连接串行执行 `Core::write/progress/drain` 的线程；不等于数据库对象所属线程 |
| TX/RX lease | 对注册发送/接收内存带归还条件的引用；释放条件由 Core 与设备完成状态共同决定 |
| CQ/CQE | 完成队列/完成队列项；表示设备操作进展，不等于 Redis 命令完成 |
| 复制适配 | 回复复制进 Core TX；接收数据复制进原生 Redis 输入缓冲区；用于保持原生对象分配方式 |
| 外部对象零拷贝 | 直接提交业务已持有的注册对象，或直接接收到最终业务对象；不同于复制适配，也不同于只消除传输层中转复制 |

原生证据来自 git 对象，工作区 `../redis` 已包含旧 URMA 修改。以下操作不切换或修改工作树：

```bash
# 在 fbthrift 仓库根目录执行。
REDIS_NATIVE_REF=498ecd0d6d007db11ddb3aea9428552598a78622
git -C ../redis rev-parse '8.10.2^{commit}'
git -C ../redis show "$REDIS_NATIVE_REF:src/version.h"
git -C ../redis ls-tree --name-only "$REDIS_NATIVE_REF" src/urma.c src/urmatransport
git -C ../redis show "$REDIS_NATIVE_REF:src/connection.h"
git -C ../redis show "$REDIS_NATIVE_REF:src/iothread.c"
```

## 2. 是架构限制，还是尚未实现适配

判断分三个层次：

| 要求 | 当前依据 | 结论及修改归属 |
|---|---|---|
| Redis 保持 RESP，以 URMA 收发字节流 | Core 已有有序收发、`writeCopy`、TX/RX lease、批量提交、信用和退役 | **可接入；应用适配未实现。** 在 Redis 工程中增加内部 C/C++ 桥及 `ConnectionType`，不要求修改 Core 协议 |
| C 源码调用 C++ Core | 编译器支持 `extern "C"`；Redis 可以只将桥接文件按 C++20 编译 | **构建与封装工作。** 不必把全部 Redis 改成 C++，也不必先承诺跨版本稳定 C ABI |
| 将同一套事件驱动复用于多个应用 | Core 已暴露 `progress/arm/consumeEvents` 及不同通知 fd；Folly 适配在独立包外 | **公共实现尚未提取。** 可先在 Redis 桥内实现，再抽取经过第二应用验证的公共代码；不是 Core 不能连接 Redis |
| 多 IO 线程迁移连接 | Core 有 `bindOwner`；原生 Redis 有 unbind/rebind 钩子 | **适配状态机工作。** 需要停止旧线程事件、移交待处理状态、安装新线程事件；不要求 Core 并发访问 |
| 直接生成注册发送内容 | Core 已有 `acquireTx`、`Lease::mutableData/resize`、`write` | **现有接口可支持。** Redis 回复构造与客户端编码需要接入注册分配；Core 不要求新协议 |
| 任意已注册 GET 对象直接发送 | `Core::writeInput` 只接受同一 Core 的 TX lease | **现有内存接口有范围限制。** 若库目标包含任意业务对象零拷贝，必须扩展源引用与描述符接口；仅改 Redis 连接函数不够 |
| SET 直接 READ 到最终数据库对象 | Core READ 目标为传输 RX 资源，没有公共外部目标接口 | **需要扩展库接口及应用对象接管。** 协议扩展须版本协商；不影响复制适配的可行性 |
| RDB/AOF 后台 fork | 当前 SDK 无 fork/PID 约束；注册区无已验证的继承策略 | **设备与内存生命周期约束尚未实现、验证。** 影响持久化功能组合，不等于连接层不能接入 |

源码：[Core.h](../../thrift/transport/urmalab/Core.h)、[Core.cpp](https://gitcode.com/m0_55516326/urmalib/blob/main/Core.cpp)、
[NativeProvider.h](../../thrift/transport/urmalab/NativeProvider.h)、[ArenaMemory.cpp](https://gitcode.com/m0_55516326/urmalib/blob/main/ArenaMemory.cpp)、
[独立构建](../../thrift/transport/urmalab/CMakeLists.txt)。`UrmaLab::core/native` 不依赖 Folly、Thrift 或 IDL；C++ 头与库按同一版本重编。

**架构评价：** 连接传输与应用框架已分离，满足 Redis 字节流适配的基础。内存接口目前面向 Core 管理的传输槽位；若交付目标是“任意应用仅换连接层，即得到任意业务对象零拷贝”，则接口抽象范围不足，需要设计扩展。不能将后一个目标的缺口写成前一个目标不可行。

## 3. 字节流适配：从写入调用到设备完成

下图说明为何返回正数之前必须取得输入所有权，以及为何连接关闭仍需要异步完成处理。图中桥接层为拟新增实现；Core/native 为已有代码。

```mermaid
sequenceDiagram
    participant R as Redis writeToClient
    participant B as 内部 C/C++ 桥
    participant C as 现有 Core
    participant U as URMA 设备与完成队列
    R->>B: connWritev(iov)
    B->>B: 按容量选择有序前缀，预留完成记录
    alt 没有可接管容量
        B-->>R: -1，连接保持 CONNECTED
        Note over R,B: 保留输入；等待后续资源进展再调用
    else 可以接管前缀
        B->>C: writeCopy(prefix, callback)
        C->>C: 复制至注册 TX，准入操作
        C->>U: postBatch，或保留待提交操作
        C-->>B: Status::Ok
        B-->>R: 已接管字节数
        Note over R,C: Redis 可释放该输入；Core 持有设备所需内存
        U-->>C: 后续 progress 观察完成
        C-->>B: callback，释放完成记录
        B->>B: 恢复可写，或完成排空后退役
    end
    Note over B,C: callback 也可能在 writeCopy 内同步发生；记录必须先于调用建立
```

### 3.1 内部 C/C++ 边界

```c
/* 拟新增 Redis 内部头；不是已交付 SDK 接口。 */
typedef struct redis_urma_stream redis_urma_stream;

ssize_t redis_urma_writev(redis_urma_stream *, const struct iovec *, int);
ssize_t redis_urma_read(redis_urma_stream *, void *, size_t);
void redis_urma_progress(redis_urma_stream *, unsigned completion_budget);
void redis_urma_begin_drain(redis_urma_stream *);
void redis_urma_abort(redis_urma_stream *, int error);
size_t redis_urma_retained_bytes(const redis_urma_stream *);
/* 另含：建链、事件源枚举、截止时间、移交、错误查询、父子进程处理。
 * 所有 C++ 异常在桥内转换；C 头不暴露 STL、智能指针或 C++ 对象布局。 */
```

第一版可将桥接源码与 Redis 一起构建，按固定 SDK 版本重编。只有需要独立分发且跨版本兼容时，才另行定义公开 C ABI、结构大小和版本协商；两者不构成先后依赖。

### 3.2 返回值、准入与重试

| 层 | 暂无数据或容量 | EOF/永久错误 | 输入寿命 |
|---|---|---|---|
| Redis `ConnectionType` | `-1`，连接状态保持 `CONNECTED`；可同时设置 `EAGAIN` | EOF 为 0 并转 CLOSED；永久错误转 ERROR | 正数表示已接管的有序前缀，调用方可立即释放或修改 |
| hiredis `redisContextFuncs` | recoverable 返回 0 | fatal 返回负数并设置 `c->err`；EOF 按错误处理 | 返回写入前缀长度后，hiredis 可删除 `obuf` 对应字节 |
| Core `write/writeCopy` | 未准入返回 `Exhausted` 等错误；回调可能同步发生 | 准入后仍可能失败；设备提交结果不确定时不得重放 | `write` 接受或拒绝均消费输入 lease；`writeCopy` 复制成功准入后不再依赖调用者输入 |

```cpp
// 设计伪代码；前缀、完成记录与事件重试队列均有界。
ssize_t bridge_writev(iovec_span input) {
  auto connection_guard = retain_bridge_until_return();
  if (validated_total_bytes(input) == 0) return 0;
  if (core.state() != State::Ready) return redis_terminal_error();
  auto ticket = completion_records.try_acquire();
  if (!ticket) return redis_would_block();
  auto prefix = select_ordered_prefix(input, max_bytes_per_turn, tx_capacity);
  if (prefix.empty()) { release(ticket); return redis_would_block(); }
  ticket->retain_for_synchronous_callback();
  Status status = core.writeCopy(prefix.spans(), prefix.count(), record_result, ticket);
  // writeCopy 的非 Ok 返回发生在未准入路径；Ok 后的设备错误走连接失败，不重放。
  return map_admission_result(status, prefix.bytes(), ticket);
}

void on_rx(Lease&& lease) {
  bounded_rx_queue.append(std::move(lease));
  schedule_redis_read_handler();  // 在合法事件循环阶段调用，禁止任意线程直接进入命令执行
}
```

原生依据：`src/connection.h:190–225`、`deps/hiredis/hiredis.h:241`。SDK 依据：`Core::writeInput/writeCopy`。
`writeCopy` 是操作级准入接口，不是 POSIX 短写；前缀选择、Redis 返回值转换和可写恢复属于适配层。

| 直接返回与回调组合 | 原因 | 桥接层处理 |
|---|---|---|
| 非空输入，非 `Ok` | 当前操作在准入前被拒绝；可能已发生本地复制，但未提交这个新操作 | 仅 `Exhausted` 且 Core 仍为 Ready 时安排容量重试；`Invalid/Closed` 或连接失败不能映射为无限 EAGAIN |
| 非空输入，`Ok`，回调尚未发生 | 当前操作已准入，可能已提交，也可能等待资源 | 返回接管字节数；业务不得重新提交该前缀 |
| 非空输入，`Ok`，同步失败回调已发生 | `writeInput` 准入后调用 `pump`；`Uncertain` 等错误可同步进入 `fail`，函数仍返回 `Ok` | 记录已准入和失败，终止连接；不得把该前缀改判为未准入并重放 |
| 总长度为 0，`Ok` 和同步成功回调 | `writeCopy` 的零长度分支没有建立操作 | 返回 0；不能当作已发送一次设备操作 |

这里“未准入”只描述本次输入，不能推导同连接已有操作都没有 DMA。非 Ready 时 `acquireTx` 也会失败，因此单看 `Exhausted` 不足以判断可重试。

### 3.3 正常关闭与强制终止

| 触发 | 状态转换 | 必须保留的资源 |
|---|---|---|
| `CLIENT_CLOSE_AFTER_REPLY` | 停止接收新业务 → 解除 Redis 回调 → `drain` → 观察发送完成 → 退役 | 桥接对象、未完成 TX、设备及资源引用；Redis `client` 可先释放 |
| 对端正常结束 | 交付已接收数据 → 报告 EOF → 排空本地发送/退役 | 未交付 RX、未完成 TX、关闭截止时间 |
| 超时或设备错误 | 中止业务回调 → `Core::close` → 安全退役或隔离 | 设备仍可能访问的内存；业务错误不等于 DMA 已停止 |

`Core::close` 会立即失败待发操作，不能直接用于正常“回复后关闭”。发送内容移入 SDK 后仍应计入 Redis 输出限制；使用现有 `bufferedBytes/retainedWriteBytes` 加桥接队列字节，明确避免重复计数。全局 TX 配额不足时，需要等待者队列或有界重试；`releaseFd()` 主要通知 RX lease 归还，不是所有连接 TX 容量释放的通用通知。

## 4. 修改量：按源码单元、接口组和状态转换计量

以下是可审阅的补丁拆分方案，**文件数表示所选实现组织下的修改单元，不是已完成 diff，也不是不可变的最小文件数**。同一文件在多个阶段出现时不重复求和；未实现前不推算代码行数。

### 4.1 复制适配与完整连接语义

| 单元 | 具体文件/位置 | 修改量及职责 | 是否要求改 Core/native |
|---|---|---|---|
| 内部 C/C++ 桥 | 拟新增 `deps/urmalab_bridge/urmalab_bridge.h/.cc`、`urmalab_control.h/.cc` | **4 个新文件；6 组接口**：创建/建链、读写、进度/事件、计量、关闭/退役、线程/进程生命周期；服务端和客户端共享 | 不要求更改字节流算法；fork 策略另见第 7 节 |
| 服务端连接类型 | 拟新增 `src/urma_sdk.c`；修改 `src/connection.h/.c` | **1 新 + 2 原生文件**；实现 `ConnectionType`，注册类型；普通 fd 只承担控制握手，不伪装 URMA 数据可读写 | 否 |
| 启动、配置、构建 | `src/server.h/.c`、`src/config.c`、`src/Makefile`、`redis.conf` | **5 原生文件**；配置/listener、资源启动与停止、独立 C++ 编译/链接、进程生命周期钩子 | 否；完整 fork 支持可能增加库侧生命周期接口 |
| 输出预算 | `src/networking.c:5275` `getClientOutputBufferMemoryUsage` | **1 原生文件**；计入传输仍持有的输出；读取和 RESP 解析逻辑先保持原样 | 否 |
| IO 线程移交 | `ConnectionType.unbind_event_loop/rebind_event_loop`；原生 `iothread.c:334/776` 调用链 | **2 个已有钩子的适配实现，1 组状态迁移**；位于新增连接类型和桥；不预设重写 `ae.c/iothread.c` | `bindOwner` 可复用；移交同步由适配层完成 |
| 客户端共用入口 | `src/cli_common.h/.c`、`src/redis-cli.c`、`src/redis-benchmark.c` | **4 原生文件**；显式 URMA 选择、连接/重连、真实事件源、短写后恢复 | 否 |
| hiredis | `deps/hiredis/hiredis.h/.c`、`async.c`、`Makefile`；拟增 `urma.h/.c`、`adapters/urma_ae.h` | **4 原生 + 3 新文件**；连接工厂、读写函数表、重连、同步/异步事件桥；复用原 RESP reader | 否 |
| 测试连接入口 | `tests/support/redis.tcl`；拟新增 Tcl channel 实现及构建入口 | **1 原生入口 + 1 个测试扩展模块**；支持阻塞、fileevent、raw IO、reconnect。模块实际文件数由实现确定 | 否；逐类直接 socket 用例见[69章](69-sdk-functional-stability-test-plan.md) |

该组织下，服务端连接与预算涉及 **8 个现有文件 + 1 个新文件**，另有服务端/客户端共享的 **4 个桥接文件**；客户端涉及 **8 个现有文件 + 3 个新文件**。测试迁移单列，不把所有原生用例都计为“必须修改”。复制适配不要求修改普通 GET/SET 命令、`robj`、SDS 分配器或 RESP parser。

### 4.2 原生函数审阅位置

| 固定对象位置 | 应保留的原生行为 |
|---|---|
| `src/connection.h:47` `ConnectionType` | 有 `write/writev/read`，**无 `readv` 槽**；有 pending-data、IO 线程移交和同步 IO 钩子 |
| `src/connection.c:61` `connTypeInitialize` | 注册连接类型；不能仅添加一份未注册函数表 |
| `src/server.c:3249` `initListeners`；`networking.c:1666` `acceptCommonHandler` | 准入检查与异步 accept；回调可关闭连接，须保留 refs/close-scheduled 规则 |
| `networking.c:3893` `readQueryFromClient`；`:2599` `_writevToClient` | 有序输入、iov 前缀短写、`sentlen` 与回复队列推进、事件写预算 |
| `server.c:1947` `beforeSleep` | pending 输入、AOF flush、回复与 IO 线程派发的既有顺序；`appendfsync always` 不可提前回复 |
| `iothread.c:334` `assignClientToIOThread`；`:776` `processClientsFromMainThread` | 客户端实际移交 IO 线程，不能把多线程支持简化为并发调用同一个 Core |
| `redis-benchmark.c:625` `createClient`；`:555` `writeHandler` | 原生直连 hiredis，并按 `context->fd` 安装事件；容量不足时必须让出事件循环，避免同线程无法处理 CQ |
| `cli_common.c:125` `cliWriteConn`；`hiredis.c:764/808/1001` | 追加/回滚输出、重连、建链、缓冲写；保留各层返回值语义 |
| `server.c:7497` `redisFork`；`:7645` `dismissMemoryInChild` | 子进程不能进入继承自父进程的 C++ 锁、退役线程或设备销毁路径 |

地址、protected-mode 和 ACL 使用控制面真实对端信息；URMA token 不等于身份认证。同步读写只允许在明确的阻塞调用上下文内等待并推进连接，不得在服务端事件回调中嵌套等待。

## 5. 事件循环与线程移交

Core 提供设备进度；Redis 决定业务回调时机。CQ、RX lease 释放、异步设备错误和本地重试是不同进度来源，见[67章](67-connection-pooling-and-event-loop.md)。

```cpp
// 设计伪代码：每次执行受完成数量与时间预算限制。
void on_transport_turn(EventSource source) {
  consume_matching_notification(source);  // CQ 通知按 SDK wait/ack；不直接 read(JFCE fd)
  core.progress(completion_budget);
  update_buffered_readable_and_writable();
  queue_callbacks_for_redis_phase();
  if (has_local_pending_work()) schedule_next_turn();
  else prepare_wait_with_poll_arm_poll();
}

void transfer_to(EventLoop& destination) {
  old_loop.disable_callbacks_and_watchers();
  old_loop.cancel_timer_and_retry();
  wait_until_old_owner_has_exited();        // 使用原生移交同步；不在热路径自旋等锁
  destination.enqueue(connection, generation, pending_work, absolute_deadline);
  // 新线程取得独占访问后：core.bindOwner(); 安装事件；继续处理 pending_work。
}
```

| 约束 | 检查点 |
|---|---|
| 一连接一个执行线程 | `bindOwner` 只赋线程标识，不是锁；两个线程不得同时 `write/progress` |
| 保留尚未处理工作 | 移交携带 RX、待写、绝对截止时间和连接代际；旧 fd 回调通过代际检查失效 |
| 遵守 Redis 执行阶段 | `CLIENT_IO_READ_ENABLED/WRITE_ENABLED`、pending-data 钩子、`CONN_FLAG_WRITE_BARRIER` 与 AOF flush 顺序 |
| 不递归执行业务循环 | Core 回调仅更新桥状态并排队；业务 handler 在指定 Redis 阶段执行 |
| 不依赖未来偶然 CQE | 未提交操作、无 TX 配额和延迟关闭均有明确后续调度；关闭时取消重试 |

单 IO 线程是首个实现检查点；原生多 IO 线程属于同一适配工作的后续状态覆盖，不是库架构不支持 Redis 的证据。

## 6. 零拷贝：哪些只改应用，哪些必须改库

RPC临时序列化缓冲与数据库长期业务对象采用同一注册/访问接口、不同分配与所有权策略。
独立region、业务对象持有、接收目标发布及连接关闭后的寿命见
[70 公共注册内存模型](70-shared-registered-memory-model.md)。当前TX/RX槽位接口不能直接代表所有业务内存。

```mermaid
flowchart TD
    A{应用操作方向} -->|发送| B{能否直接生成在 Core TX 中}
    B -->|发送且可以| C[应用改回复构造或编码器：acquireTx 后原位编码]
    C --> D[现有 Core.write 提交：无需外部源接口]
    B -->|发送且对象已在别处| E{只需兼容收发还是要求直接提交对象}
    E -->|兼容收发| F[现有 writeCopy：接入可完成，保留复制计量]
    E -->|直接提交对象| G[扩展库的注册源与引用接口；应用提供对象持有与释放]
    A -->|接收| H{接收后是否直接成为长期数据库对象}
    H -->|否| I[现有 RX lease；复制或借用到业务处理结束]
    H -->|是| J[独立对象目标池与目标引用接口；扩展 READ 目标及控制描述]
    J --> K[应用解析完成后接管对象；DMA 完成前禁止移动或释放]
```

图中的分支是接口选择，不表示本次已经实现所有路径。

| 增量 | 库侧修改单元 | Redis 侧修改单元 | 必须新增的约束/验证 |
|---|---|---|---|
| 注册输出 | 可以复用 `acquireTx/Lease/write`；桥增加 reserve/commit | `networking.c` 回复构造与 `_writevToClient`，hiredis 输出管理 | 普通调用返回后输入可修改；注册输出提交后不可修改；小回复不逐次注册 |
| GET 外部注册源 | `Core.h/.cpp`：源引用、完成归还、描述符准入；`NativeProvider`：源段/权限解析；注册池：独立 region 生命周期 | `networking.c` 引用回复/iov 展开，`object.c:643` `decrRefCount`，SDS/对象分配模块 | 删除、覆盖、过期不提前释放设备仍使用的页；对象引用归合法 Redis 线程操作 |
| SET 最终目标 | 公共目标 lease/READ 接口；控制描述和协议协商；目标段访问验证 | `readQueryFromClient`/RESP bulk 解析、argv/value 接管及对象池 | 目标独立于循环 RX 窗口；READ 期间不 grow/trim/move；语法错误、NX/XX 失败、断连均完成引用释放 |
| 注册对象与 fork | 注册区生命周期和 fork 约束；见第 7 节 | 数据库对象更新、快照、碎片整理与子进程内存操作 | CPU 写时复制与设备 DMA 不破坏快照；统计额外驻留、复制和暂停 |

外部源接口至少包含：

```cpp
// 拟议能力；名称不是当前 SDK API。
struct RegisteredSource {
  RegionRef region;       // context/domain、epoch、generation、权限
  size_t offset, length;
  SourcePin lifetime;     // 设备使用期间不可移动/修改；错误后按安全退役条件释放
};

submit_sources(span<RegisteredSource> sources, Completion callback);
// 先预留有限描述符，再准入；超过容量可重试，已不确定提交不能重放。
```

当前 Part 数量以本连接 TX 槽位数为上限。引入外部源后，这个上界不再成立，必须增加显式描述符配额；不能恢复 `maxWrites × maxParts` 内存矩阵。依据：[描述符容量审查](validation/20261027-y-transport-review.md)。

长期数据库值不能直接占住循环 RX 窗口：否则 key 数量和寿命决定接收信用耗尽。SET 最终目标应来自独立对象池；若选择接收缓冲区借给数据库，则必须新增补充接收目标与信用机制。现有 READ 的 offer/ACK 可供设计参考，但不是已交付的任意最终对象接口；控制信息应随建链或业务控制描述传递，避免额外地址查询往返。

旧 Redis 的[SET 时序](../../../redis/docs/urma/reference/set-read.md)和[性能基线](../../../redis/docs/urma/performance/baseline.md)仅支持原实现的经验：prepared 输入、布局、阈值、硬件及负载不能直接套用于新 SDK。复制适配是验证连接语义的阶段；注册输出和对象零拷贝仍是明确开发项。

## 7. fork、持久化与内存约束

fork 支持分两类，不能用“增加 PID 检查”统一解决：

| 内存类型 | 子进程需求 | 实现方向 | 未完成时的功能边界 |
|---|---|---|---|
| 传输专用注册区；数据库仍用普通堆 | 子进程不需要继承传输操作 | 独立映射；核验 provider 的 fork/继承行为；父恢复、子失效；必要时对整页独立映射使用 `MADV_DONTFORK` | 不宣称支持后台 fork；显式校验自动 save、AOF rewrite、复制 fullsync 和模块触发 |
| 注册数据库对象页 | 子进程需要一致的数据库快照 | 选定设备支持的注册/COW 约束，或冻结旧页、更新分配新页、分离可变元数据 | 不宣称全功能注册数据库零拷贝；普通复制路径的持久化支持独立验收 |

```text
fork 前：禁止旧快照数据页上的新 DMA 写 -> 等待已有写安全完成 -> 固定快照 epoch
父进程：新值写入新 epoch；旧页只读发送；更新元数据不修改冻结 payload 页
子进程：只读数据库快照；不调用继承的 Core/provider/退役服务
回收：数据库引用 == 0 && 子进程快照引用 == 0 && DMA pin == 0 && 设备允许回收
```

上述 epoch 方案是设计选项，不是当前能力。CPU 写时复制可能改变虚拟地址对应物理页；DMA 写不能假设遵守 CPU 写保护。必须按实际 provider 验证注册、页固定和 fork 语义。`dismissMemoryInChild`、对象编码转换、主动碎片整理及模块修改注册对象的路径均属于后续覆盖范围。

普通 AOF 追加/flush 不等于后台 AOF rewrite。客户端 URMA 接入也不自动改造 replication、cluster bus 或 Sentinel；这些链路可保留原 TCP/TLS，并测试与 URMA 客户端共存。

## 8. 实施依赖与交付检查

| 阶段 | 可独立审阅的产物 | 退出条件 |
|---|---|---|
| 连接接入 | 内部桥 + `ConnectionType` + 直连 RESP 客户端 | PING/GET/SET、二进制、流水线、短写、关闭和错误实际通过 URMA；无需先发布公共 C ABI |
| 原生工程接入 | cli/benchmark/Tcl 入口、线程移交、输出预算、普通对象持久化 | 选定原生用例在真实 URMA 通道通过；功能与失败行为满足[69章](69-sdk-functional-stability-test-plan.md) |
| 公共驱动提取 | 将已被 Folly 与 Redis 共同验证的事件/寿命机制抽为模块 | 两套应用绑定均消费相同实现；应用不再复制 CQ/信用/退役算法 |
| 注册内存扩展 | 注册输出、外部源/目标接口、对象寿命与 fork 约束 | 对照证明复制范围、注册次数、内存占用及性能；保留未支持组合 |

每个补丁提交实际 `diff --stat`、新增/修改接口、状态迁移及对应测试名，作为修改量记录。原生用例选取与不足由[69章](69-sdk-functional-stability-test-plan.md)维护，本章不以重新编写一套测试替代原生场景审查。

[64章接入说明](64-urma-sdk-application-integration.md)、[67章事件与池化](67-connection-pooling-and-event-loop.md)、
[28章性能方法](28-app-on-urma-performance-method.md)分别承担构建、运行机制与测量方法；本章只界定原生 Redis 的适配修改。
