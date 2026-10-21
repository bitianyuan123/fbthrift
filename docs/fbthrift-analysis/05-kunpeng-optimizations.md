# BoostKit fbthrift 优化：真实改动、请求链位置与迁移判断

分析日期：2026-10-20（Asia/Shanghai）。本文延续 [组件内性能分析](02-internal-performance.md)，新增对全部本地分支、原始优化提交、交付补丁和外部 Folly 依赖的核查。本次没有构建、应用补丁或运行性能测试；下文的成本变化是代码机制判断，性能增益均需消融实验验证。

**核心判断：这组优化覆盖序列化、Header 接收、任务包装、worker 休眠交接、executor 获取及 IOBuf 分配，不是一个“网络加速补丁”。** 最值得继承的是按请求链消除重复边界检查、任务包装、频繁分配和共享同步的思路；适用性取决于实际协议、容器、executor 和负载。URMA 可以与多数优化叠加，但不会自动消除这些上层成本。

## 1. 版本事实与提交谱系

### 1.1 四种证据不能混用

| 对象 | 本次固定版本 | 用途与边界 |
|---|---|---|
| 本地补丁交付目录 `BoostKik_fbthrift` | `030f2d68f0ec6ca83938496ab78d88ce08c0cba1`，分支 `br_bk26_930` | 当前工作树主要是文档和交付 patch，不代表源代码消失；源代码仍在开发分支的 Git 对象中 |
| 实现开发分支 | `origin/dev_20221114` → `0c69690154ebf912ed173fabdcdf6d8d09072cf9` | 用 `git show/log/diff` 追溯优化首次引入、后续修复 |
| 性能观测开发分支 | `origin/dev_20221114_benchmark` → `147321268a329da56148a8afeade3d2bd79bd768` | 包含阶段耗时统计及额外压缩实验；不能假定已包含在交付 patch |
| 本次主报告分析的上游代码 | `fbthrift@ed498f3ec3500706322fe761a69513d72a8e9a70` | 2026 源码快照，与优化所基于的 `v2022.11.14.00` 不同 |

交付文件 [fbthrift_folly.patch](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:1) 包含 62 个 `diff --git` 条目，SHA-256 为 `d797722a101bf67f9769b42ae76154d6a8c56c3c7639735358beee5842842980`。文件名带 `folly` 并不等于其中含有 Folly 源码：它修改的是 fbthrift 与构建配套。Folly 需另取 [quick_start 指定的 `dev_iouring`](/root/redis_dev/BoostKik_fbthrift/docs/zh/quick_start.md:182)。本次补充核实该依赖，见第 7 节。

### 1.2 真正引入优化的提交

日期均为 Git 记录，不能视作提交已公开可用的独立证明。作者日期、提交日期、合并日期不一致时分别列出；README 的 6 月 30 日、9 月 30 日是发布标记，不能代替下面的实现历史。

