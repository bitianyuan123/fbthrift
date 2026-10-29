# 公共注册内存模型：RPC序列化缓冲与数据库业务对象

当前机制与接入边界见[72独立机制](72-independent-mechanisms.md)：通用Core/native、Folly驱动及Prepared资源已迁到独立库。本章的流程/历史性能证据保留；此前标为待提取的能力以72章和公开头为准，不作为新制品硬件结果。

**当前实现入口：[71独立库接入](71-installed-library-integration.md)。C公共运行时和Redis安装库接入已实现，原C++Core仍保持原接口；本文有关统一domain/任意外部region的内容是设计，不是新增已交付能力。软件回归与真实设备验收分开记录。**

2026-10-28；源码依据为当前Core/native与原生Redis 8.10.2。本文是接口设计，尚未实现新API或运行设备实验。
核对范围见[设计审阅记录](validation/20261028-registered-memory-review.md)。

**公共组件应管理“内存的设备可访问性与传输引用”，不能要求所有业务数据先进入连接TX池。**
内存注册是地址范围相对于设备上下文的属性；注册不会改变对象所有权，也不会自动使数据不可变。

## 1. 两类使用方式与零拷贝边界

| 维度 | RPC序列化输出 | 数据库业务值 |
|---|---|---|
| 数据产生 | 编码器将对象写入最终发送缓冲 | SET、加载、更新在业务分配器中产生对象 |
| 存续时间 | 通常到发送完成或请求处理结束 | 跨请求、跨连接，可能长期存续 |
| 发送 | 持有注册IOBuf至设备不再读取 | 持有业务对象的只读引用至设备不再读取 |
| 接收 | 注册RX可借用给解码器；普通string仍需物化 | 接收到最终对象，校验后发布给数据库；不得无限占用固定RX信用 |
| 修改/移动 | 提交后发送缓冲不可写 | 更新、过期、删除、碎片整理、fork必须遵守对象引用约束 |
| 连接关闭 | 请求缓冲仍可能被设备或用户持有 | 不得销毁仍属于数据库的对象或共享注册区 |

“RPC临时、数据库长期”是常见模式，不是库的类型边界：RPC也可发送长期缓存对象，数据库也有临时协议头。
数据库无需把索引、锁、所有元数据都放入注册区；首先纳入的是需要直接收发的payload及必要的协议输出。

```text
RPC：业务对象 --序列化写入--> 注册输出 --设备读取--> 对端
     消除“普通输出缓冲 → 注册TX”的额外搬运；序列化写入仍存在。

数据库GET：注册业务value --设备读取--> 对端
          协议头/尾与value分散提交；不先合并成连续发送副本。

数据库SET：对端注册payload --设备写入--> 未发布的业务对象
          完成 + 长度/协议校验 + 命令条件满足 → 发布为数据库值。
```

IOBuf只提供缓冲链与引用管理；它的底层内存必须已注册、适用于当前设备上下文且寿命正确，才可直接提交。
持有对象引用只防释放还不够：传输读取期间必须保证地址稳定和内容不变。

## 2. 当前库的具体限制

