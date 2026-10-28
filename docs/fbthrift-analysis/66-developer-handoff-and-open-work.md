# 开发交接：性能缺陷、独立库与后续应用工作

2026-10-28，Asia/Shanghai。本文接续已完成的首版交付，给后续开发者分配问题、实现和验证责任。
本轮为源码/证据审阅与设计交接，没有构建新运行制品或执行目标机负载。
AA仍按已知缺陷定版；以下新应用和独立库工作不倒置为首版未完成事项。
本次源码、命令与文档核对结果见[交接校验记录](validation/20261028-developer-handoff.json)。

## 1. 接手时先固定三件事

| 项目 | 当前事实 | 接手操作 |
|---|---|---|
| 性能参照 | [AA快照](baselines/fbthrift-urma-rpc-v1-known-defects.json)是选定制品；[最终清单](baselines/fbthrift-urma-rpc-v1-final.json)保存选择和SHA | 保留二进制、SDK身份、原始数据及明确缺陷，不用当前源码重建结果替换旧值 |
| 工作源码/部署 | 当前源码包括后续显式派发选项；最后观测安装仍是AB新制品，没有自动回滚 | 每次开发构建建立自己的manifest；运行前查实际SHA，不凭分支名确认身份 |
| 独立产物 | Linux C++20 Core/native SDK 0.3.0、ABI3可导出/安装；通用驱动、C ABI、原生Redis adapter未交付 | 先按[64章](64-urma-sdk-application-integration.md)运行现有软件consumer，再按本章安排真正的第二应用接入 |

历史结论及数字集中在[63章](63-baseline-performance-and-document-map.md)，
源码流程、线程和时间戳在[26章](26-current-flow-and-load-model.md)，
构建与手工profiler操作在[65章](65-developer-performance-manual.md)。
本次细化为三份专项：

- [67：短连接、会话池和事件循环](67-connection-pooling-and-event-loop.md)。
- [68：原生Redis迁移及工作量](68-native-redis-sdk-migration.md)。
- [69：原生用例、功能和稳定性测试](69-sdk-functional-stability-test-plan.md)。

## 2. 性能分析进行到了哪里

AA范围为64B请求/响应、work=0、闭环异步全局C64/K4；client 1 IO，server 1 IO和配置3 CPU，
URMA SEND/gather8、8µs spin、固定10µs共享timer、turn1，三重复。以下变化均相对该批TCP：

| 场景/问题 | 已有结果 | 还不能下的结论 |
|---|---|---|
| CPU方法 | QPS +8.31%，平均RTT −11.53%，client CPU/RPC +57.55% | 有吞吐收益不等于传输成本更低 |
| EVB方法 | QPS −22.81%，平均RTT +17.76%，client CPU/RPC +19.39% | 尚未关闭URMA引入的显著差距 |
| 描述符内存 | 保持原容量/注册arena，每端RSS约下降256MiB | 不等于连接窗口、页表、SDK队列和持久业务对象成本已消失 |
| 最后AB派发16→1 | 提交前均值56.544→37.947µs；提交后19.713→29.989µs；control P99 +22.37% | 候选命中了调度边界，但不满足原尾延迟约束，不能直接推荐预算1 |
| 缺页/CPU/网络 | client业务窗major fault为0；额外单位CPU主要在用户态 | 不能据进程平均CPU不满一核证明没有串行限制，也未证明设备/链路极限 |

最后一行与AB阶段证据均按各自制品和窗口解释，不用旧record百分比乘AA CPU。
server六个本地连续区间可按同请求样本相加；server阶段、client RTT、独立processor采样不可拼成完整逐RPC时间线。

主要问题已经由“URMA整体慢”缩小到：

```text
EventBase一次推进的工作量
  -> Rocket同步解析/EVB执行/编码
  -> 回复排队到flush的安排
  -> write链和WR的实际聚集程度
  -> native post/poll及完成观察
  -> 释放和回调，再由client补发
```

已有实现关闭了槽保留量扫描、部分反复扫描/临时scratch、无必要CQ watcher及元数据乘积预留等问题。
剩余CPU分账、提交后的等待/观察和尾部取舍尚未精确分离；不存在“已经证明无法优化”的结论。
短连接、长期尾部、同吞吐双端成本和大规模mesh属于当前制品覆盖不足，不与上述已观测缺陷混为一项。

## 3. 下一步性能工作：先验证机制，再改调度

这是交接建议，不是已执行实验或自动新增采集任务。开发者应固定新开发制品，逐项选取最小对照。

