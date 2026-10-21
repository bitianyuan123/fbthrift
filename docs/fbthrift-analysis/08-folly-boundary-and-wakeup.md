# fbthrift 与 Folly 的职责边界及唤醒机制

对 C++ cpp2 的性能分析和 URMA 使能，Folly 应当作为核心分析对象。它提供线程执行器，也提供事件循环、异步传输、缓冲、Future／协程与同步原语。fbthrift 定义 RPC 如何处理，Folly 承接其中大量运行机制；二者通常在同一个服务进程、同一条调用栈中运行，没有天然的进程通信边界。

本章沿用 fbthrift `ed498f3ec3500706322fe761a69513d72a8e9a70`，新增核对本地官方 Folly `ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad`。fbthrift 记录的依赖提交为 `c517b06a4bfc8ff1fdb0b27557ed0cba560ef3e3`；本次关注的 executors、io/async、synchronization 和 IOBuf 文件在这两个 Folly 提交间无差异。源码对应关系不代替运行制品的依赖清单。

## 1 职责与调用关系

Folly 是通用 C++ 基础库，可以被 fbthrift 之外的系统使用。其官方介绍将它定位为一组以效率为目标的基础组件，而线程池只是其中一部分。[Folly 项目说明](https://github.com/facebook/folly/blob/main/README.md)

| 责任 | fbthrift 负责的内容 | 使用的 Folly 机制 | 性能问题 |
| --- | --- | --- | --- |
| RPC 定义与协议 | IDL、生成代码、Processor、Binary／Compact、Rocket 帧和流状态 | IOBuf、IOBufQueue、Cursor 等基础类型 | 编解码、对象构造、缓冲增长、复制与链遍历 |
| 请求调度 | 准入、RequestPile、ConcurrencyController、ResourcePool、legacy ThreadManager | Executor、CPUThreadPoolExecutor、队列、信号量 | 排队、许可、任务包装、唤醒、工作线程供给 |
| 连接 I/O | Channel、Rocket connection、parser、批量发送与回压 | IOThreadPoolExecutor、EventBase、AsyncTransport、AsyncSocket | 事件循环占用、通知、读写批量、发送积压 |
| 异步业务与回复 | handler 完成合同、请求上下文、回复派发、取消与超时策略 | Future／SemiFuture、coro、Executor、RequestContext、timer | continuation 执行位置、挂起保留状态、超时后的清理 |
| 内存生命周期 | 请求、帧、流元素的保留与释放条件 | IOBuf 所有权、共享引用、定制释放与 allocator | 活跃容量、切片保留整块、跨线程释放、NUMA |
| OS 接口与等待 | 选择线程及调用方式、配置资源预算 | 同步原语、事件后端、socket 封装 | futex、eventfd／pipe、事件等待、syscall 与内核调度 |

```mermaid
flowchart TB
    A["业务与生成 Client / Handler"] --> B["fbthrift<br/>协议、Rocket、Processor、准入和资源池"]
    B --> C["Folly 执行机制<br/>Executor、Future、coro、同步原语"]
    B --> D["Folly I/O 机制<br/>EventBase、AsyncTransport、AsyncSocket"]
    B --> E["Folly 缓冲机制<br/>IOBuf、IOBufQueue、所有权"]
    C --> O["OS 线程、调度与内存"]
    D --> T["现有 TCP / TLS 路径"]
    D -. "通过 AsyncTransport 扩展" .-> U["拟议 URMA transport<br/>CQ、注册池、信用与退役"]
    E --> T
    E --> U
```

这是职责图，不表示请求必须顺序经过每个方框。普通 CPU 方法在资源池执行路径解码；EVB 方法可以在 I/O 线程执行。I/O 线程同样执行解析、分配和回调等 CPU 工作；“CPU 线程”与“I/O 线程”描述工作组织方式，不是两类不同的硬件线程。

本地证据：服务端创建 [Folly I/O executor](../../thrift/lib/cpp2/server/ThriftServer.cpp#L2433)，资源池创建 [CPU executor](../../thrift/lib/cpp2/server/ThriftServer.cpp#L1367)，Rocket Client 接收 [AsyncTransport](../../thrift/lib/cpp2/async/RocketClientChannel.h#L53)，Binary 协议直接操作 [IOBuf](../../thrift/lib/cpp2/protocol/BinaryProtocol-inl.h#L230)。

## 2 CPU 线程与 futex

“CPU worker 在空闲时可能通过 futex 等待／唤醒”是合理的概括，但不能据此给每个任务记一次 futex 成本。

当前 fbthrift 的 [makeExecutorQueue](../../thrift/lib/cpp2/server/ThriftServer.cpp#L1171) 可以选择 striped 队列，否则调用 Folly 的默认优先级队列工厂。所查 Folly 的默认工厂根据 flag 选择 `ThrottledLifoSem` 或 `LifoSem`；flag 的源码默认值为 true，即默认采用前者。[默认选择](/root/redis_dev/folly/folly/executors/CPUThreadPoolExecutor.cpp:38)

典型机制链为：

```text
fbthrift controller 发布任务
  → Folly executor 队列
  → LifoSem / ThrottledLifoSem 的资源计数与 waiter 管理
  → SaturatingSemaphore
  → 需要阻塞或唤醒等待者时进入 Linux futex 路径
```

任务排队、用户态同步、内核唤醒、OS 调度是不同的阶段。worker 已在处理队列、已有可消费许可、等待在用户态就被满足时，不必按任务次数进入内核。已唤醒的线程还可能等待 CPU；有 runnable 延迟也不意味着 futex 本身很慢。源码可沿 [优先队列](/root/redis_dev/folly/folly/executors/task_queue/PriorityUnboundedBlockingQueue.h:52)、[LifoSem 默认 handoff](/root/redis_dev/folly/folly/synchronization/LifoSem.h:39)、[ThrottledLifoSem waiter](/root/redis_dev/folly/folly/synchronization/ThrottledLifoSem.h:154)、[SaturatingSemaphore 阻塞／唤醒](/root/redis_dev/folly/folly/synchronization/SaturatingSemaphore.h:261) 和 [Linux futex](/root/redis_dev/folly/folly/detail/Futex.cpp:61) 复核。

`ThrottledLifoSem` 的唤醒链与节奏控制需要进入低负载、突发和尾延迟分析，但这里的默认 `wakeUpInterval` 为零，不能由类名推断每个任务默认增加一个固定休眠。[工厂参数默认值](/root/redis_dev/folly/folly/executors/CPUThreadPoolExecutor.h:93)、[非零间隔的休眠分支](/root/redis_dev/folly/folly/synchronization/ThrottledLifoSem.h:265)

legacy `ThreadManager` 是 fbthrift 自己的实现，它使用 Folly 的 `LifoSem`，不能与 `CPUThreadPoolExecutor` 混为一类；BoostKit direct-func 补丁就作用于前者。[ThreadManager 信号量](../../thrift/lib/cpp/concurrency/ThreadManager.cpp#L411)、[等待边界](../../thrift/lib/cpp/concurrency/ThreadManager.cpp#L944)

Folly 的线程池管理 OS 线程，不会自动把 handler 中任意阻塞调用转成可挂起的逻辑任务。Future／coro 的真实异步等待能够让出执行线程；普通同步阻塞仍会占用 worker。

## 3 I/O 线程与 eventfd

`IOThreadPoolExecutor` 管理运行 EventBase 的线程。EventBase 同时处理 socket 等 I/O 就绪、定时器、循环回调和其他线程投递的工作；其线程归属规则见 [EventBase](/root/redis_dev/folly/folly/io/async/EventBase.h:117)。

Linux 上，跨线程投递可以通过通知队列写 eventfd 来唤醒事件循环，缺少支持或特定创建错误时回退 pipe。[通知 fd 的选择](/root/redis_dev/folly/folly/io/async/EventBaseAtomicNotificationQueue-inl.h:24) **eventfd 是软件工作通知的载体，不承载 RPC payload，也不代表所有网络接收都靠应用写 eventfd 唤醒。** 普通网络读就绪由 socket／事件后端推进；超时、软件通知和设备完成也应分别归因。

当前 fbthrift 的回复队列直接使用 [EventBaseAtomicNotificationQueue](../../thrift/lib/cpp2/server/IOWorkerContext.h#L34)，而不是所有回复都重新经过 I/O 线程池的通用 `add`。若已经在连接所属 EventBase，回复还有 [直接处理分支](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L213)。

通知队列依据是否需要唤醒消费端决定写通知，多个任务可共用一次通知。[putMessage 条件](/root/redis_dev/folly/folly/io/async/EventBaseAtomicNotificationQueue-inl.h:138)、[armed 状态判定](/root/redis_dev/folly/folly/io/async/AtomicNotificationQueue-inl.h:103) 另一方面，同线程的 `runInEventBaseThread` 使用 `runInLoop` 排入循环回调，仍可能稍后执行；它不等于立即调用。名字不同的 `runImmediatelyOrRunInEventBaseThread` 才具有同线程立即调用分支。[两类 API](/root/redis_dev/folly/folly/io/async/EventBase.cpp:975)

futex 与 eventfd 也不能按线程角色做排他分类。例如跨线程同步调用 `runInEventBaseThreadAndWait` 时，调用方使用 Baton 等待目标 EventBase 完成；目标 EventBase 的通知和调用方的等待是两条不同机制。该 API 明确禁止在目标正在运行的 EventBase 内等待自己。[同步等待合同](/root/redis_dev/folly/folly/io/async/EventBase.cpp:1024)

```mermaid
sequenceDiagram
    participant I as 连接 EventBase
    participant Q as CPU executor 与同步原语
    participant W as CPU worker
    participant R as 回复通知队列
    I->>Q: 发布任务
    alt worker 正在运行或用户态等待已满足
        Q-->>W: 取到任务，不必进入 futex
    else worker 已阻塞且需要唤醒
        Q-->>W: futex 唤醒，随后等待 OS 调度
    end
    W->>W: 解码、handler、编码
    W->>R: 发布回复
    alt 消费端需要通知
        R-->>I: eventfd 或 pipe 通知事件循环
    else 已有通知或消费端处于活跃状态
        Note over R,I: 回复可合并消费，不逐条写通知
    end
    I->>R: 消费回复批次
    I->>I: Rocket 组帧与 transport 写出
```

图示普通 CPU 方法的交接机制，不覆盖所有内联、协程或自定义 executor 分支。应分别统计任务数、通知数、futex 操作数和上下文切换数，不能把它们设成相等。

## 4 Folly 应纳入哪些性能分析

沿请求关键路径向下分析用到的 Folly 组件即可，不需要审计整个通用库。

| 分析范围 | 必须区分的阶段与资源 | 与 OS 测量的连接 |
| --- | --- | --- |
| CPU executor 与同步原语 | RequestPile 停留、executor task 等待、用户态 waiter 管理、内核阻塞、线程 runnable 等待 | 按 TID 的 CPU 栈、futex／sched 事件、worker 数、动态扩缩容、唤醒批量 |
| EventBase 与通知队列 | 发布回复、是否发通知、loop 处理通知、消费回复、批量限制 | eventfd／pipe 调用率、loop lag、I/O TID CPU、通知到消费时间 |
| AsyncSocket／AsyncTransport | 写提交、部分写、不可写等待、回调；TLS 与实际事件后端 | syscall／字节、socket buffer、TCP／IRQ、发送积压 |
| IOBuf 与 allocator | 对象及数据区分配、共享、coalesce、复制、最终释放 | alloc/free、copy bytes、唯一 backing allocation、RSS、NUMA、引用计数争用 |
| Future／coro／Executor | 结果何时就绪、continuation 被投到哪里、何时开始、是否内联 | 应用 span 与 task ID；避免把逻辑等待误算成某线程的 off-CPU |
| 上下文、timer 与销毁 | RequestContext 传递、定时回调、取消后残留与回到 owner 的释放 | 尾延迟、超时风暴、活跃内存与清理线程成本 |

Future 的执行位置受 executor 绑定影响，不能仅由 `.thenValue` 或“异步 API”推导，见 [Folly Futures 文档](/root/redis_dev/folly/folly/docs/Futures.md:149)。IOBuf 的原子共享引用也不使数据内容自动不可变，见 [IOBuf 同步合同](/root/redis_dev/folly/folly/io/IOBuf.h:188)。

归因时保留互斥边界。例如一次序列化 span 包含 Folly buffer 分配、复制与引用操作；要么报告它的 inclusive 总成本，要么展开子成本后保留 exclusive 余额，不能把两者再相加。RequestPile 停留可能已包含 executor 与调度等待，仍按 [OS 计量模型](07-os-load-and-measurement.md) 去重。

## 5 URMA 使能的主要接口正处于 Folly 边界

推荐方案是独立实现满足 Folly `AsyncTransport` 合同的传输库，并在 fbthrift 增加连接创建、服务端接入和必要的能力桥。**纳入 Folly 分析，并不意味着首版必须修改 Folly 线程池或整体 fork Folly。**

| 适配对象 | 需要证明的事情 | 推荐改动位置 |
| --- | --- | --- |
| AsyncTransport | 有序字节流、分片／合并、一次写回调、错误前缀、关闭与重入 | 独立 URMA transport |
| EventBase | CQ 通知接入、drain／rearm 竞态、有界处理、不阻塞 owner、回调线程归属 | adapter 的完成服务，使用现有事件扩展点 |
| IOBuf 与注册池 | 私有暂存、movable read、引用／内容稳定、DMA 寿命、跨线程释放 | adapter pool／lease；按需使用 parser 的分配扩展点 |
| fbthrift 接入与回压 | plaintext 接入依赖、buffered bytes、write timeout、stream 暂停恢复 | fbthrift 局部工厂、入口与能力桥 |
| CPU executor／资源池 | transport 改变后 handler、排队和异步语义保持正确 | 首版复用；实测发现热点后再独立调优 |
| 安全层与依赖 | 控制面认证不等于数据加密；库版本、ABI 与实际 transport 可核对 | 构建清单与部署装配 |

在 owner EventBase 消费 CQ 时，可减少专用 CQ worker 到 EventBase 的一次交接，但需要控制每轮完成处理预算。专用 CQ worker 可以分担工作，也增加软件队列、通知、缓存迁移和调度。两者都必须测完成发现、空轮询、EventBase 公平性和双端总 CPU；换掉 TCP 不会自动消除这些成本。

内存侧尤其需要 Folly 合同：普通 IOBuf 引用能保活底层对象，不能单独证明 DMA 已停止或发送源不会被修改。首版采用 adapter 私有注册暂存块，使写错误回调后调用方可以安全复用原输入；显式不可变注册源另设租约。接口依据见 [写回调](/root/redis_dev/folly/folly/io/async/AsyncTransport.h:309) 与 [closeNow](/root/redis_dev/folly/folly/io/async/AsyncTransport.h:461)，完整设计见 [URMA 方案](06-urma-transport-design.md)。

## 6 版本与下一阶段范围

当前应将研究边界固定为：业务与生成代码、fbthrift RPC 层、实际使用的 Folly 运行机制、allocator／事件后端／安全依赖，以及 OS 和 URMA provider。其他 Folly 容器和工具仅在请求热路径出现时展开。

[fbthrift CMake](../../CMakeLists.txt#L148) 先寻找已安装 Folly，找不到才按 [依赖 revision](../../build/deps/github_hashes/facebook/folly-rev.txt#L1) 获取。因此同名日期标签、源码目录存在或引用文件一致，都不足以证明服务二进制实际链接了哪份库。应保存构建日志、库／二进制 hash、编译参数、静态／动态链接方式、executor 队列及事件后端配置。Folly 官方也明确不保证提交之间的 ABI 兼容。[ABI 说明](/root/redis_dev/folly/README.md:76)

BoostKit `dev_iouring` 的旧基线 Folly 是另一套分析对象，不能仅由分支名认定当前 EventBase 使用 io_uring，也不能将其 TLS 内存池当成官方 Folly 的默认能力。此前缺少官方 Folly 源码的证据边界，现已由本章的本地固定快照补充；实际构建、探针采集和目标硬件性能结论仍需对应制品验证。