| 改动 | 原始提交与日期 | 真正引入的位置、后续变化 |
|---|---|---|
| 导入基线 | `e85d03db`，2026-05-08 | 同步上游 `v2022.11.14.00`；因此“2022”是基线年代，优化开发记录主要在 2026 年 |
| Binary 批量整数读写 | [`6f1abbb8`](https://gitcode.com/boostkit/fbthrift/commit/6f1abbb8faeedfa0d1df797a64424fd82d8466ef)，2026-05-09 | `BinaryProtocol-inl.h/.h` 与 `protocol_methods.h`；首次提交已经同时含批量写和批量读，不应仅据 README 写成“只优化编码” |
| Compact 批量接口与生成路径接入 | [`e47f95db`](https://gitcode.com/boostkit/fbthrift/commit/e47f95db7104449f224fcc1e2a25b2ceb68e0e56)，2026-05-09 | `CompactProtocol*`、`Cpp2Ops-inl.h`、`op/detail/Encode.h` 及 CMake；后者也接入 Binary 批量读取 |
| SVE2 Varint 内核 | [`54155e41`](https://gitcode.com/boostkit/fbthrift/commit/54155e414e58eb3ac68a86c79c32783d5f26fe18)，2026-05-09 | 新增 `CompactProtocolSve.cpp` 和 dispatch 头；与 Compact API 接入是两个提交 |
| 阶段耗时观测 | [`01a80545`](https://gitcode.com/boostkit/fbthrift/commit/01a80545d1b4e0a76124d006c7f63e33ba0a4b7e)，2026-05-27；2026-06-08 合并 | benchmark 分支的序列化、反序列化、压缩、解压统计；见第 8 节 |
| ThreadManager direct-func | [`0c5106f4`](https://gitcode.com/boostkit/fbthrift/commit/0c5106f4cfc04fb646a5a440c5db5ac072db8307)，作者日期 2026-08-03；2026-09-03 合并 `a79a6808` | `ThreadManager.cpp` 的 Task、addFunc 和多个提交入口；`5559fd86` 于 8 月 17 日补专项测试 |
| Header 自适应读缓冲 | [`072f3cfe`](https://gitcode.com/boostkit/fbthrift/commit/072f3cfec21ddc01716b059352f47d1fd33b929e)，作者日期 2026-08-19，提交日期 2026-09-03；同日合并 `aecbd4e7` | `THeader`→Header/Duplex channel→`FramingHandler`；原始提交已经保留 `strict=true` 固定缓冲行为 |
| 去除部分锁 | [`14c6be1e`](https://gitcode.com/boostkit/fbthrift/commit/14c6be1e57fafca208ee3d770506470e9c4bca89)，作者日期 2026-08-20，提交日期 2026-09-03；同日合并 `4144ca6c` | ThreadManager 空队列休眠路径的两处 mutex 和 BaseThriftServer 四个 getter 的 mutex |
| 正确性及资源约束修复 | [`01b55d76`](https://gitcode.com/boostkit/fbthrift/commit/01b55d76b6a920d8a827bbc3bc0dd4a44cf6263c)，2026-09-10；2026-09-22 合并 | Header 均值/倍率溢出、资源预算；SVE 每线程 VL 检查；executor 参数校验和生命周期约束等 |
| 更新交付 patch | `f5acb8b6`/`737d77e1`，2026-08-26；`4e30b183`，2026-09-15 | 文件聚合/更新日期，不是其中所有优化的首次实现日期；最后一个提交标题虽是 docs，实际同时更新了 2358 行 patch 差异 |

提交与文件哈希核查记录保存在 [本篇证据清单](05-evidence.json)。以上链接供按 commit 复核，分析依据是本地 Git 对象及实际 diff，不是网页标题或搜索摘要。

## 2. 放到请求生命周期里看

图中 B/C/H/D/L/P 为本文的优化编号。解码可能在 I/O 或 CPU worker，取决于生成处理路径、配置与版本；图示采用常见 CPU worker 执行路径，不能当作所有方法的固定时序。

```mermaid
flowchart LR
  A["客户端参数"] --> B["请求编码 B / C"]
  B --> C["封帧与发送<br/>IOBuf 分配 P"]
  C --> N["socket / 网络"]
  N --> H["服务端 EventBase<br/>Header 接收 H / IOBuf P"]
  H --> L["查 executor L2<br/>准入与派发"]
  L --> D["ThreadManager 入队 D<br/>Task 包装"]
  D --> W["worker 取任务<br/>空队列睡眠与唤醒 L1"]
  W --> R["参数解码 B<br/>业务 handler"]
  R --> S["响应编码 B / C<br/>IOBuf P"]
  S --> Q["CPU 到 I/O 回复队列"]
  Q --> T["EventBase 封帧发送<br/>IOBuf P"]
  T --> NN["socket / 网络"]
  NN --> U["客户端接收 H<br/>响应解码 B"]
```

| 编号 | 优化改变的 IPO | 线程位置 | 直接目标 | 不直接改变的成本 |
|---|---|---|---|---|
| B | 连续 i16/i32/i64 列表 ⇄ Binary wire bytes | 发起编码/解码的线程 | 每元素 cursor/append/边界检查、字节序转换吞吐 | 业务计算、内核网络、线程交接 |
| C | 连续 i32/i64 列表 → Zigzag Varint bytes | 请求编码或响应编码线程 | 分支、移位、编码循环及缓冲检查 | Compact 解码、字符串与非连续容器 |
| H | 完整帧长度与历史均值 → 后续读缓冲设置 | Header 两端 EventBase | 大帧分段读、buffer 增长及潜在 recv 次数 | Rocket parser、TCP 协议、队列调度 |
| D | `folly::Func` → 直接存储的 Task | 提交者 → ThreadManager worker | FunctionRunner 对象与 shared_ptr 包装 | Task 本身、捕获对象、队列、信号量、业务异步状态 |
| L1/L2 | 空队列状态/稳定 executor 指针 → 去掉部分 mutex | worker 休眠边界 / executor 调用者 | 锁操作、争用与 cache line 迁移 | 全部同步、原子计数、信号量等待 |
| P | IOBuf 数据容量请求 → TLS 块中的 slice | 分配线程；释放可能在别的线程 | 数据分配频率和复用 | IOBuf 所有对象分配、payload 拷贝、URMA 注册与完成语义 |

这张定位表也说明：仅切到 Rocket 不会启用 H；仅将业务改为协程不保证经过 D；仅将 TCP 换成 URMA 不会消除 B/C/D/P。

## 3. Binary 批量整数读写 B

### 3.1 从逐元素游标操作改成批量预留与紧凑循环

原路径在列表元素循环中调用 `writeI16/I32/I64`，由 `QueueAppender::writeBE` 处理每个元素的缓冲空间和写游标。新路径在列表 header 后一次 `ensure(N×sizeof(T))`，取得连续写指针，循环进行 `Endian::big` 和定长 `memcpy`，最后一次 `append(total)`。这仍然是读取输入并写入输出的复制，只是减少每元素控制成本，并给编译器明确的向量化循环。[写路径](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:4761)

**读路径也有对应优化。** 一次 `Cursor::pull(data,total)` 负责包括 IOBuf 链边界在内的输入搬运，再在目标数组上做字节序转换。普通路径逐元素 emplace/read；新路径先验证元素数与输入可读性、resize，再执行批量读取。收益来自减少逐元素 cursor 检查和容器操作；代价可能包括 resize 的初始化写入，以及“先 pull 再原地转换”的内存遍历。[读路径](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:4825)、[容器读取派发](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:5681)

### 3.2 业务如何命中

`protocol_methods.h` 以 SFINAE 检测协议是否有批量方法、容器 `data()` 是否返回准确的元素指针；读侧还要求 `resize()`。`std::vector<int32_t>` 等连续容器可命中，`std::list`/`deque`、不匹配的元素和自定义 adapter 不能按名称推定命中。`op::Encode/Decode` 与旧 `protocol_methods` 都被接入；只改 `Cpp2Ops` 会漏掉大量生成结构体字段路径。[类型探针](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:5564)、[新生成路径](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:4662)

适合向量特征、批量 ID、整数索引等大列表，尤其序列化 CPU 占比较高时。小列表可能看不到端到端收益；纯 string/blob、复杂嵌套对象主要热点不在这里。源码注释提及 NEON/SSSE3，文档泛称自动 SIMD；**最终使用哪些指令必须检查目标编译器输出**，不能把“x86 可编译”写成“必定生成某一 SIMD 指令”。

正确性重点：与逐元素输出逐字节一致；空列表、1 个元素、奇数长度和未对齐输入；正负极值；跨 IOBuf 段与截断输入；读取到已有容器时的 append 语义；超大 count 的乘法、返回字节数和最大消息限制。一次大 `ensure` 也会改变 buffer 链和容量分布，应同时观测 CPU/byte、峰值容量、分配次数和内存带宽。

## 4. Compact SVE2 编码 C

### 4.1 算法不是“让编译器自动向量化”这么简单

Compact 写路径先把 signed 整数 Zigzag 编码，再形成每组 7 位有效数据与 continuation bit。补丁给 i32 每 8 个、i64 每 4 个元素提供手写 SVE2 内核：批量载入与 Zigzag；使用位 deposit/extract、前导零计数与查表得到编码片段和长度；对全为单字节的 batch 直接紧凑写入；对长 Varint 走特殊分支；最后处理 scalar 尾部。每批预留最多 48 字节，提交实际使用字节。[内核](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:5002)

因此性能强依赖整数的**值分布**，不能只用 payload 总字节数建模。小正负数、跨 7 位边界、均匀随机 32/64 位数、极值混合，会改变单字节快路命中率、输出大小和分支。i16 在这个实现中仍逐元素调用 `writeI16`；本补丁没有 Compact 批量解码内核。[协议接口](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:4902)

### 4.2 运行时条件比“CPU 支持 SVE2”严格

交付代码要求编译开启 `THRIFT_ENABLE_ARM_SVE2`，Linux 的 `AT_HWCAP2` 同时具有 SVE2 与 SVE-BitPerm，并且当前线程的向量长度为 **256 bit**，即 `svcntw()==8`、`svcntd()==4`。其它情况走 scalar。不能仅根据“鲲鹏”品牌或机器是 AArch64 判定快路命中。[构建隔离](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:17)、[硬件与 VL 检查](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:5356)

初始实现曾把硬件与 VL 一起缓存为进程静态结果；`01b55d76` 改为只缓存硬件能力，每次调用检查当前线程 VL。这是关键正确性修复：线程之间或同线程运行过程中 VL 可以不同。该提交还用 `size-i>=batch` 避免 `i+batch` 溢出。迁移时应带上这些修复，不能只摘早期内核。

SVE2 源文件单独使用目标编译选项，避免把服务全部代码以新 ISA 编译；但 scalar dispatcher 与内核仍在同一目标特性编译单元中。需在不支持该 ISA 的硬件上执行回退测试，并检查编译器是否在探针/回退前意外生成特殊指令，特别是 LTO 构建。源码声称 scalar 无退化不是测试结果；跨 TU 调用、分支与小列表开销仍应测量。

## 5. ThreadManager 任务包装与去锁 D/L

### 5.1 direct-func：减少一层对象，不改变线程模型

原来 `add(folly::Func)` 先 `FunctionRunner::create`，生成 `shared_ptr<Runnable>`，Task 再保存这份指针。worker 最终经虚函数 `Runnable::run()` 调用函数。新 Task 使用 `variant<shared_ptr<Runnable>, folly::Func>`；`addFunc` 直接把 Func 移到 Task，正常执行时取出并调用。在 `removeNextPending`、过期等旧接口需要 Runnable 时，`getRunnable()` 才惰性创建 FunctionRunner。[Task/运行路径](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:1655)、[入队路径](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:1786)

可以期待减少 FunctionRunner 分配及其 shared_ptr 控制块/引用操作、一次间接调用；但 **`make_unique<Task>`、RequestContext 保存、队列入队、原子计数、worker 唤醒仍存在**。大 capture 的 `folly::Func` 仍可能有自身堆分配；variant 可能增大 Task，应实际测大小、分配档位和 cache footprint。不要把 direct-func 写成“零分配”或“去除线程交接”。

`--thrift_thread_manager_direct_func_enabled=false` 提供同版本 A/B 回退，覆盖 Simple、Priority 和 PriorityQueue 的相关 Func 入口。显式 Runnable 提交不会被转换成该快路；错误、超时、移除路径会重新引入惰性包装。[入口与开关](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:1732)

适合小 RPC、高任务速率、业务 CPU 很短的 legacy ThreadManager 负载。长 CPU handler、大数据编码或外部等待占主导时，单个包装的改善会被稀释。当前 2026 代码仍能看到 [FunctionRunner 提交](../../thrift/lib/cpp/concurrency/ThreadManager.cpp#L319)，但 ResourcePool 使用何种 executor 要运行时确认；不能对所有 ResourcePool 请求都记一笔同样的收益。

### 5.2 去锁实际上是两种不同优化

| 位置 | 原实现与改动 | 合理收益假设 | 必须证明的约束 |
|---|---|---|---|
| L1 `waitOnTask` | 队列首次取空后，进入 mutex、检查停止、更新 idle/total，再解锁等待；退出等待的停止分支再次拿 mutex。补丁移除这两把锁 | 减少空闲↔繁忙频繁转换、多 worker 同时睡醒时的 mutex 与 cache line 压力 | idle/total/workersToStop 是原子不等于复合协议自动正确；验证 add 与入睡竞态、stop/join/removeWorker、统计计数和信号量唤醒 |
| L2 server executor getters | 四个返回 manager/handler executor 的 getter 去掉 `threadManagerMutex_` | 降低高频获取共享 executor 的竞争 | 底层 shared_ptr 对象不能与 setter 并发读写；必须有配置冻结、发布与销毁顺序保证，不能仅靠 shared_ptr 引用计数线程安全 |

[L1 diff](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:1817)、[L2 diff](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:5833)。

**L1 原来就不是每次成功取任务都拿 mutex。** fast path `try_dequeue` 成功会直接返回；去掉的锁在空队列和停止边界。因此应重点测低/中负载、突发、线程过配、频繁空闲的场景；仅测队列永远非空的满载 QPS，可能低估或错归其收益。原 [2026 waitOnTask](../../thrift/lib/cpp/concurrency/ThreadManager.cpp#L944) 仍保留上述锁，也保留信号量等待。

L2 在 2026 上游已经是 `folly::SharedMutex` 的 shared lock，且 ResourcePool 默认 executor 分支会先返回；与 2022 全 mutex 路径不同。[2026 getters](../../thrift/lib/cpp2/server/ThriftServer.h#L752)、[manager 获取](../../thrift/lib/cpp2/server/ThriftServer.h#L883)。迁移需重新证明实际读写关系，不能按函数名把 2022 删除锁的 diff 机械搬过去。

`01b55d76` 增加 setup 后禁止清空 manager、拒绝空 executor、检查优先级/source 等，但这不等于完整并发生命周期证明。建议对 D 和 L 分开开关与构建；direct-func 的现有回退开关不会把去掉的锁加回来。

## 6. Header 自适应接收 H

### 6.1 帧长反馈控制了什么

`THeader::removeHeader` 增加完整 frameLength 输出，经 HeaderClientChannel、HeaderServerChannel 和 DuplexChannel 返回给 `FramingHandler::read`。完整帧到达后更新平均值 A：

```text
第一帧：A = L
以后：  A = floor((9 × A + L) / 10)
读尺寸：readSize = 16 × clamp(A, 128 B, 32768 B)
范围：  2 KiB ≤ readSize ≤ 512 KiB
```

这是权重 1/10 的**指数平滑均值**，并非保存最近 10 帧再取算术平均。新代码用差值更新 A、先夹限再乘 16，避免溢出。[反馈逻辑](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:3912)

`ctx->setReadBufferSettings(readSize, max(remaining,q.tailroom()))` 还带第二个参数，空值时回到 readSize。**2 KiB～512 KiB 只约束 readSize，不是一个连接所有接收内存的硬上限**；未知完整帧到齐之前也无法用新帧长更新均值。第一帧、大小突变、长尾大帧、一个读事件含多个帧，均需单独看。

`setReadBufferSize(...,strict=true)` 保留固定读尺寸；默认非 strict 会被自适应设置覆盖。需回归依赖固定缓冲的使用方。`removeHeader` 和 `removeFrame` 的签名变化还涉及 Python/Cython、自定义派生类；这是源接口/ABI 影响，不是仅修改私有实现。[接口变化](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:3971)

### 6.2 适合什么负载、如何证明有效

当收到的大帧经常受小读缓冲切割，增大读缓冲可减少多次 read/recv、IOBuf 扩展与处理回调。但 TCP 分段、到达节奏、NIC/内核、TLS record、对端发送批次都会影响实际读大小；大 buffer 不保证一次收到完整消息。

适合帧长相对稳定或局部相关的大 Header 请求/响应，以及高到达密度下的一次读取多帧。大量长连接偶发小包、大小交替、慢对端可能扩大保留内存而收益不明显。应同时测 `recv calls/request`、`bytes/recv`、EVB CPU、读回调次数、每连接容量与 RSS、EventBase 连续处理时长、公平性及 p99。

H 不修改 Rocket 的 framing parser。要在 Rocket 迁移“自适应 buffer”思路，需重新检查其动态内存分配、读模式、帧长限制、egress/ingress backpressure 和现有 buffer 策略，而不是把 Header 的 16 倍参数照搬。

### 6.3 后续 Header 修复本身也影响性能

9 月 10 日提交新增 Header 元数据字节/条目、transform 数量、解压输出等资源预算，并先用受限 metadata buffer 的 string_view 暂存，通过预算后再形成拥有字符串。这是保护资源上界和避免无界分配的设计，同时会改变正常与异常请求的 CPU/分配路径。[资源预算实现](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:2335)、[server 限额配置](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:5862)

对“大包优化”的评估必须保持这些约束一致：不能拿早期无预算版本和后期完整 patch 比较，然后把总差异全算给 H。原始变更还包含参数边界与健壮性修复，需以功能分组做消融。

## 7. 外部 Folly IOBuf TLS 池 P

### 7.1 已取得真实实现，补齐上一轮的依赖缺口

本次按 quick_start 指向获取了 BoostKit Folly `dev_iouring`，固定在 **`fe2fb8eb529a2c7371590ff459978cb264449488`**（2026-09-23）。实际实现为 `folly/memory/IoBufPool.h/.cpp` 及 `folly/io/IOBuf.h/.cpp`；已保存 commit、文件 SHA-256、Git blob、关键小文件内容至 [05-evidence.json](05-evidence.json)。临时核查副本位于 `/tmp/fbthrift-boostkit-folly-audit`；长期引用使用下面固定 commit 链接。

| 历史点 | 核实结果 |
|---|---|
| [`50dac1ca`](https://gitcode.com/boostkit/folly/commit/50dac1cad4ead3e43638d115e45a5a297d2bd939) | 作者日期 2026-08-24，提交日期 2026-09-01；9 月 3 日通过 `045cd3b3` 合入，首次增加 TLS 池与 IOBuf 接入 |
| [`d6f50da2`](https://gitcode.com/boostkit/folly/commit/d6f50da256ae86ce8a09a5b1dd130e2020b6da99) | 2026-09-14；避免 blockSize 小于头大小时无符号减法下溢，校验 cached/fresh block 容量 |
| [`ccc479ca`](https://gitcode.com/boostkit/folly/commit/ccc479ca9d9042e4fdbec362a1471f929c14851b) | 2026-09-15；从 TLS cache 中跳过并释放过小旧块，继续找容量足够的块；补相关测试 |
| 与 fbthrift 发布制品配套 | 文档只指定移动分支，没有 Folly SHA lock。本次证明该依赖实现存在且上述修复在所查 HEAD 中，**不能据此倒推发布二进制、8 月早期文档或历史压测使用了同一个 Folly commit** |

此外，fbthrift patch 的 6 个关键目标 blob（ThreadManager、FramingHandler、BinaryProtocol、CompactProtocolSve、BaseThriftServer、THeader）与本地开发分支对应 blob 完全一致。这说明本篇主体源码历史与当前交付 patch 可以对应；外部 Folly 配套仍需独立锁定。

### 7.2 数据结构与分配/释放路径

默认块总大小 **8192 B**，`IoBufBlock` 头为 **32 B**，有效 payload **8160 B**。每线程保存 `current_share` 和空闲块指针数组，空闲缓存默认最多 8 块、可配置硬上限 256；块头含原子引用计数、容量和 bump offset `data_len`。[固定版本结构](https://gitcode.com/boostkit/folly/blob/fe2fb8eb529a2c7371590ff459978cb264449488/folly/memory/IoBufPool.h#L25)

1. `IOBuf::create(capacity)` 检查全局池开关。容量不超过块 payload 上限才尝试池，超出则原分配路径。
2. `share_block` 优先使用当前块余量，不足时放掉 TLS 对当前块的一份引用，再从空闲列表或 malloc 取新块。
3. `createFromPoolShared` 增加 `data_len` 并增加块引用，把 slice 包装成具有 `poolReleaseFn` 的普通 IOBuf。slice 按请求 capacity 紧密排列，没有逐 slice 对齐或 cache line padding。
4. IOBuf 最后释放共享数据时减少块引用。**`poolReleaseFn` 在减到零时直接 `std::free(block)`，不会把它放回释放线程的 TLS cache。**
5. 只有 `share_block` 切换当前块时，该块已没有活动 slice、TLS 自身是最后一个引用，才走 `ioBufBlockRelease` 回到当前线程缓存。线程退出会释放 idle cache 并放掉 current_share 引用，仍在使用的 slice 靠自身引用存活。

[池分配与回收](https://gitcode.com/boostkit/folly/blob/fe2fb8eb529a2c7371590ff459978cb264449488/folly/memory/IoBufPool.cpp#L47)、[IOBuf 接入](https://gitcode.com/boostkit/folly/blob/fe2fb8eb529a2c7371590ff459978cb264449488/folly/io/IOBuf.cpp#L325)、[slice 与最终释放](https://gitcode.com/boostkit/folly/blob/fe2fb8eb529a2c7371590ff459978cb264449488/folly/io/IOBuf.cpp#L435)。

```mermaid
sequenceDiagram
  participant E as 分配线程 EventBase
  participant P as TLS current_share
  participant W as 消费线程 worker
  participant M as malloc/free
  E->>P: 申请 slice，块引用 +1
  P-->>E: slice 包装为 IOBuf
  E->>W: 请求携带 IOBuf / 共享引用
  E->>P: 当前块不足，放掉 TLS 引用
  alt 所有 slice 已释放
    P->>P: 进入本线程 idle cache
  else 仍有活动 slice
    P-->>W: 块继续由 slice 引用维持
    W->>M: 最后 slice 释放，直接 free 整块
  end
```

这比“每线程复用”更精确：共享大块能摊薄数据存储的分配，但缓存命中依赖**生命周期重叠与释放时机**。较早 slice 长期存活会保留整块；跨线程释放不会自然形成回原线程的可复用列表。多个消费线程处理同块不同 slice 时，块引用计数会在核之间迁移；紧邻 slice 也可能有 false sharing。是否发生及是否重要，应由 cache/NUMA/alloc 采样证明。

### 7.3 不能把它当作“所有小包 malloc 都减少”

原来 `IOBuf::create` 的小 capacity 路径已有 `createCombined`，一次分配 object、SharedInfo 和 data。池 slice 的 `takeOwnership` 仍对 **每个 IOBuf** 分配一个 `HeapFullStorage`，再摊销整块分配。因此相对于原 combined 路径，底层分配调用数未必减少，甚至可能多出摊销的块分配；改善可能体现在每次分配字节数、data 复用、分配档位与 cache，而不是次数。[原 combined 与新包装实现](https://gitcode.com/boostkit/folly/blob/fe2fb8eb529a2c7371590ff459978cb264449488/folly/io/IOBuf.cpp#L370)

这还影响 H/P 组合：默认池可处理的 capacity 最大 8160 B，自适应 Header readSize 可以大于该值。如果实际 IOBuf 创建容量超限，会直接回原分配路径。不能将 H 的 recv 收益与 P 的 allocator 收益无条件相加。B 的一次大 ensure、压缩输出大小也会改变池命中率。

空闲缓存数只是 idle block 数的限额；current_share、正在使用的旧块、IOBuf metadata 和回退的大 buffer 另计，故 `8×8 KiB×线程数` 不是进程内存上界。更合适的拆分是：idle cached blocks + current blocks + 被活跃 slice 保留的旧块 + metadata + 大容量回退分配。

### 7.4 使能、回退与验证

池默认关闭，公开 API 顺序是先 `setBlockSize`、`setMaxBlocksPerThread`，再 `enableMemoryPool`。enable 后 setter 直接返回；所查 API 没有 disable。要做可靠关/开 A/B，应使用独立进程启动配置，不能声称支持对同一运行进程随时回退。[使能 API](https://gitcode.com/boostkit/folly/blob/fe2fb8eb529a2c7371590ff459978cb264449488/folly/io/IOBuf.cpp#L405)

当前 fbthrift 交付 patch 没有 `enableMemoryPool` 调用；仅链接这个 Folly 不会自动启用池。实际业务/benchmark 的启动入口必须显式调用并记录结果。外部 AccLibBenchmark 的实际使能位置和发布二进制构建清单本轮未核实。

已见测试覆盖 create、clone、move、unshare、coalesce、reserve、容量边界和多线程创建。**其 `Multithreaded` 用例是各线程本地创建/释放，不能替代 EventBase 分配→worker 持有→其它线程最终释放、分配线程先退出等交接测试。** 当前 SetUp 在 enable 之后才调用 setter；由于 setter 此时无效，它主要依赖既有默认值，不能将它当作“已测试动态参数更新”。[测试源码](https://gitcode.com/boostkit/folly/blob/fe2fb8eb529a2c7371590ff459978cb264449488/folly/memory/test/IoBufPoolTest.cpp#L189)

用于 URMA 时还需另设计注册块生命周期、对齐、设备访问权限、完成后回收和内存上限。此池使用普通 malloc，源码没有注册内存或设备完成逻辑；slice 析构也不代表设备已结束访问，不能直接把它当成可安全零复制的 URMA buffer pool。

## 8. 历史 benchmark 分支：可以继承的埋点与需修正的测量方式

`01a80545` 提供 `thrift_enable_latency_stats`（默认 false），在客户端请求编码、客户端响应解码、服务端请求解码、服务端响应编码，以及 Header/Rocket 压缩解压等位置记录阶段墙钟耗时。它使用每线程 `folly::Histogram<int64_t>`，桶宽 10 μs、范围 0～100000 μs，再聚合各线程直方图。该实现属于独立 benchmark 分支，当前交付 patch 没有 `LatencyStatsFlags` 等内容。[原始观测提交](https://gitcode.com/boostkit/fbthrift/commit/01a80545d1b4e0a76124d006c7f63e33ba0a4b7e)

它为“在哪些边界观测”提供现成线索，但不能直接取代本报告的请求时间线：

- 时间戳是 `steady_clock` 墙钟，包含运行期间被抢占的时间；并非纯 CPU 周期。
- 微秒截断与 10 μs 桶不足以分辨短 noop RPC 中更细的优化，P99 是桶内估计。
- 多处 `steady_clock::now()` 在记录函数的 flag 判断之前；关闭记录并不必然关闭计时成本，应把整个时间戳采集放在采样/开关内再测探针开销。
- 线程本地写减少共享争用，但 `accessAllThreads()` 的 merge/clear 与 owner 写桶的并发关系要另行证明。线程本地对象枚举的生命周期保护，不等于 Histogram 数据字段变为原子；应停写后汇总或设计同步快照。
- 聚合输出没有 request ID、TID、连接、executor 交接与 OS 调度事件，不能判断一次长耗时发生在排队、被调度器抢占还是业务执行。
- `getPercentileEstimate(0.99)` 对应的 0～1 参数范围与该时代 Folly 接口一致，不应误改成 99。[Folly Histogram 接口](https://github.com/facebook/folly/blob/v2022.11.14.00/folly/stats/Histogram.h#L369)

后续可保留阶段划分，改成纳秒时间戳、固定大小记录、采样、每线程批量输出，并关联 [组件内性能报告的 S0～S8](02-internal-performance.md)。是否记录异常、取消、超时和 stream 后续元素，也要用代码覆盖核对，不能只凭“支持 Header/Rocket”宣传断言所有消息都被统计。

## 9. 从 2022 基线迁移到 2026 代码

| 优化 | 2026 迁移建议 | 风险/前置验证 |
|---|---|---|
| B Binary | 优先单独迁移批量协议方法与真实生成路径的探针 | 当前 protocol/op/adapter 实现已演进；保持 schema、wire、容器 append 与异常行为一致 |
| C Compact | 移植 runtime dispatch 与内核时同时带 VL/溢出修复 | 确认目标硬件 SVE2+BitPerm+VL；ISA 隔离、LTO、非支持 CPU 回退；对整数值分布建模 |
| D direct-func | 若部署实际经过 ThreadManager，可单项实现并保留回退 | ResourcePool/CPUThreadPoolExecutor 快路可能不经过旧包装；Task 尺寸和生命周期重新验证 |
| L1 worker 去锁 | 仅在锁/唤醒证据成立后审查迁移 | 不改变 lost wakeup、stop/join/removeWorker 保证；不能用高 QPS 结果替代并发正确性 |
| L2 executor getter 去锁 | 对 2026 的 SharedMutex、ResourcePool 路径重新审计 | 配置冻结、指针发布、setter/销毁关系与 2022 不同；收益可能已降低 |
| H Header | 有生产 Header 流量才优先做 | parser 返回类型和绑定兼容；内存容量、严格配置、慢连接与资源预算 |
| P IOBuf 池 | 作为 Folly 层独立实验，先固定依赖与生命周期 | 共享引用、跨线程 free、线程退出、NUMA、buffer 保留；与 URMA 注册内存是不同设计问题 |

此前对当前 2026 树做只读 `git apply --check` 已失败，具体表现包含文件位置、上下文和已存在文件冲突。不能以“补丁可以手动解决冲突”替代 API/算法迁移审查。更合适的交付单位是按 B/C/D/L/H/P 分开的可测改动，加一致依赖锁定与 build manifest。

## 10. 消融实验：先归因，再组合

同一组对比固定 fbthrift/Folly/Fizz/Wangle SHA、编译器、ISA、LTO、allocator、协议与 transport、TLS/压缩、线程数与绑核、NUMA、schema 与值分布、连接/在途数、到达模型和超时。至少报告成功吞吐、错误/超时、p50/p99/p99.9、两端 CPU/request、各角色 TID CPU、RSS/峰值容量。不同版本总差异不能归因于某个补丁。

| 组 | 单变量 | 必须覆盖的负载 | 归因证据 | 正确性/退化检查 |
|---|---|---|---|---|
| A0 | 匹配 2022 基线 vs 完整可复现依赖 | 功能与低负载 | 实际 transport、协议、executor、编译与运行快路 | wire 互通、启停、超时/取消 |
| B1 | 逐元素 vs Binary 批量写；读另测 | i16/i32/i64，0/1/短/长数组，链跨段 | cycles/element、branches、CPU/byte、copy/alloc、内存带宽 | 极值、截断、已有容器、大 count |
| C1 | 逐元素 vs scalar dispatch vs SVE2 | 小整数/边界/均匀大整数；不同数组长 | 实际 ISA、快路命中、cycles/element、编码字节数 | 不支持 CPU、不同线程 VL、非 256-bit VL、LTO |
| D1 | direct-func flag false/true | CPU 池 noop、小计算、长 handler；正常/过期 | FunctionRunner 分配、Task 大小、alloc/request、worker CPU | 旧 Runnable、remove、context、异常、stop/join |
| L1 | 保留锁 vs 仅删除 waitOnTask 锁 | 恒定满载、突发、低负载、过配线程 | mutex/futex 栈、睡醒次数、runqueue、cache line 竞争 | 并发 add、removeWorker、stop/join；TSan 与压力回归 |
| L2 | getter 锁开/关 | 高频获取 executor；legacy 与 ResourcePool 分开 | getter 调用率、锁持有/等待、CPU/request | setter/销毁与并发 getter；配置发布 |
| H1 | 固定读缓冲 vs 自适应 | Header 稳定大帧、双峰、骤变、慢对端、多连接 | recv/request、bytes/recv、EVB CPU、buffer 容量 | strict、碎片帧、资源预算、公平性、RSS |
| P1 | Folly 池关/开 | 同线程/跨线程释放，不同 capacity 与生命周期 | pool hit、底层分配、跨线程释放、RSS/碎片、NUMA | clone、unshare、reserve、退出、长持有 slice |
| X1 | D+P、H+P、B/C+P | 命中单项收益的用例 | 收益是否相加、分配位置变化 | 新瓶颈是否转移到复制、回压或 worker |
| U1 | TCP vs ubsocket/URMA，各自开/关上层优化 | 小 RPC、bulk、双向与流式分开 | 总 CPU/request、网络 CPU、复制量、完成延迟 | 传输语义、注册/释放、慢对端和错误处理 |

B/C 更容易降低编码/解码的用户态 CPU，H 更接近读 syscall 与 buffer 压力，D/L 更接近分配、cache 和调度交接，P 更接近 allocator、RSS 与 NUMA。后续实测应同时保留这些中间量，避免只有“总 QPS 变高”却无法解释原因。

## 11. 当前已知结论与证据缺口

已确认的源码事实包括 Binary 同时优化读写、Compact 只提供该批量编码路径、SVE2 有 BitPerm 与 256-bit VL 限制、direct-func 保留 Task 分配、去锁主要影响空闲转换和 executor 获取、Header 采用 EWMA 且只覆盖 Header 接收链。补丁后续资源约束和健壮性修复必须与性能优化共同审查。

外部 Folly 池已从真实代码核实，默认关闭、保留每 IOBuf metadata 分配、最终 slice 不直接回 TLS cache，以及 pool capacity 对快路的限制，均应进入后续成本模型。仍需目标环境验证的是各项真实快路命中率、ISA 代码生成、并发生命周期、Folly 依赖与发布制品的精确配套、各业务负载的 CPU/内存/系统调用占比，以及与 URMA 组合后的收益。本篇没有把文档宣称或代码结构改进写成测得的性能数字。