| 优先问题 | 具体观测/实现位置 | 下一次操作与停止条件 |
|---|---|---|
| EVB额外用户态CPU | `UrmaAsyncTransport::drive/writeChain`、`Core::progress/pumpSend`、Native post/poll、IOBuf/lease、Rocket parser/flush | 同制品TCP/URMA EVB C64/K4先做control，再分开app与低频record；先确认采样窗/线程/符号，热点未命中不进入对应优化 |
| 提交前与完成观察取舍 | `SharedPollTimer::dispatchDue`与`RocketServerConnection::flushWrites`；写/Part/WR/CQE计数 | 提议按待发送工作年龄和有界轮转检查公平性；避免简单无限缩小timer或重新采用预算1。必须同时观察聚集量、CPU/RPC及P99 |
| 同吞吐资源成本 | 两端自身窗口标记、线程CPU、已达到的业务QPS、丢弃/超时 | 在TCP与URMA均可持续承受的相同到达率独立对照；保留闭环极限吞吐结果。开环掉请求不能包装成成本下降 |
| 短连接 | prepare、控制连接、hello、import/bind、RX prepost、owner移交、首RPC、drain/retire | 按67章分冷/暖/预备/已连接池命中，不混入稳态RPC均值；建链优化须同时给资源容量和回收结果 |
| 大包和零拷贝推广 | codec/业务对象物化、注册输出、SEND分片与WRITE/READ完成合同 | 第二应用先证明字节/寿命正确，再比较显式copy路径和注册输出；直接copy减少不等于全应用零复制 |

