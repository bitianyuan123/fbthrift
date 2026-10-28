# 开发交接：性能证据、适配边界与验收范围

2026-10-28修订；源码审阅和设计，未修改运行时代码或新增实测。
选定AA制品按已知缺陷交付；“相比TCP不存在显著URMA附加瓶颈”的原严格目标未通过。
[性能原值与制品63](63-baseline-performance-and-document-map.md)；
[本次文档校验](validation/20261028-handoff-review.md)。

## 1. 术语、对象和证据

| 记号/术语 | 本文定义 |
|---|---|
| 事件线程 | 运行Folly `EventBase`事件循环、独占推进某连接的线程 |
| 工作线程方法 | `serializeCpu`：请求提交到CPU执行器，工作线程解码、执行业务、编码响应 |
| 事件线程方法 | `serializeEvb`：IDL标注`@cpp.ProcessInEbThreadUnsafe`，在事件线程执行上述处理 |
| C、K | 客户端全局在途请求上限、持久连接数；C/K不是每连接固定并发 |
| WR、CQE | Work Request，提交给设备的工作请求；Completion Queue Entry，完成队列中的条目 |
| lease | 带注册缓冲区所有权的对象；最后引用和设备访问结束共同约束复用时机 |
| AA、AB | 已归档实验轮次标识；AA是选定基线，AB是最后被拒绝的候选，不是协议版本 |
| 当前库 | `UrmaLab::core/native` 0.3.0、C++ ABI3；不依赖Folly或Redis |

方法声明见[TransportLab.thrift](../../thrift/benchmark/transport_lab/TransportLab.thrift)，
线程行为见[服务端实现](../../thrift/benchmark/transport_lab/server.cpp)。

| 对象 | 已确认事实 | 交接约束 |
|---|---|---|
| 选定性能制品 | AA二进制和原始结果已固定 | 重建当前源码产生新制品，不覆盖AA结果 |
| 最近安装状态 | 最后观测仍为AB二进制 | 选择AA不等于已回退部署；运行前核对实际文件哈希 |
| 库可复用性 | Core/native可由其他应用调用 | Redis需要应用绑定；不存在“必须先有公共C ABI才可接入”的限制 |
| 产品验证 | fbthrift已有指定双机结果，库有软件测试 | 第二应用及独立库硬件验收尚未执行 |

## 2. 请求执行与时延观测

实线为当前线程同步调用，虚线为异步交付或队列投递；设备完成与业务请求完成是不同事件。
图只保留决定线程交接和等待的步骤；具体函数见[流程26](26-current-flow-and-load-model.md)。

```mermaid
sequenceDiagram
    participant C as 客户端事件线程
    participant U as URMA数据传输
    participant S as 服务端事件线程
    participant W as 服务端工作线程
    C->>C: 记录请求开始；编码至注册TX缓冲区
    C->>U: Core.write提交；返回后处理其他事件
    U-->>S: 接收完成；progress交付字节
    S->>S: Rocket解析，记录readEnd
    alt 工作线程方法 serializeCpu
        S-->>W: 请求进入执行队列
        W->>W: processBegin：解码、业务、编码
        W-->>S: replyReady：投递响应
    else 事件线程方法 serializeEvb
        S->>S: processBegin：解码、业务、编码
        S->>S: replyReady：同步处理响应
    end
    S->>S: processEnd → writeBegin：响应入WriteBatcher
    Note over S: 当前调用栈返回后，flush才获得执行机会
    S->>U: writeSubmitted：writeChain入口，然后提交
    par 发送完成观察
        U-->>S: 完成及寿命条件满足；观察writeEnd
    and 客户端响应处理
        U-->>C: 接收响应；解码、校验，记录RTT终点
        C->>C: 后续事件循环补发新请求
    end
```

`writeSubmitted`是传输入口时间戳，不是设备接收WR的时间戳；两机时钟不能直接相减。

```cpp
// 同端、同请求、同一个有效采样总体；这些相邻区间可以相加。
queue_and_dispatch = processBegin - readEnd;
decode_execute_encode = replyReady - processBegin;
reply_handoff = processEnd - replyReady;
write_enqueue = writeBegin - processEnd;
flush_schedule = writeSubmitted - writeBegin;
transport_to_observed_completion = writeEnd - writeSubmitted;
// 最后一段含post、排队、轮询间隔、回调及寿命等待，不是纯网络时延。
// 各段P99不能相加；独立采样总体不能拼接为同一请求。
```

```text
AA：请求/响应各64 B；work = 0；C = 64；K = 4。
client：1个事件线程；server：1个事件线程，配置3个工作线程。
QPS = 业务窗口成功请求数 / 业务窗口时长。
CPU/RPC = 客户端近似业务窗口CPU时间 / 对应成功请求数。
RTT = 请求完成时刻 - 请求开始时刻；补发间隙不计入上一请求RTT。
稳定且统计窗口和样本口径一致时，平均在途数约等于QPS × 平均RTT。
实际在途数可因补发间隙低于C；不同重复的中位数不能精确检验该等式。
```

