# Cornflakes scatter-gather 与当前 fbthrift 工程的穿刺方案

2026-10-26硬件验证更新：[P结果50](50-20261026-p-results-and-convergence.md)完成已有Part直接gather的功能与业务对照。
SEND64/C64/K4，SG1→8 QPS+49.18%、平均RTT−32.23%、client CPU/RPC−30.41%；C1业务基本不命中。
它验证了已注册输出链的WR合并，不等于字段级动态copy/gather选择或共享slice已经交付。
后续以SG8剩余CPU差距为主线，不将离线模型、设备命中和通用北向API混为同一结果。


2026-10-26 P更新：已推进同一注册输出链的SEND多源gather候选，默认1、显式最多12个payload SGE，
不等待新write、不复制、不改wire；设计见[14.12](14-v2-transport-and-validation.md#1412-2026-10-26同一已就绪链的send-scatter-gather)。
目标设备收益尚未验收。下文“固定2SGE/单Part Flight”描述P之前源码；字段级共享注册slice、
混合复制阈值、任意应用buffer引用等差距仍存在，不能把本候选称完整Cornflakes接入。

核对日期：2026-10-26，Asia/Shanghai。当前工程源码基线 `b0a91a39a65d768f7c4371aee374a4e363465600`；此文是独立的一手资料和源码审查，不声称已取得新增 SG 设备结果，也不把不可见的分享会话内容当成输入。最新性能结论由对应实测报告维护；这里讨论如何验证下一项能力。

**当前工程适合验证 SG 的收益边界，但“IOBuf 链 + 注册输出 + 2 SGE”还不是 Cornflakes。** 最值得先做的是：在保持 Thrift/Rocket 线格式与业务语义相同的前提下，把多个已注册字段收进同一 SEND 的源 SGE，并比较复制、直接引用及混合策略。不能只增加 `max_sge` 数字，也不能拿 `copiedTxBytes=0` 证明字段序列化已经没有复制。

## 1. Cornflakes 中需要借鉴的具体机制

[SOSP 2023 论文](https://sing.stanford.edu/site/assets/publications/cornflakes-sosp23.pdf)的重点是序列化和传输共同管理字段：大字段引用 DMA 安全内存，小字段或不安全内存走复制；引用保留至传输完成。论文采用每字段大小判断，并合并序列化与发送以减少中间表示。其 512 B 阈值来自特定 AMD/NIC 测量，不是设备通则；研究主要针对约 9 KB 以下消息，不能直接推导本工程 2 MiB READ/WRITE 收益。论文研究重点也不是加速标量编码或通用免反序列化。定位：§2.3、§3.2、§4.1、§5。

作者仓库核对版本：[`70d1d0771494b8194e136d628d49ae473e0074f6`](https://github.com/deeptir18/cornflakes/tree/70d1d0771494b8194e136d628d49ae473e0074f6)，提交日期 2023-07-27，检索日期 2026-10-26。它是本次取到的仓库 HEAD，不能据此声称它与论文每个图的制品完全一致。

| 一手源码 | 本次确认的行为 | 对当前工程的意义 |
|---|---|---|
| [`CFBytes::new` / `CFString::new`](https://github.com/deeptir18/cornflakes/blob/70d1d0771494b8194e136d628d49ae473e0074f6/cornflakes-libos/src/dynamic_object_hdr.rs#L291) | 先判断长度；达到阈值后才尝试恢复注册元数据，失败则复制 | 先做便宜的条件判断，避免已经增加引用又决定复制；所有输入都要有明示结果 |
| [`CFBytes::inner_deserialize`](https://github.com/deeptir18/cornflakes/blob/70d1d0771494b8194e136d628d49ae473e0074f6/cornflakes-libos/src/dynamic_object_hdr.rs#L425) | 克隆接收元数据，根据字段 offset/size 设置 view，形成 RefCounted 字段 | 这是持有接收存储的原位视图；仍有元数据处理、范围校验和接收存储寿命，不能称为无需反序列化工作 |
| [`DataMempool::recover_metadata_mbuf`](https://github.com/deeptir18/cornflakes/blob/70d1d0771494b8194e136d628d49ae473e0074f6/mlx5-datapath/src/datapath/allocator.rs#L104) | 用池起址、二次幂 item 长度计算对象索引、内部偏移；恢复接口要求此前已证明注册和范围合法 | 不能仅凭一个地址“看起来在 arena 里”就恢复可发送引用；必须验证 allocation、generation、范围、权限域和寿命 |
| [`MbufMetadata`](https://github.com/deeptir18/cornflakes/blob/70d1d0771494b8194e136d628d49ae473e0074f6/mlx5-datapath/src/datapath/connection.rs#L228) | 元数据含池、对象索引、offset/len；构造、clone/drop 参与引用计数 | 登记 DMA 地址和持有业务内存是两项合同，引用计数也有 CPU/cache 成本 |
| [`queue_cornflakes_obj`](https://github.com/deeptir18/cornflakes/blob/70d1d0771494b8194e136d628d49ae473e0074f6/mlx5-datapath/src/datapath/connection.rs#L4250) | 计算 copy/gather 条目和 WQE 容量，再遍历对象向发送描述符写入；该实现另有多种 API | 可以研究减少中间节点，但不能据论文接口名假定作者所有路径都没有 SGA 或分配 |
| [`reorder_by_max_segs`](https://github.com/deeptir18/cornflakes/blob/70d1d0771494b8194e136d628d49ae473e0074f6/cornflakes-libos/src/lib.rs#L691) | 受最大段数限制时，选择额外字段进行复制 | 混合策略必须受设备与软件描述符预算约束，不能只看字段长度 |
| [`copying_threshold` 初始化及 setter](https://github.com/deeptir18/cornflakes/blob/70d1d0771494b8194e136d628d49ae473e0074f6/mlx5-datapath/src/datapath/connection.rs#L2217) | 该版本 Mellanox connection 初始化为 256，另有配置 setter | “论文用 512”与“代码默认 256”分别记录，URMA 阈值必须自行标定 |

作者的[复现脚本入口](https://github.com/deeptir18/cornflakes-scripts/tree/650e80d6d76039f19f9bd8a21ee2a3a86b37229a)把固定总字节数与段数变化用于比较。我们借鉴实验维度；不照搬 CloudLab/OFED 环境，也不将其吞吐百分比作为 URMA 的预测。

这里应区分六件事：

```text
字段序列化       object fields -> wire bytes / wire views
CPU copy         src bytes -> dst bytes，由 CPU 搬运
软件 scatter     多个保持顺序的地址/长度描述
NIC gather       一个操作引用多个源范围，由设备取数并组成消息
批量 post        一次调用提交多个 WR，与一个 WR 的 SGE 数是两个维度
接收原位访问     decoder 持有接收存储的 view，而不是物化新的 string
```

## 2. 当前路径有哪些已经完成，哪些没有完成

源码入口：[Core.h](../../thrift/transport/urmalab/Core.h)、[Core.cpp](../../thrift/transport/urmalab/Core.cpp)、[NativeProvider.cpp](../../thrift/transport/urmalab/NativeProvider.cpp)、[UrmaAsyncTransport.cpp](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、[CompactProtocol-inl.h](../../thrift/lib/cpp2/protocol/CompactProtocol-inl.h)。以下是源码行为，不是新实测。

```cpp
// 当前正常 string 路径，简化表达；必要编码写入仍存在。
output = transport.makeIOBufFactory();        // 借预注册 TX 槽
compact.writeBinary(application_string);     // out_.push(data, size)
rocket.writeChain(encoded_iobuf_chain);

// 当前直接发送的 eligibility，见 MetadataPool::owns / Core::write。
eligible = same_metadata_pool && valid_tx_lease && !iobuf.isSharedOne();
eligible = eligible && same_core_resources && !receive_lease;

// 当前 SEND pump：每个 part 分片；不是把多个 part gather 成一个 WR。
for (part : operation.parts)
  for (chunk : split(part, sendChunkBytes))
    post(SGE{wire_header_24B}, SGE{chunk});
```

| 层 | 已实现 | 与字段 SG 的差距 |
|---|---|---|
| 注册与分配 | 预注册 arena、槽租约、可选进程池、IOBuf factory | 业务对象长期驻留的共享注册 buffer 不是公开发送输入；进程池不取消同 Core 的 lease 验证 |
| 字符串编码 | 生成 serializer 直接写注册输出，省去后续 staging | 业务 `std::string` 到输出的字段复制仍存在；不是引用原业务字段 |
| `IOBuf` 字段 | Compact 可保留部分已有链；factory 输出可直接发送 | `MetadataPool::owns` 要求独占；共享克隆、普通堆、另一连接 owner 不满足当前直发合同 |
| 混合链 | `writeChain` 扫描完整链 | 当前是整链判断：任一有数据节点不合格，非严格模式整链 staging；严格模式拒绝。没有按字段选择 copy/gather |
| SEND | `WorkRequest::spans` 固定 2；Native `max_sge=2`；每个片段 header+payload | 2 SGE 已避免头部拼接复制，但不等于多个业务字段合成一个 SEND |
| 多段完成 | `Operation` 拥有多 `Part`；每个 `Flight` 指向一个 `Part` | 一个 WR 横跨多字段后，需要一个完成事件更新所有涉及的范围和引用 |
| 大块 WRITE/READ | 有批量、信用、offer/ACK、源寿命管理 | “远端大块操作”和“本地多个字段 gather”不是同一个问题；READ 也不能直接读取任意未交换的业务段 |
| 接收 | RX lease 包装 movable IOBuf | `std::string` 解码仍会物化；IOBuf view 的保持时间又影响 RX credit、池容量与关闭 |

`NativeProvider::prepare` 查询 `max_jfs_sge`，目前只要求至少 2，再请求 2；本次材料没有证明目标 provider 支持 4/8/16/32。需要输出查询上限和创建后实际配置，而不是把请求值当成功能力。Native 还校验消息大小以及 CTP SEND 4096 B 限制，增大 SGE 数不能越过这些限制。

例如，仅考虑总共 2048 B 的用户内容及当前 24 B URMA 头，不含 RPC 元数据：单个 lease 为 1 个 SEND、24 B 头；32 个 64 B lease 为 32 个 SEND、768 B 头。两者都可能 `copiedTxBytes=0`，但协议工作量不同。这是源码推算，具体 RPC 可能被 Rocket 合并并增加其他节点，不能把这个数字当实测。

当前 [TransportLab.thrift](../../thrift/benchmark/transport_lab/TransportLab.thrift) 的请求/响应均只有一个大 binary 字段。`serialize_*` 用普通 string；`echo_*` 用 IOBuf，现有模板通常来自普通堆。单纯切换这两个方法会同时改变对象物化、ownership、编码路径，不能据差值单独归因于 NIC gather。

## 3. 建议实现顺序与接口合同

### 3.1 先允许同 owner 独占 TX 段的多源 SEND

第一项只改变传输组包，保持原 Compact/Rocket 字节流及 24 B URMA frame 语义；不引入业务共享引用，也不新增控制往返。这样能先测“少 WR、少 frame、少 CQ 工作”的收益和更长 SGE 列表的成本。

```cpp
// 设计接口，尚非当前 API。
struct SourceRange { TxLeaseId lease; uint32_t offset, bytes; };
struct FramePlan {
  uint64_t streamOffset;
  FixedVector<SourceRange, S> sources; // 启动时确定 S；数据面不扩容
  uint32_t payloadBytes;              // <= min(sendChunkBytes, peer RX capacity,
                                     //        provider max message - 24)
};

while (has_pending_stream_bytes()) {
  FramePlan p = gather_in_order(maxPayload, acceptedSge - 1);
  // 第一项是已注册 frame header，余项按原字节流顺序。
  post(frame_header(p), p.sources);
  retain_every_source_until_device_safe(p);
}
```

落点及验收不能省略：

1. `WorkRequest` 和 Native 描述符容量冷启动分配；校验设备查询值、实际创建值、所有 `span` 的边界和总长度。payload 上限取 `min(sendChunkBytes, peer RX payload capacity, provider max message - 24)`，还受本地槽容量约束；当前 SEND RX capacity 使用 `min(slotBytes, sendChunkBytes)`。对不同 tseg 的支持单列，不在第一项偷偷放开。
2. `Core::pump` 可跨 part gather，但 frame 顺序和 stream offset 不变；保留每帧每源消费长度。`Flight` 当前单 `Part*` 模型要改，不能只把数组由 2 改为 16。
3. signaled CQE 覆盖的 WR 前缀、同源被多帧引用、partial/unposted/uncertain、close/cancel、最后外部引用分别校验。取消 RPC 不等于 DMA 已停止；uncertain 不重放，不释放相关源。
4. 增加实际 `tx_sges`、`send_frames`、每帧 SGE 分布、直接引用字节、复制原因和 retained source peak。计数区分 measurement delta 与全生命周期。
5. 保留 SGE=2 的对照分支和失败关闭开关。功能通过后再决定默认；不要求一次同时重写 WRITE/READ。

这一步证明传输 gather 是否有效；它尚不能证明减少了应用字段复制。

### 3.2 再把不可变业务字段的寿命纳入通用层

真正接近 Cornflakes 的路径需要业务字段在发送前已经位于可 DMA 的注册池，而且 serializer 能借用字段、传输能持有它。一个可审查的 API 形状如下：

```cpp
// 设计草案。token 不含跨机器裸指针；注册在启动/冷路径完成。
struct RegisteredSlice {
  PoolId pool;
  AllocationId allocation;
  Generation generation;
  uint32_t offset, length;
  ImmutableOwner owner; // 持有到最后一次 DMA/read ACK/外部引用结束
};
enum class FieldDisposition { CopyToRegisteredOutput, BorrowRegistered };

FieldDisposition choose(const Field& f, const Budget& b) {
  if (f.bytes < calibratedThreshold) return CopyToRegisteredOutput;
  if (!canBorrow(f, b)) return CopyToRegisteredOutput; // 输出确切原因
  return BorrowRegistered;
}
```

`canBorrow` 必须证明池/设备/权限域匹配、allocation 仍活着、generation 一致、范围不越界、源不可变，以及引用/描述符预算充足。禁止在该函数中临时注册或申请新大池。普通堆输入保留复制路径；严格模式要求引用而条件不满足时明确失败，不能暗中复制后报“零拷贝”。

共享持有需要独立的只读 TX 引用，不能通过删除 `!isSharedOne()` 来实现。当前 Lease 是独占可写槽的转移模型；直接删检查会破坏回收与修改约束。建议把 **可写 allocation、不可变 slice、单次发送引用、设备安全完成** 分成有类型的状态。多连接引用同一进程池对象也必须计入池引用与关闭退役，不能让任一连接关闭就回收公共对象。

为了保持 Thrift 兼容，第一版仍按 Compact 原字段顺序输出“长度头片段 + 字段片段”，允许额外 SGE；不把所有字段移到消息末尾。后者需要新的 offset-based wire format，应作为另一项协议实验，不混入同线格式优化对照。

### 3.3 最后才评估消除中间 IOBuf/SGA

只有采样证明节点构造、遍历或引用更新占比较高，才增加 `serializeInto(sink)` 类接口，让生成 serializer 直接向预分配的传输描述符 sink 输出。初版可仅为新 benchmark 方法生成代码；公共方法不切换。须比较同一字段策略下“IOBuf 链”和“sink”两条路径，避免把少复制的收益归因给少中间表示。

接收端原位读取也单列：先添加 `list<Buffer>` 与 `list<binary>` 两类等价负载，核对校验成本和 RX 持有时间，再考虑 Frozen/FlatBuffers 之类视图协议。零拷贝发送不自动消除解码、业务访问或校验；两端改协议产生的收益不能称为纯传输收益。

## 4. 负载与成本模型

以下是待验证模型，不是硬件定律。`B` 是总用户字节数，`F` 是逻辑字段数，`G` 是实际参与 gather 的源范围数，`W` 是 WR 数，`R` 是新增发送引用数。

```text
T_copy = T_encode_headers + T_copy(B, cache/NUMA/alignment)
       + T_pool + T_post(W_copy) + T_completion(W_copy)

T_gather = T_encode_headers + T_lookup(G) + T_retain_release(R)
         + T_describe(G) + T_post(W_gather) + T_completion(W_gather)
         + device_cost(G, size_distribution, alignment)

mean_retained_bytes = submitted_rate × E[retained_bytes_per_op × hold_time_per_op]
// 稳态平均驻留量；不是峰值，大小与持有时间相关时不能拆成两个均值相乘。
```

这些项可以重叠，不能把独立阶段中位数相加重建 RTT。判定依据是同条件实测总 CPU/RPC、RTT/尾延迟、吞吐和资源成本，再用局部指标解释方向。`G` 不总等于 `F`：一个字段可能跨页/槽/消息；连续字段可能合并一个源范围；协议头也占 SGE。

| 因素 | 初筛值 | 必须控制的混杂因素 |
|---|---|---|
| 固定 B、改变 F | B=2048 B；F=1/2/4/8/16/32 | 字段等长，均在独立 allocation，避免“多字段”其实是连续子视图 |
| 字段大小拐点 | 64/256/512/1024/4096 B，先 F=4 | 不预设 512 B 胜；跨 frame/SGE 上限点单独标记 |
| 分布 | 等长；1 个大字段+多个 16 B 小字段 | 同总字节和同 schema；后者检验 hybrid，而不是只挑大字段 |
| ownership | 普通 heap；同 owner 注册独占；注册共享只读 | 第三种当前没有公开 API，标记待实现，不能由前两种外推 |
| alignment | 已知合法的 0/1/63 B 内偏移及跨页边界 | 区分注册页对齐与 SGE 数据地址约束；非法偏移应拒绝，不混入性能样本 |
| cache/NUMA | 热重复；大于 LLC 的随机对象集；本地/远端 NUMA | 不把热模板场景当缓存服务对象集；预热/随机种子/CPU亲和相同 |
| 负载 | C1/K1；C64/K4，固定线程预算 | 低负载看基本成本，多连接看资源与调度；不要同时改 busy/timer/线程数 |

首轮先固定网络模式 SEND、同一 timer/shared 配置、同一页型，选择少量 shape；发现候选后再跑 WRITE/READ 和跨机架，不做一开始就全量维度笛卡尔积。64 B 单字段只有很少数据搬运，不能作为否定大字段 SG 的证据；2 MiB 单字符串能暴露复制成本，却无法独自说明多字段描述符成本。

## 5. 最小穿刺与判定标准

“穿刺”在这里指只实现足以判定一个假设的纵向路径；每一步都留对照和明确结束条件。

### 5.1 已交付的 P0 离线程序

本次新增 [ScatterGatherProbe.cpp](../../thrift/transport/urmalab/bench/ScatterGatherProbe.cpp) 与[独立测试](../../thrift/transport/urmalab/bench/test_scatter_gather_probe.py)。依赖仅 Linux、GCC/Clang 的 C++20 标准库；测试另需 Python 3。不下载依赖，不构建 fbthrift/Folly，不使用 URMA SDK/设备，不修改生产 CMake。[本地验证记录](validation/20261026-sg-probe/README.md)：16 项 Release、16 项 ASAN/UBSAN 通过；36 个形状结果和 3 个 CPU smoke 结果留档。

```bash
# 在 fbthrift 仓库根目录执行；输出在 /tmp，不影响正在运行的 RPC 制品。
c++ -std=c++20 -O3 -DNDEBUG -Wall -Wextra -Werror \
  thrift/transport/urmalab/bench/ScatterGatherProbe.cpp -o /tmp/fbthrift-sg-probe
python3 thrift/transport/urmalab/bench/test_scatter_gather_probe.py \
  --binary /tmp/fbthrift-sg-probe

# 每条命令 18 行：固定 2048 B，F=1/2/4/8/16/32，各三策略。
/tmp/fbthrift-sg-probe --matrix --max-sge=2 --no-timing
/tmp/fbthrift-sg-probe --matrix --max-sge=16 --no-timing

# 每条一行：真实 CPU 操作计时；不是网络测试。
/tmp/fbthrift-sg-probe --fields=4 --policy=copy --iterations=1000000
/tmp/fbthrift-sg-probe --fields=4 --policy=gather --max-sge=16 --iterations=1000000
# 保序混合、非对齐及更小对端 RX 容量的确定性检验。
/tmp/fbthrift-sg-probe --fields=4 --ownership=alternating \
  --offset=63 --max-sge=8 --peer-rx-bytes=1024 --no-timing
```

程序把字段切为容量受限的独立 source lease 模型，头固定占一个 SGE；按原流顺序复制或引用，不跨 allocation 越界。`--max-sge=2` 标记 `current_2sge_limit_model`，更大值标记 `planned_multisource_model`；后者是拟议描述符计划，**没有调用 NativeProvider，也没有证明目标设备支持该 SGE 数**。`eligible` 只是输入的合法性模型；程序中的内存仍是普通 `std::vector`，没有真实注册或发送引用合同。此 P0 验证布局与拒绝行为，不验收并发 DMA 的寿命。

真实计时分别执行 `memcpy` 和向预分配数组写描述符；编译器 memory barrier 保留每次迭代的写操作，不是 CPU/DMA 屏障。计时前分配、预触页、预热；输出每迭代 thread CPU ns 和 wall ns。没有复制的策略输出 `memcpy_phase=null`，而不是伪造 0 ns 收益。planner/分配/注册/refcount/编码/post/CQE/DMA 都在计时范围之外，两项时间不能相加后声称 RPC 时延。重复同一工作集也不代表冷对象；本机 CPU 结果不能预测 Kunpeng/UB 网络收益。

例如 P0 可确定性检验 2048 B/32字段：2 SGE 的 gather 是 32 帧/64 SGE；16 SGE 计划是 3 帧/35 SGE；copy-only 是 1 帧/2 SGE。默认 512 B 的 hybrid 会复制这些 64 B 字段。三者重建字节散列相同。这里确认的是发送工作量模型，没有证明谁在目标机更快。

### 5.2 设备和 RPC 验证

| 步骤 | 产物 | 能证明什么 | 不能证明什么 |
|---|---|---|---|
| P0 本地形状验证，已交付；真实寿命测试待后续实现 | 上述独立程序、字节流/范围/阈值/SGE/分片单测；接入 Core 前另补 FakeProvider 取消/共享/uncertain 测试 | 当前已证明离线布局保序、拒绝行为与描述符上界；可实际测两类 CPU 操作 | 真实引用回收、并发 DMA 安全、NIC 是否更快、URMA 阈值、端到端收益 |
| P1 双机 transport SG | 固定 B/F 的 copy-only、同 owner gather、hybrid；capability/计数终端摘要 | NIC gather 与 WR 数变化的综合效果及有效范围 | 生成序列化免复制、真实 KV 对象寿命收益 |
| P2 双机 RPC 同线格式 | 新 `scatterCpu` / `scatterEvb` 方法，字段数/分布可配；两端字节和内容验证 | fbthrift 流程中字段借用的效果，线程交接对结果的影响 | 新 wire format、通用多语言兼容、Redis 无修改接入 |
| P3 对象生命周期与真实访问 | 共享注册 KV value，读多/读写混合、热/冷工作集、替换与关闭 | 有实用价值的成本/内存/尾延迟取舍 | 未测试应用均能获益 |

P1/P2 必须至少有三个公平对照：`copy-only`（仍直接写注册最终输出）、`gather-only`（仅合法输入）、`hybrid`（明确阈值与段预算）。不得把普通 heap→注册 staging 的较差路径作为唯一基线；当前已优化的注册输出是必须保留的基线。

先跑 2–3 个预计最能区分方案的 shape，交错顺序、相同制品下至少 3 次重复；若范围重叠，不宣称稳定提升。候选形状再增加重复并覆盖大小两侧反例。每组输出一条概览和有限的诊断行即可：

```json
{
  "identity": "binary/config hashes",
  "shape": {"total_bytes": 2048, "fields": 4, "field_bytes": 512},
  "ownership": "same-owner-registered-exclusive",
  "policy": "copy|gather|hybrid",
  "capability": {"queried_sge": 0, "accepted_sge": 0},
  "measure": {"success": 0, "errors": 0, "qps": 0, "rtt_mean_ns": 0,
              "p99_upper_ns": 0, "cpu_ns_per_rpc": 0},
  "transport": {"wrs": 0, "sges": 0, "cqes": 0,
                "copied_bytes": 0, "retained_peak_bytes": 0},
  "fallback_reasons": {},
  "scope": "所有计数应标注 measurement delta 或 lifecycle；此对象仅为格式示例"
}
```

对一个方案有说服力的最低证据链是：输出内容相同→实际源/SGE路径命中→复制或 WR 减少符合设计→同 CPU 预算的吞吐/RTT 或 CPU/RPC 改善→小字段/高碎片/共享/池紧张时退化边界被记录。单独证明 `memcpy` 少了、QPS 高一次或库 microbench 纳秒数下降，都不够。只有出现解释不了的 CPU/时延差额时，对该 shape 追加一次配对 app/record；无需重新打印整个历史全景。

闭环负载能比较给定 C/K 的效率，但不能证明相同外部到达率下排队尾延迟改善。对最终候选补一个带计划发送时间的固定到达率实验，分别报告计划到完成和实际提交到完成；否则客户端降速会掩盖排队。吞吐收益也要检查请求/响应是否同样处理全部字段，避免通过减少业务访问产生假收益。

## 6. 为什么此时不直接替换为 Cornflakes

现有工程的优势是已经具备 Rocket 服务、生成接口、注册输出、双机工具和分层证据。整体替换会同时改变 wire format、对象模型、分配器、事件循环、可靠传输和服务端调度，无法回答“URMA SG 本身收益多少”。作者源码也不是可直接链接的 URMA provider；其自定义 NIC datapath、Rust 对象和 C bindings 不等于 fbthrift AsyncTransport 插件。

应先把可复用内容落在通用 core/native：已注册只读 slice、固定容量帧计划、多源完成寿命和精确计数。Folly/IOBuf 和 Redis reply-chain 分别做 buffer bridge，协议字段选择由 codec/application 决定。Redis 可借鉴注册对象与多段回复，但更新/释放/复制写时内存关系需遵循自己的对象与 fork 语义；不能把“C++ 层有租约”当成 Redis 已可使用的证据。[独立交付边界](32-independent-urma-sdk.md)

目前应应用的是可检验的切分和测量合同；直接开放任意共享 buffer、盲用 512 B 阈值、只改 SGE 数组、以当前 64 B timer 结果外推 SG 性能，都缺少必要的安全或测量前提。