代码入口：
[适配器](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、
[Core](../../thrift/transport/urmalab/Core.cpp)、
[Native](../../thrift/transport/urmalab/NativeProvider.cpp)、
[Rocket flush](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、
[客户端发压](../../thrift/benchmark/transport_lab/client.cpp)。

如需进一步拆分提交后区间，可增加以下**新观测设计**，它不是当前已经提供的测量：

```cpp
// 每端自身单调时钟；预分配有界记录，关闭采样的control独立运行。
trace(write_id, enqueue_time, transport_enter_time);
trace(batch_id, write_ids_or_ranges, post_enter_time, post_return_time);
trace(completion_group, first_observed_time, callback_time);
// 一个write可包含多个RPC，一个CQE可覆盖多个WR；记录关系而非假设1:1。
```

`post_return→first_observed`包含设备、队列和poll间隙；没有设备时间戳仍不能拆成纯DMA与纯软件等待。
同一线程对post/poll函数的wall计时也包含被抢占时间，需用on-CPU/调度证据辅助。
记录溢出、采样比例和插桩扰动必须进入结果，不能为了获得精确数值在每条RPC热路径无界写日志。

对新调度算法先在fake driver证明可取消、回调重入、flush/timer公平性和连接关闭，再进行设备对照。
有收益但P99或成本违反本次预定约束时保留失败，不把其他阶段的均值改善当作通过依据。
具体性能阈值由新的目标负载/服务要求在实验前确定，不悄悄修改AA原门槛。

## 4. 短连接池化的结论

**可行，但必须区分“未连接资源预热”和“复用已建立连接”。**

| 复用层 | 可避免的开销 | 仍保留的成本 |
|---|---|---|
| 注册内存/设备context池 | 重复申请、触页、注册和部分context初始化 | 新连接队列、窗口承诺及peer相关操作 |
| 现有PreparedCorePool | 池命中时拿到已准备但未绑定的Core/设备队列 | 控制连接/hello、peer import/bind、RX预投、适配器构造和首RPC |
| 提议的已连接会话池 | 同一peer、相同策略和owner下，命中可免新的传输握手/import/bind | 借用/准入、健康/代际检查、应用会话状态、可能的排队和首个逻辑操作 |
| 已有Rocket长连接复用 | 多个RPC共用已经建立的连接 | 每RPC编码/路由/流控，不等于每RPC创建物理连接 |

“池内免建链”应定义为第三行的**命中路径不调用建链API**，不是系统从此没有预热、补池和失效替换成本。
已关闭或已与peer绑定的Core没有通用连接reset/换peer rebind合同，不能把它直接放回未连接池；
这与停止旧owner后迁移事件线程是两个问题。
不同远端、认证/权限域、协议和NUMA策略不得混借。RPC multiplexing也不能直接套给有AUTH、SELECT、WATCH、事务或Pub/Sub状态的Redis会话。
完整状态机、miss策略、资源预算和测量边界见[67章](67-connection-pooling-and-event-loop.md)。

## 5. 事件循环与拆库的方向

不是删除所有epoll。数据处理应由owner事件循环驱动URMA CQ poll与协议推进；Linux epoll可继续管理
SDK通知FD、跨线程release/错误通知、timer及其他socket。不能将一次CQ通知映射为“一个RPC可读”，
也不能把CQ通知FD可写当作应用有TX槽、远端credit或设备队列空间。

当前Folly实现已经按这一方向包装Core，但公共驱动仍散布在`UrmaAsyncTransport`，尚未独立交付。
JFCE通知经SDK wait/ACK消费；它不是供应用直接read的普通eventfd。真实release/故障路由eventfd另有各自合同。
event策略的`poll → arm → poll`、有缓冲工作时自行续跑、Unposted重试、关闭取消与FD代际都是公共驱动应承担的责任。
brpc+UBSocket的现场反馈尚无具体日志/调用序列，不能据此断言与当前实现同因；[67章](67-connection-pooling-and-event-loop.md)给出可复用的审查项。

建议拆库顺序是：

```text
Core/native保持一份实现
  -> 提取有界ConnectionDriver + 事件/计时调度合同
  -> Folly绑定回接现有fbthrift，验证行为一致
  -> C ABI与原生Redis连接/ae绑定，先做显式copy兼容路径
  -> 再实现注册输出/外部source-pinning，保留copy对照
```

没有第二种事件循环及第二个真实应用通过同一份库，不能宣称已经证明通用。
Redis原生连接抽象提供接点，但线程迁移、短写和持久化语义会进入适配工作；
原生Redis、redis-cli/benchmark、测试harness是否实际走URMA须分别验证，不能只给server新增传输类型。
工作包、能力缺口和估算前提见[68章](68-native-redis-sdk-migration.md)。

## 6. 开发者应拿到的交付件

| 交付件 | 已有内容 | 后续独立发布需补齐 |
|---|---|---|
| 源码与构建 | `urmalab-source`、源码白名单、SOURCE/BUILD/manifest、CMake package、静态/共享库 | 独立维护分支或仓库、可重复版本策略、导出头/API审阅和依赖清单；不能维护两份修复不同步的Core |
| C++接口 | Core/native 0.3.0、ABI3、两个软件consumer | ConnectionDriver/LoopPort的真实实现、纯Folly绑定；新C++布局变更按ABI规则处理 |
| C接口及应用 | 目前无稳定C ABI，无原生Redis adapter | 版本化opaque handle/C错误语义、C消费者、Redis patch、实际URMA客户端、同负载TCP回退配置 |
| 测试 | Core fake、Native shim、fbthrift TransportLab及已有目标结果 | 真实独立Core双机harness、跨绑定集成、上游用例URMA fixture、长稳/故障/短链测试；详见69章 |
| 性能 | 固定AA与历史结果、app/perf/BPF/OS工具、手工指南 | 新库/新应用自己的结果身份、负载与资源范围；RPC成绩不是独立Core或Redis成绩 |
| 运行维护 | 容量、退役、隔离统计与部分错误信息 | 可运维的统计schema、pool/连接上限、故障诊断/安全升级、运行库和设备兼容清单 |

实际打包入口：[package.py](../../tools/urma-package/package.py)；已有包不包含Folly/Rocket adapter、vendor库、
Redis或本目录全部分析文档。交付开发团队时还应提供本仓库的源码/文档提交与可访问的证据位置。
测试环境文件无法外传的限制继续按[65.12](65-developer-performance-manual.md#12-结果读取与终端打印完整性)执行；
必须保存完整性/缺失标记，不能把只有Top热点的终端摘要当原始采样归档。

## 7. 其他未尽事宜及责任归属

这些是已有实现边界对应的开发事项，不是泛泛的上线清单。

| 事项 | 应由哪层处理 | 当前边界及后续证据 |
|---|---|---|
| 认证与内存访问隔离 | 应用控制面 + domain/provider | 当前hello没有加密认证；软件window检查不等于硬件租户隔离。不能把Redis ACL或Thrift身份配置当成传输已经认证 |
| fork/进程退出 | Native生命周期 + Redis绑定 | 设备context、后台线程与注册页在fork后的使用需明确限制/重建；RDB/AOF子进程与父进程数据面必须专项验证 |
| provider能力与故障 | Native + 真实设备测试 | 选择性CQE前缀覆盖、bond路径、错误/flush完成、SDK阻塞调用和失败退役边界不能由fake测试证明 |
| 流控和资源上限 | 公共库 + 应用 | TX、RX、描述符、应用积压、准备中/已连接/退役/隔离分别有界；大规模连接不能只看注册字节数 |
| 特性覆盖 | 应用adapter + 测试harness | TransportLab普通unary不等于stream/sink、交互、TLS或Redis replication/cluster已验收；按69章逐项声明 |
| 二进制兼容与升级 | SDK维护者 | C++ ABI3须匹配头/库与工具链；wire版本是另一维度。源代码能编译不代表跨版本端点可互通 |
| 原始性能数据/部署 | 性能与运维负责人 | 源码提交、选定AA、当前安装文件三者分开；终端证据不能恢复缺失perf.data，未知保留未知 |

建议由传输维护者负责Core/native/driver与故障寿命，应用维护者负责Folly或Redis绑定，
性能工程师负责同负载/同窗证据和收益判定，测试工程师负责69章覆盖与稳定性。
先交付一个可验证的原生Redis功能闭环，再扩展零拷贝与复杂应用场景；工作量不能只按新增连接类的代码行数估计。