## 3. 性能结论和待验证假设

AA数值相对同轮TCP；AB阶段数来自另一制品，不能填入AA的RTT分解。

| 观测对象 | 结果 | 结论 |
|---|---|---|
| AA工作线程方法 | QPS +8.31%；平均RTT −11.53%；客户端CPU/RPC +57.55% | 吞吐改善，单位CPU成本仍有显著差距 |
| AA事件线程方法 | QPS −22.81%；平均RTT +17.76%；客户端CPU/RPC +19.39% | 传输/调度附加成本尚未收敛 |
| AA描述符分配 | 同容量、同注册区，每端RSS约减少256MiB | 已消除每操作最大描述符矩阵的重复预留 |
| AB派发预算16→1 | flush调度56.544→37.947µs；传输入口至完成观察19.713→29.989µs | 改变调度与聚集，不能归因于纯网络时间变化 |
| AB端到端尾延迟 | P99 +22.37%，超过事先固定的+5%上限 | 不采用；局部均值改善不能替代端到端验收 |

| 下一假设 | 源码和观测点 | 对照及判定 |
|---|---|---|
| 用户态额外CPU来自协议推进、缓冲管理或调度 | `UrmaAsyncTransport::drive`、`Core::progress/pumpSend`、provider post/poll、Rocket flush | 同制品/线程/负载TCP和URMA对照；control、阶段采样、调用栈采样分开 |
| flush更早执行改变提交聚集和尾延迟 | `SharedPollTimer::dispatchDue`、`flushWrites`、WR/post、Part/write、完成观察 | 同时看QPS、CPU/RPC、P99和实际批量；不重复采用已失败的预算1 |
| 短连接成本可由资源预备或连接复用降低 | prepare、hello、import/bind、RX预投、借用、首RPC、回收 | 冷建链/预备资源命中/已连接会话命中分别测量，保留补建和空闲成本 |
| 大包受对象物化或编码写入限制 | codec、注册输出、SEND/WRITE/READ、对象寿命 | 固定字节校验与对象类型，分别测复制量、CPU和端到端时延 |

拟新增观测使用有界预分配记录，不在热路径逐请求打印：

```cpp
trace(write_id, enqueue_time, transport_enter_time);
trace(batch_id, write_ranges, post_enter_time, post_return_time);
trace(completion_group, observed_time, callback_time);
// write与RPC、WR与CQE均非固定1:1。保留关联、样本数、溢出和插桩扰动。
```

没有设备时间戳，`post_return→observed`不能拆成设备执行、网络、排队与轮询等待。
独立库真实双机基准应与RPC基准分开；原语峰值不能作为RPC无瓶颈证明。

## 4. 短连接与事件循环：设计判定

| 机制 | 命中时省去 | 命中时仍执行 | 状态 |
|---|---|---|---|
| 注册内存/设备上下文池 | 重复分配、触页、注册、部分设备初始化 | 连接队列及对端相关操作 | 已有，可选配置 |
| `PreparedCorePool` | 未绑定Core/设备队列的现场创建 | hello、导入/绑定、RX预投、适配器构造 | 已有，可选配置 |
| 同对端已连接会话复用 | 新传输握手、导入/绑定、接收预投 | 准入、借用等待、应用会话状态检查 | Rocket长连接已有复用；通用借还池为设计 |
| 事件循环驱动URMA | 按完成和本地工作推进，不把通知当业务数据 | 有界poll、通知消费/ACK、arm复查、继续调度 | Folly绑定已有；公共驱动未提取 |

```cpp
// 设计：免建链只针对命中分支，不隐去系统补池成本。
if (auto s = pool.tryAcquire(peer, protocol, credentials, owner)) {
  use_existing_connection(s); // 不调用create/connect/import/bind
} else {
  enqueue_bounded_waiter_or_reject();
  request_background_connect(); // 不在事件线程同步建链
}
```

`epoll`可管理通知描述符、定时器及其他socket；`Core::eventFd()`返回JFCE通知描述符，
不是普通eventfd。可读通知不保证一个完整RPC可读，`EPOLLOUT`不代表TX容量或远端信用。
状态机、时序与API职责见[67章](67-connection-pooling-and-event-loop.md)。

## 5. Redis接入：架构、实现和应用绑定

**现有Core/native可用于原生Redis的有序字节流适配；需要编写绑定，没有发现连接架构阻断。**
“适配未实现”不等于“不具备接入条件”。目标不同，修改边界也不同：