| 源码 | 当前合同 | 支持长期业务对象所需变化 |
|---|---|---|
| [Core.h](../../thrift/transport/urmalab/Core.h) `Lease` | 包含连接Resources、slot、TX/RX标记；没有公开业务对象引用接口 | 新增独立注册区域、字节范围和对象持有接口；保留现有Lease兼容路径 |
| [Core.cpp](https://gitcode.com/m0_55516326/urmalib/blob/main/Core.cpp) `writeInput` | 仅接受本Core、非RX的TX lease | 源引用不再必须来自当前连接；显式保留操作和描述符配额 |
| [ProcessMemoryPool.h](../../thrift/transport/urmalab/ProcessMemoryPool.h) | TX槽及连接RX/control窗口的分配器 | 不把它直接改称数据库分配器；增加可选长期对象arena或接入应用arena |
| [NativeProvider.h](../../thrift/transport/urmalab/NativeProvider.h) `NativeProcessPool` | 共享context/注册服务绑定固定ProcessMemoryPool布局 | 提取设备上下文与注册服务，使同context可管理不同应用arena |
| [NativeProvider.cpp](https://gitcode.com/m0_55516326/urmalib/blob/main/NativeProvider.cpp) `postBatch` | 校验地址属于arena，每个本地SGE使用同一`segment_` | 每个范围携带适用的注册引用；校验context、权限、边界、代际与设备SGE上限 |
| Core READ与Native远端访问 | READ目的为RX槽；offer/远端偏移属于既有连接窗口协议 | 增加独立目标与授权范围；多区域描述需要协议协商 |

判断：普通字节流接入是应用适配工作；**任意业务对象零拷贝需要扩展当前公共内存接口及实现**。
仅导出`register(void*, size)`不能解决对象更新、最后引用、远端访问或错误退役问题。

## 3. 分离四个对象

| 对象（拟议名称） | 职责 | 不应承担 |
|---|---|---|
| `MemoryOwner` | 持有底层存储；保证分配、释放、页和地址稳定规则 | 连接建链、RPC或数据库事务语义 |
| `RegisteredRegion` | 记录地址范围在指定设备context/权限域下的注册；持有MemoryOwner | 自动拥有每个业务对象、自动冻结对象 |
| `RegisteredSlice` | 区域内有界范围；关联region代际 | 单凭裸指针推断注册有效或允许远端访问 |
| `TransferHold` | 一次操作持有region和对象；设备仍可能访问时禁止释放或复用 | 把业务超时当作DMA已停止 |

注册区域独立于连接。相同字节范围在不同context或权限下可能需要不同注册，不能把进程地址相同视为可复用条件。
业务引用、快照引用和传输引用是不同的寿命约束；由应用决定对象何时失去业务可达性。
接收信用独立计量：它是允许继续接收的容量，不是数据库对象的引用计数。
将接收块移交业务对象后，必须由其他可用块补充接收容量，不能原地重投仍属业务的数据。

```cpp
// 拟议接口，非当前SDK声明。小对象/请求描述符在启动时有界预留。
struct RegisteredSlice {
  RegionRef region;                 // 含context、访问权限、generation及存储保活
  size_t offset, length;             // 先offset <= size，再length <= size-offset，避免溢出
};
struct SendSource {
  RegisteredSlice bytes;
  ReadPin object;                    // 应用保证地址稳定、内容不变
};
struct ReceiveTarget {
  RegisteredSlice bytes;
  WriteReservation object;           // 独占写入，尚未发布为业务可读对象
};
struct TransferCallbacks {
  ResultCallback on_result;          // 恰好一次；错误可早于设备安全
  ReleaseCallback on_safe_release;   // 设备安全后，在约定线程归还引用；恰好一次
};

// 冷路径：失败不允许发布为可用注册区域。
RegionRef register_region(MemoryOwner&, DeviceContext&, Access);

// 热路径：只接受准备完成的区域；不现场注册，不隐式复制。
SubmitResult send(Connection&, SourceBatch&&, TransferCallbacks);
SubmitResult read(Connection&, RemoteSource, ReceiveTarget&&, TransferCallbacks);
SubmitResult write(Connection&, SourceBatch&&, RemoteTarget, TransferCallbacks);
```

`ReadPin`、`WriteReservation`是应用与库之间的合同，不要求业务采用某个C++智能指针。
C接口可使用不透明句柄、上下文和释放回调；非线程安全的对象引用由适配层投递到合法应用线程处理。

拟议所有权规则：提交函数始终消费传入引用；`SourceBatch`为有界、可移动的源集合，不现场分配。
`SubmitResult`只报告准入；两个回调都可能同步发生，调用前必须建立记录并保活调用对象。

| 准入/设备结果 | `on_result` | `on_safe_release` |
|---|---|---|
| 未准入，未对本次输入发起设备访问 | 拒绝结果，恰好一次 | 立即或在合法线程归还本次引用，不允许调用者再次释放同一引用 |
| 已准入，确定完成 | 完成结果，恰好一次；接收另标明data_ready | 设备与相关远端访问结束后归还 |
| 已准入，但业务取消/提交不确定 | 错误结果，恰好一次；不得重放 | 延后至安全证明；无法证明时保持隔离，不伪造释放完成 |

`on_safe_release`表示库执行引用归还的独立阶段；结果回调不得代替它释放传输持有。
应用自己的其他对象引用仍按应用规则管理。接收目标的存储由TransferHold独立持有，不随结果回调对象析构而失效。

| 分配策略 | 使用方式 | 适用点 |
|---|---|---|
| 库提供预注册arena与二次分配 | 应用从arena构造IOBuf或业务value | RPC编码输出、可改造的数据库value分配器 |
| 应用提供arena，库负责注册 | 应用保留对象布局、分配器、NUMA和快照策略 | 已有成熟业务内存管理的应用 |
| 临时注册任意普通堆对象 | API可选择支持，但不进入要求稳定时延的热路径 | 明确的冷迁移工具；不作为零拷贝默认策略 |

两种主要策略都映射为同一`RegisteredRegion/RegisteredSlice`，传输层不判断“这是RPC还是数据库”。
注册粒度通常为arena/区段，分配粒度为对象或size class；不按每次GET/SET注册，也不按每条连接复制业务池。
业务arena按进程、NUMA或设备/权限域管理；连接只持有操作引用、队列、接收承诺及需要的远端导入信息。
连接数增加会增加这些连接资源，不应将同一数据库payload的存储预算乘以连接数。

## 4. 从注册到对象回收

图中的“登记设备访问”必须早于可能触发同步完成回调的提交调用。

```mermaid
flowchart TD
    A[冷路径：分配或接入业务arena] --> B[触页、注册、校验设备与权限]
    B -->|成功| C[发布可用区域；对象从中二次分配]
    B -->|失败| X[不发布；按部分初始化状态回收]
    C --> D[应用持有对象；地址和区域注册独立于连接]
    D --> E{区域允许新操作且有描述符额度?}
    E -->|否| R[拒绝新提交；已有业务对象仍由应用持有]
    E -->|是| P[取得只读pin或独占接收目标]
    P --> F[预留描述符并登记传输引用，再提交]
    F --> G{本次设备访问及相关远端使用已安全结束?}
    G -->|否或结果不确定| H[保留对象和区域；失败可报告，内存不可复用]
    H -->|取得设备安全证明| G
    G -->|是| I[释放该次传输引用；在合法线程归还对象引用]
    I --> J{业务、快照和其他传输仍引用对象?}
    J -->|是| D
    J -->|否| K[对象返回业务分配器；区域保持注册]
    K --> L{区域是否正在关闭?}
    L -->|否| C
    L -->|是，禁止新准入| M{所有对象及本地和远端访问均结束?}
    M -->|否| N[保持注册；等待剩余引用与远端静默]
    N -->|状态变化| M
    M -->|是| O[冷路径注销；成功后释放底层存储]
```

可复用条件用集合条件表达，不以一个连接引用计数代替全部寿命：

```text
recycle(object) ⇔ 业务引用为0 ∧ 快照引用为0 ∧ 所有设备访问已结束
                 ∧ 对该对象的远端访问授权已归还/撤销或已证明不再使用
                 ∧ 对象析构/归还在允许的线程执行

unregister(region) ⇔ 区域停止新准入 ∧ 区域内存储不再供业务对象使用
                    ∧ 本地未完成操作为0 ∧ 远端访问已静默/撤销
                    ∧ provider允许注销

free(storage) ⇔ 所有相关context下注册已安全注销 ∧ MemoryOwner无剩余使用者
```

这是“整个arena退出”方案；若业务要求仅注销仍使用中的arena，需另设受控转换，禁止继续URMA提交。
软件代际可拒绝旧描述符，不能撤销已发给远端的硬件访问权限；注销、远端静默和安全复用仍需实际协议/provider证明。

| 传输方式 | 源引用何时可结束 | 目的对象何时可发布 |
|---|---|---|
| SEND | 本地完成覆盖全部相关WR；不确定失败时待安全退役 | 接收完成并满足可见性规则，字节完整、协议验证完成 |
| WRITE | 本地写完成满足provider合同；若之后授权远端READ则另持引用 | 远端完成通知/提交协议证明写入完成；不能仅凭发送了通知 |
| READ | 源端收到读取完成确认且相关本地操作完成 | 读端观察READ完成，并验证字节和业务条件 |

原生选择性CQE的前缀覆盖仍需保留；一个CQE不固定对应一个业务对象。
业务回调可以因超时先结束，`TransferHold`继续保活至设备安全；释放回调恰好一次。
接口必须分别定义`on_result`（操作结果，失败时可提前通知）和`on_safe_release`（归还对象引用）。
接收成功通知还须明确`data_ready`条件；错误通知不允许应用读取尚被设备写入的目标。

## 5. RPC与数据库如何使用同一接口

### 5.1 RPC序列化输出

```cpp
// 设计伪代码；编码写入不是要消除的中转拷贝。
auto output = transient_arena.reserve(max_encoded_size);
serializer.encode(request, output.mutable_bytes());
auto source = output.seal_readonly(actual_encoded_size);
send(connection, SourceBatch{std::move(source)}, rpc_callbacks);
// IOBuf包装相同底层范围，最终释放回到arena；不能保留可写别名继续修改。
```

RPC接收可将注册RX包成IOBuf借用；若反序列化成普通string，仍有对象分配/复制。
需要长期持有输入时使用独立对象容量或可脱离的接收分配，不能无限扣住固定接收窗口。

### 5.2 数据库GET：业务对象直接作为发送源

```cpp
// 应用线程：先取得不可变对象引用；GET不把value搬进连接TX槽。
auto value = database.pin_value(key);
auto header = transient_arena.encode_resp_bulk_header(value.size());
auto trailer = transient_arena.encode_crlf();
send(connection,
     SourceBatch{header.seal(), value.registered_source(), trailer.seal()},
     get_callbacks);
// on_result可早报业务错误；on_safe_release阶段才归还value的传输引用。
```

SG（scatter-gather，分散聚集）将协议头、value和尾部映射为有序SGE或多条WR；不要求合并复制。
同一value可被多连接并发读取，但每次操作独立持有引用，并各自消耗有界描述符和设备队列额度。

原生Redis 8.10.2已经有引用回复和iov展开：
`networking.c::addReplyBulkWithFlag/_writevToClient/processSentDataInEncodedBuffer`。
原生`connWritev`返回已接管前缀后可释放回复引用；URMA桥必须在返回前取得自己的对象持有，不能直接借裸iov至DMA结束。
固定源码与迁移位置见[68章](68-native-redis-sdk-migration.md)。

| 原生函数 | 可复用机制 | URMA仍需补充 |
|---|---|---|
| `db.c::dbUnshareStringValueByLink` | 多引用时修改前复制 | 审计全部原位修改、模块路径；传输持有必须参与该约束 |
| `defrag.c`对象整理路径 | 跳过多引用对象 | 不得移动仍被设备访问的地址；不能仅判断某个连接是否关闭 |
| IO延迟释放路径 | 在合法线程归还对象 | Redis普通引用计数不是跨线程原子传输引用 |

```text
GET在途 + SET覆盖/删除/过期：移除旧业务引用，不释放仍被传输持有的旧值。
GET在途 + 原位修改：采用不可变版本/写时复制，或延迟修改；仅防free不足以保证内容一致。
碎片整理：有传输引用时禁止移动，或创建新版本；旧地址保持到设备访问结束。
```

### 5.3 数据库SET：直接进入最终对象

最终目标模式需要应用提前知道payload长度、布局、接管和失败语义。**普通字节流连接接口无法从任意RESP分片中自动推导这些信息。**
可使用以下两种方案；均不是当前已完成接口。

原生`networking.c`在一个大bulk恰好独占querybuf时已有SDS接管分支，其他情况会复制；
`object.c::kvobjSet`对独占RAW值可转移payload，对共享值则复制。
适配需要贯通“接收目标→参数对象→数据库值”，而不是仅替换一次`connRead`。

| 方案 | 数据路径 | 应用修改与边界 |
|---|---|---|
| 对象目标预留＋READ/WRITE | 解析元数据后分配未发布的最终value；设备直接写入；验证后接管 | 大块控制描述、对象分配和提交/回滚；两端需支持对应协议 |
| 可脱离的接收块＋对象接管 | 接收块本来来自业务可持有arena；解析后把payload块移交数据库，补充接收容量 | 对象布局须容纳分段、头/尾和对齐；普通连续SDS不能无条件接管任意碎片 |

```cpp
// 设计伪代码：使用独立业务对象池，不占固定连接RX窗口存放长期key。
auto pending = database.reserve_unpublished_value(metadata.value_length);
auto target = pending.registered_target();
callbacks.on_result = [pending = std::move(pending)] (TransferResult r) mutable {
  // 投递到数据库合法执行阶段；保持原同连接pipeline及事务顺序。
  if (r.data_ready && validate_payload(pending) && command_can_commit_now())
    database.publish(std::move(pending));
  else
    pending.mark_aborted(); // 仅撤销业务发布；TransferHold仍保活实际目标存储
};
callbacks.on_safe_release = release_transfer_reference_on_application_thread;
read(connection, metadata.source, std::move(target), std::move(callbacks));
```

NX/XX、内存上限、超时和断连均可能导致不发布；命令失败不授权提前释放DMA目的地址。
不得让同连接后续GET越过尚未完成的SET执行；NX/XX在实际提交阶段按原语义判断，不能以建目标时的旧判断替代。
该设计消除payload中转，不消除RESP元数据解析、命令检查或业务存储编码。

## 6. 注册、远端描述和热路径约束

| 阶段 | 处理 | 必须保留的限制 |
|---|---|---|
| 启动/后台扩容 | 分配、触页、注册、校验，构造有界索引与描述符池 | 新区段未准备完成前不加入可用分配器 |
| 连接建立 | 绑定允许的区域、对端身份和访问模式；需要时交换/导入段描述 | SEND本地源注册通常不要求远端导入源段；READ源/WRITE目标需远端访问授权 |
| 稳态 | 借对象/缓冲、取已有注册引用、范围检查、SGE组装、批量提交 | 不做同步注册、缺页预热、无限扩容、隐式staging copy |
| 新区段生效 | 后台完成本地准备及所需对端导入，再发布可用状态 | 本地已注册不代表所有现有对端已导入；严格热路径不能现场import补救 |
| 对象与region退出 | 停止新准入，等待设备/远端安全与对象引用，然后冷态注销 | pool epoch不能替代权限撤销和远端静默 |

控制描述随建链或已有业务控制帧携带，避免“查询地址→回复地址→发送”的额外查询往返。
READ自身的offer/完成确认仍存在；不能把必需的完成协议写成零通信成本。
READ源描述可随请求携带，目标由接收方本地选择；WRITE目标必须已经预留并授权。
未知目标不能同时满足“无需预授权”和“无需协商”；已有回复/控制帧可以承载确认，安全依据不能省略。
段描述按arena复用，不按key交换/导入；连接只导入所用模式和权限实际需要的段。
新增region的后台注册与对端导入准备成本仍需记录，不能把它隐藏为稳态“零注册”。
当协议原本不支持最终对象目的地时，应明确协议变化和消息序列，不能宣称仅替换连接即可透明达到此路径。

权限按设备上下文、应用和信任域划分；只暴露必要的READ/WRITE范围。
共享大段上的软件offset/length检查不等于硬件逐对象隔离。库不得因为GET需要本地发送，就自动授予对端对全部数据库内存的写权限。

容量按并集计算，避免重复计费：

```text
注册虚拟覆盖字节 = 所有已注册地址区间的并集大小
实际锁定/驻留页 = 按provider与OS实测；对齐、别名映射和共享页使其不等于虚拟覆盖
注册句柄/设备成本 = 另计；同页重复注册不能忽略，不能重复计为独立物理内存
占用对象字节 = 业务、快照、传输仍持有对象的并集大小
额外保留字节 = 已失去业务引用但因传输/快照尚未回收的字节
接收承诺 = 已授权远端写入或已投递接收的容量，不能与可自由分配对象重复承诺
```

## 7. 公共组件修改清单与验收

[32.7独立交付设计](32-independent-urma-sdk.md#rpc-database-delivery)将本章合同落实到模块、修改文件组和产物；
[69.7.2验收集合](69-sdk-functional-stability-test-plan.md#72-独立库的内存合同同一传输实现覆盖三种使用方式)逐项区分已有测试与待新增断言。
临时编码缓冲和长期业务对象是共同设计约束，不能把后者仅留给应用复制适配来满足“通用库”目标。

| 修改单元 | 必须交付的能力 | 对应测试 |
|---|---|---|
| Region注册层 | 应用存储接入、context/权限/代际、冷态注销、区域关闭 | 同内存多context、不兼容权限、失效代际、注销失败 |
| 内存分配层 | 可选临时缓冲池/长期对象arena，应用分配器接点 | 小对象二次分配、容量耗尽、碎片、后台扩容未完成 |
| Core输入与描述符 | 外部源、目标引用、准入配额、同步回调/失败语义 | 跨连接同对象、多源不同region、部分提交、取消不早释放 |
| Provider提交 | 每SGE的注册引用、范围/设备能力校验 | 单/多region、权限错误、设备错误、SGE上限 |
| READ/WRITE控制协议 | 区域与对象范围描述、远端导入、目标提交 | 旧描述、越界、迟到操作、对端失效；明确协议版本 |
| RPC/Redis绑定 | 编码输出、业务引用、对象发布及合法线程释放 | RPC IOBuf；Redis共享回复、覆盖/删除/过期、SET条件失败 |
| fork与运维 | provider支持条件、父子进程注册页、预算及观测 | RDB/AOF fork与DMA并发；不能仅靠PID判断证明安全 |

优先复用[69章](69-sdk-functional-stability-test-plan.md)的原生缓冲寿命与业务断言；增加上述设备访问断言。
性能分别报告注册调用数、复制字节、物理/注册句柄成本、额外保留字节、描述符占用、CPU/操作与端到端时延。
零拷贝减少payload搬运，不保证总成本总是更小；小消息保留显式复制对照，严格零拷贝配置不得静默复制兜底。

fork、快照、可变对象和模块写入属于应用策略与设备约束交界；库提供持有、注册与安全退役机制，不能代替数据库事务或快照设计。
当前仅有Core/native与连接缓冲池实现；本章新增对象及接口均为设计，不代表Redis或通用对象零拷贝已交付。
