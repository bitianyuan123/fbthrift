# URMA 内存分配、大页与失败回退

当前操作见[19.Y](19-performance-diagnostics-workflow.md#y-evb-and-descriptors)。
2026-10-27新增总描述符池：Core的Part按连接txSlots预分配，Operation保存固定地址环中的区间；
adapter的staging lease按txSlots建立有界链池，Pending只持有链首/数量。元数据由
`O(maxWrites × maxParts)`降为`O(txSlots + maxWrites)`，maxParts仍限制单写分片数。
这不改变注册数据池或每连接TX/RX配额，不新增热路径分配/注册；不足明确拒绝。
1055目标仍是旧a8cb，实际RSS和性能收益待新制品复验；源码/寿命边界见[59章](59-20261027-y-dispatch-and-transport-cost.md)。

本页其余部分解释大页配置、分配证据和专项测试。HugeTLB与普通堆描述符分别记账。

## 1. 选择分配模式

| 模式 | 行为 | 使用场景 |
| --- | --- | --- |
| `system` | 使用 `posix_memalign`，注册地址保持 4 KiB 对齐 | 现有行为对照；代码和 CLI 的默认值 |
| `prefer_hugetlb` | 先申请显式 HugeTLB；不可用时记录原因并用普通内存继续 | 推荐业务接入与日常功能验证 |
| `hugetlb` | 必须取得显式 HugeTLB，失败则终止本次资源创建 | 大页专项功能验收、严格性能对照 |

**回退改变内存分配方式，不改变 URMA 传输。** 普通内存仍由同一 Native provider 注册，SEND / WRITE_IMM / READ 的协议、权限和数据校验照常执行。大页申请成功也不代表注册或业务收发成功，仍须通过原有双端验收。

`system` 是“未强制显式大页”，不保证所有物理页都是基础页：Linux THP 策略可能影响普通分配的实际映射。若要比较“纯基础页”和大页，另需控制并记录 THP，不能仅看模式名。[Linux THP 文档](https://docs.kernel.org/admin-guide/mm/transhuge.html)

双机入口使用以下参数，自动传到两端所有 URMA 用例；TCP 对照保持普通模式：

```text
--urma-memory-mode prefer_hugetlb
--urma-hugepage-bytes 0
```

直接运行 server/client 二进制时，两端对应使用下划线形式：

```text
--urma_memory_mode=prefer_hugetlb
--urma_hugepage_bytes=0
```

本功能属于原生 fbthrift URMA transport，不是历史 UBSocket 的环境变量配置。

页大小为 0 时，实际执行入口读取 server1 的 `/proc/meminfo` 默认 HugeTLB 大小，并把已解析尺寸传给两端；不会固定猜成 2 MiB。直接运行二进制则由各进程解析其本机默认值。需要严格指定相同尺寸时，在双机入口给出字节数；仅生成严格大页计划而不访问主机时，也必须明确尺寸。普通模式要求页大小为 0。

## 2. 哪些失败允许回退

`prefer_hugetlb` 对以下情况回退：默认大页尺寸无法取得、映射向大页取整后超过预算但普通布局仍在预算内、HugeTLB `mmap` 或后续预填页返回可恢复错误。输出包含原因、errno、请求尺寸和实际分配结果。每进程打印前 8 次回退及 1 条抑制提示，避免反复建链刷屏；每个已生成的连接/池汇总仍记录实际分配。

以下情况保持失败：非法模式/页大小、长度溢出、有效布局本身超过预算、普通分配也失败、失败映射无法清理，以及后续 provider 注册/建链/传输错误。不把已有 `register_exported_window` 错误解释为“大页不足”，也不通过回退隐藏它。

回退在注册之前完成。已交给硬件的内存不会在运行中改成另一种分配，也不会搬移仍被 IOBuf 或 DMA 使用的地址。

## 3. 代码与资源管理

| 实现入口 | 职责 |
| --- | --- |
| [ArenaMemory](../../thrift/transport/urmalab/ArenaMemory.cpp) | 解析页大小，校验长度，申请/触页，记录回退；move-only RAII 管理分配 |
| [Core](../../thrift/transport/urmalab/Core.cpp) | 私有连接 arena；将内存交给 provider，保留原注册范围和生命周期 |
| [ProcessMemoryPool](../../thrift/transport/urmalab/ProcessMemoryPool.cpp) | 整个进程池只申请一块；窗口切片仍按原布局分配 |
| [TransportConfig](../../thrift/benchmark/transport_lab/TransportConfig.h) / [UrmaMetrics](../../thrift/benchmark/transport_lab/UrmaMetrics.h) | CLI、真实分配信息与 JSONL |
| [双机入口](../../tools/fbthrift-build/run-server1.sh) / [分析器](../../tools/fbthrift-lab/analyze.py) | 两端主机/NUMA 大页清单、参数传播、严格验收和实际模式分组 |

设有效布局长度为 L、所选大页为 H：HugeTLB 映射长度为 `ceil(L/H)*H`。使用 `MAP_PRIVATE|MAP_ANONYMOUS|MAP_HUGETLB` 及尺寸选择位，让内核提供对齐基址；释放时使用原始基址和完整映射长度调用 `munmap`。普通分配使用 `free`。申请和触页在准备阶段完成，不在正常消息收发热路径反复执行。[Linux mmap 手册](https://man7.org/linux/man-pages/man2/mmap.2.html)

映射成功后先对完整映射调用 `MADV_POPULATE_WRITE`，将预填页失败作为可处理的错误返回；失败时释放整块映射，优先模式记录后回退，严格模式报错。旧内核或编译头文件不支持该能力时，也按这一路径处理，不退回可能在首次触页时 SIGBUS 的直接写入。预填页成功后再清零有效区域。这不是系统 OOM 或硬件故障下的进程存活保证。[Linux madvise 手册](https://man7.org/linux/man-pages/man2/madvise.2.html)

向大页取整的尾部只计入分配预算，不扩大 `MemoryRegion` 的有效长度、远端导出权限、RX 窗口或 SGE。WRITE_IMM 的 RX 注册起点仍采用已修复的 4 KiB 权限对齐；不把每个消息槽都填充到一个大页。详见[注册对齐与 ARM 页大小](14-v2-transport-and-validation.md#1411-注册对齐arm-页大小与大页)。

私有连接检查 `Config.maxArenaBytes`；进程池检查 `PoolConfig.maxBytes`，HugeTLB 均按实际取整长度检查。池的 `capacityBytes` 和连接的 `reservedBytes` 保持有效容量原口径，新的 `arena_mapped_bytes` 报告实际申请长度。普通分配该字段是申请字节数，不包括 libc 元数据/页取整，也不是 RSS。

内存释放必须晚于设备安全退休和应用 lease 归还。设备退役状态不确定时，沿用原有隔离/保留规则；不能仅因析构或出现错误就 `munmap`。进程池释放由共享所有权与窗口/槽占用共同约束。此改动不改变线协议，不要求两端采用相同分配方式；严格性能比较才要求分组清楚。

## 4. 当前双机如何准备和检查大页

日常使用 `prefer_hugetlb` 不要求改系统配置。入口自动生成 `memory-preflight.json`，以及对端 `peer-preflight.json` 中的 `memory`；包含基本页、默认/选择的大页尺寸、全机与指定 NUMA 节点的计数。运行采集的 host snapshot 同样包含大页信息。

当前入口将 server1 绑定 NUMA 1、agent1 绑定 NUMA 0。大页取自内核页池并受进程内存策略约束；代码没有自动选择 NUMA 节点或预留系统大页。ARM 支持的尺寸取决于内核及基本页配置，先看实际系统清单，再选择尺寸。[ARM64 HugeTLB 文档](https://docs.kernel.org/arch/arm64/hugetlbpage.html)

要在两端人工查看清单，可分别执行这段只读命令：

```bash
python3 -B - <<'PY'
import os, socket
from pathlib import Path
print('HOST', socket.gethostname(), 'BASE_PAGE_BYTES', os.sysconf('SC_PAGE_SIZE'))
for line in Path('/proc/meminfo').read_text().splitlines():
    if line.startswith(('HugePages_', 'Hugepagesize:', 'Hugetlb:')):
        print(line)
for node in sorted(Path('/sys/devices/system/node').glob('node[0-9]*')):
    for size in sorted((node/'hugepages').glob('hugepages-*kB')):
        print(node.name, size.name, {p.name: p.read_text().strip()
              for p in size.iterdir() if p.name in ('nr_hugepages','free_hugepages','surplus_hugepages')})
PY
```

强制大页验收前，按最大并发分配计算每个 NUMA 节点需要的页数。私有模式对同时存活、预备及尚未退休的 arena 分别取整后相加；共享池对每个池取整一次，另计其他进程的占用。管理员可通过对应节点、对应尺寸目录的 `nr_hugepages` 配置目标总数；不要用其他基本页/大页配置的固定数值。运行时增加大页可能受碎片影响，写入后应读回实际数量。系统配置不是本工具自动执行的一部分。[Linux HugeTLB 管理说明](https://docs.kernel.org/admin-guide/mm/hugetlbpage.html)

空闲计数只是一瞬间的全局信息，不能保证后续分配；反之空闲为 0 时可能允许 surplus 分配，入口不据此直接拒绝。最终以分配器结果为准。强制模式会拒绝主机不支持的所选尺寸；优先模式可以继续并记录回退。

## 5. 如何确认成功、如何做性能对照

在[操作指南第 4 步](16-two-host-workflow.md#4-查看是否通过性能怎样)的输出中，观察每组 `parameters.observed_arena_memory`：包含 client/server 实际模式、实际页大小、有效布局和分配字节数。分析器按这些值分组；不同页类型或混合分配不会合并为同一个大页结果。

详细记录在每个用例的 `client/client.jsonl`、`server/server.jsonl`。`transport_summary` 以及启用共享池后的 `process_pool_snapshot` 包含：

| 字段 | 含义 |
| --- | --- |
| `requested_memory_mode` / `requested_hugepage_bytes` | 配置的分配要求；直接二进制可保留自动尺寸 0 |
| `memory_mode` / `hugepage_bytes` | 实际分配；普通分配页大小为 0，显式 HugeTLB 为真实尺寸 |
| `arena_logical_bytes` / `arena_mapped_bytes` | 有效布局与实际申请长度；共享池是整池，不能按连接相加 |
| `memory_fallback_reason` / `memory_fallback_errno` | 回退原因及系统错误码；预算回退没有系统错误，errno 为 0 |

`prefer_hugetlb → system` 且记录完整时，功能可以通过；`hugetlb → system` 或缺少必要证据不能通过大页验收。资源创建之前失败时可能没有 transport summary，查进程 stderr 的申请/注册错误。大页信息不能取代 URMA 模式、业务成功数、字节数、两端退出与关闭验收。

性能实验先固定负载、CPU/NUMA、轮询、共享池开关和制品；分别运行 `system` 与 `hugetlb`，先通过完整功能，再执行相同的重复性能矩阵。重点比较准备/建链耗时、成功 QPS、平均/P99 时延、双端 CPU 与实际内存；必要时采集 TLB/page-walk 事件。大页可能减少地址翻译工作，也可能增加预留内存和准备成本，收益需实测。`prefer_hugetlb` 用于观察业务可用性时，额外报告回退数量和两端实际分配组合。

## 6. 当前验证边界

软件回归覆盖申请失败回退、映射成功后预填页失败清理与回退、严格失败、对齐/取整/预算/溢出、私有与共享池分配、正常释放与不确定 DMA 退休保留、参数传播和分析拒绝假大页证据。分配器使用受控系统调用替身验证大页成功路径；开发机没有预留 HugeTLB 页或 UB 设备，不能把这些测试当作原生 ARM 大页注册成功。

目标环境还需完成 SEND / WRITE_IMM / READ 在三种模式下的功能验收，共享/私有池、重连、异常清理，并记录运行期 `/proc/<pid>/smaps` 的显式大页映射证据。先用优先模式推进功能；要宣布大页性能收益，另跑严格模式并核对两端实际分配。