| 目标 | 判定 | 修改位置 |
|---|---|---|
| C应用调用C++库 | 语言边界适配 | 应用内`extern "C"`桥即可；稳定公共C ABI是独立产品化选择 |
| Redis读写、背压、关闭 | 应用语义适配 | `ConnectionType`、ae驱动、客户端、缓冲区持有和返回值映射 |
| 多应用复用事件推进机制 | 公共实现尚未提取 | 从Folly绑定提取驱动；应用也可先直接调用Core完成绑定 |
| 普通回复复制到注册TX | 已有传输能力可使用 | 有界队列、正确短写和异步排空；需要设备验收 |
| 任意数据库对象直接作为发送源 | 当前公共接口受限 | Core只接受本Core TX lease；需外部注册源和持有/释放接口 |
| 直接接收到最终数据库对象 | 数据布局与寿命设计扩展 | 目标分配、长度校验、提交/回滚；不能长期占用连接RX窗口 |
| IO线程迁移、持久化fork | 跨层生命周期实现 | 串行移交、事件源重挂、子进程句柄规则、注册页与快照一致性 |

[68章](68-native-redis-sdk-migration.md)按文件、接口、状态迁移和测试场景列修改量，不估人周或未实施代码行数。
原生Redis以固定tag的git对象为依据；修改版只作经验参照，不作为新SDK接入结果。

## 6. 从原生测试选择工程验收集合

原生测试名、断言、负载和构建入口见[69章](69-sdk-functional-stability-test-plan.md)。
选择规则如下：保留业务断言，修改传输创建和必要的故障注入。

```mermaid
flowchart TD
    A[读取原生断言和连接创建代码] --> B{是否访问传输层}
    B -->|否| C[原样运行编解码或业务单元测试]
    B -->|是| D{是否断言TCP或内核socket行为}
    D -->|否| E[参数化连接和事件驱动，保留业务断言]
    D -->|是| F[保留TCP专项；另建URMA等价状态测试]
    E --> G[确认正文经过URMA，执行TCP和URMA对照]
    G --> H{覆盖资源耗尽和设备寿命吗}
    H -->|否| I[增加SDK或真实设备用例]
    H -->|是| J[按声明范围形成验收结论]
    I --> J
    C --> J
    F --> J
```

| 验收维度 | 原生用例的价值 | 仍需补充 |
|---|---|---|
| 功能 | RPC/RESP语义、超时、取消、事务、流控等断言 | URMA传输夹具、迟到完成、注册区与对象寿命 |
| 性能 | 已有发压模型、协议负载和序列化基准 | 同资源/到达模型、CPU/RPC、双端阶段和传输计数；序列化基准不覆盖网络 |
| 稳定性 | 重连、并发、慢消费者、复制/持久化等场景 | 有限资源持续循环、设备错误、不确定提交、回收与隔离上限 |

TransportLab是本工程新增工具，不归入fbthrift原生用例；Redis现有URMA专项同理。
原生测试中的TCP连接辅助代码需要适配，原样通过不能证明URMA路径通过。

## 7. 交付与剩余问题

独立库的模块及交付要求见[32.7](32-independent-urma-sdk.md#rpc-database-delivery)，
内存接口见[70章](70-shared-registered-memory-model.md)，验收见[69.7.2](69-sdk-functional-stability-test-plan.md#72-独立库的内存合同同一传输实现覆盖三种使用方式)。
临时编码缓冲、跨连接长期业务源、未发布最终目标应复用同一注册与传输实现；
公共库不决定数据库对象的更新、快照或事务。仅提取当前连接TX/RX池不能完成这一目标。

| 工作 | 应交付的修改 | 可核验结果 |
|---|---|---|
| 应用绑定 | C/C++桥、Redis连接类型、ae、客户端和测试连接 | 原生断言通过，正文确实走URMA |
| 公共驱动提取 | 推进、定时/继续执行、通知与关闭接口；Folly回接 | 两个事件循环共享同一Core，不复制协议实现 |
| 外部对象零拷贝 | context/注册与分配器解耦、每SGE注册引用、外部源/最终目标、有界配额与安全归还 | 临时输出、长期源、目标发布三个消费者；正确性、复制量、资源寿命、性能及fork分别有证据 |
| 独立SDK验收 | 软件用例、真实双机、故障和持续负载 | 原始结果、资源趋势及排除范围 |
| 认证与隔离 | 控制面身份、授权及设备访问范围 | 软件窗口校验不能替代硬件隔离或加密认证 |
| 版本与部署 | 源码、依赖、ABI/wire组合、二进制哈希 | 区分选定基线、当前源码和实际安装 |

构建与手工采样见[65章](65-developer-performance-manual.md)，独立产物与真实API见
[64章](64-urma-sdk-application-integration.md)。测试机文件不能外传时，保留打印完整性和缺项说明；
终端热点摘要不能恢复未保存的原始采样文件。
