# URMA 三层性能基线：现有工具、计量口径与最小补齐范围

核对日期：2026-10-26，Asia/Shanghai。fbthrift 初次源码审计 checkout `8e5285562ca0c783f877d6c125236747e014b6f7`；本机 UMDK `adcf6e5c624a633aeff9df423c3458c822a55e28`；Redis `d06076e7ac125b41bf938220af15cf0238be37af`。审计 checkout 不是目标性能制品：K轮运行时来源为`6dec0c5aa90b402e1c0e4b87cbb129ac4058f4a5`，L轮两端二进制SHA与K相同；[42章](42-20261026-k-results-and-baseline.md)与[44章L轮结果](44-20261026-l-baseline-results.md)分别保存两轮身份、配置及成绩。本次更新依据已回传的1030-002及1040-003终端；1040只是读取原件后完整打印，没有另行启动负载。

**1421已补齐N，RPC v1冻结完成。** [综合分析48](48-20261026-baseline-v1-and-bottlenecks.md)与
[冻结文件](baselines/fbthrift-urma-rpc-v1.json)固定L完整48次；K调优、M/N诊断及SDK分别记账。
N的tool-default原语18项完成，SEND64 t_avg中位1.80µs，READ/WRITE64KiB为3.67/2.87µs；
大块带宽重复性较好。SEND64三次argv/实际配置一致，吞吐仍相差10.71倍，不能冻结为稳定小包容量。
当前[19.O](19-performance-diagnostics-workflow.md#o-baseline-v1)只选做原参数SEND三次资源诊断；
不重跑SDK18项、RPC48项或TCP record。1250显式order3的bind故障仍保留；实际默认order未知。
Core规范双机benchmark尚未交付，RPC v1不是三层全部完成的声明。

## 1. 能直接复用什么

| 层 | 已有可执行能力 | 当前不能声称具备的能力 |
|---|---|---|
| SDK/device 原语 | UMDK `urma_perftest` 的 SEND/READ/WRITE latency、bandwidth；有批量、完成频率、JFCE、SGE 选项 | 本机源码不证明现场工具同版；perftest 不包含当前 Core 信用/IOBuf/Rocket；`--sge_num` 不等于 Cornflakes 对象工作负载 |
| Core/adapter | core/native 独立 SDK、FakeProvider/NativeShim、stream_consumer 功能例子、P0离线 SG probe | 尚无本组件规范双机吞吐/RTT/CPU 对照工具；NativeLoadTest 是 shim ABI/失败路径测试，不是设备压测 |
| RPC | TransportLab双机runner及独立诊断层；K完成31项功能和6次control；L完成16条件×3次，1040已完整回传48次数值、零省略 | 历史混制品/跨窗口数据不能合成同版基线；64 B SEND timer成绩不能外推多字段SG；完整RPC结果不代替SDK或Core层测量 |
| Redis 经验参照 | 独立 `urma-transport-bench` 与 `transport_compare.py`，固定字节 request/reply，copy/registered TX 和 copy/borrow RX | 它测 Redis 自己的 stream/provider，不能充当 fbthrift Core 的结果；两项目的协议、CQ、复制与线程合同不同 |

源码定位：

- UMDK [命令与参数](../../../umdk/src/urma/tools/urma_perftest/perftest_parameters.c)、[计时与 WR 构造](../../../umdk/src/urma/tools/urma_perftest/perftest_run_test.c)、[设备能力与资源](../../../umdk/src/urma/tools/urma_perftest/perftest_resources.c)、[中文用户手册 §6.4.1](<../../../umdk/doc/ch/urma/URMA User Guide.ch.md>)。
- Redis [transport_bench.c](../../../redis/tools/urma/transport_bench.c)、[transport_compare.py](../../../redis/tools/urma/transport_compare.py)、[分层测量约定](../../../redis/docs/urma/operations/layered-measurements.md)、[perftest 旧证据边界](../../../redis/docs/urma/operations/perftest.md)。
- fbthrift [SDK](../../thrift/transport/urmalab/SDK.md)、[stream_consumer](../../thrift/transport/urmalab/examples/stream_consumer/main.cpp)、[benchmark 负载](../../thrift/benchmark/transport_lab/README.md)、[计量边界](../../thrift/benchmark/transport_lab/measurement-reference.md)。

本机没有可用的`urma_perftest`或UB设备验证结果，但L轮已经确认两端目标工具存在：server为`/usr/local/bin/urma_perftest`，client为`/usr/bin/urma_perftest`，均133256字节、SHA256为`3bafd1548899a3e9fc2d8d5de85ef131945811bac3f8f072bc2e7558a8f67724`。同hash证明这两个文件内容相同，不证明与本地UMDK同版。优先复用现有工具，不因帮助查询失败升级liburma、切换驱动或全量安装UMDK。若以后必须自行构建perftest，要选与目标对应的源码和现有库，保留独立文件名；Redis的[context探针构建说明](../../../redis/tools/urma/patches/PERFTEST-CONTEXT-PROBE.md)展示了只编译工具、显式链接core/common的方法，但带context诊断的制品不用于正式性能成绩。

## 2. 已完成的能力探针与结果解释

已新增[urma_baseline_probe.py](../../tools/fbthrift-lab/urma_baseline_probe.py)。依赖Python 3.9+标准库；本机/目标分别执行，不由工具SSH。L轮两端顶层`--help`/`--version`均以255退出，输出`Input command invalid`和命令列表；旧探针误把命令列表当成选项帮助，不能据此判断选项不受支持或设备不可用。

修正后先查询顶层；仅遇到完整的明确命令拒绝时，分别追加一次固定`send_lat --help`/`send_lat --version`。允许的argv只有这四种形状，不接受额外负载、设备参数。参考源码中，这两个子命令形式在参数解析时退出，早于网络连接、context创建和内存注册；源控制流与回归见[L轮验证](validation/20261026-l-probe/README.md)。1106已执行兼容分支并返回完整选项帮助；当前无需重复本节命令。版本查询明确不支持，重新分类为unsupported，保留原argv、退出255和原文，版本身份仍unknown。

```bash
cd /home/bty/dev_fbthrift
python3 tools/fbthrift-lab/urma_baseline_probe.py \
  --binary urma_perftest --device bonding_dev_0 --eid-index 0
```

1106已在server1与agent1各执行一次并返回各一行JSON；本节命令仅供以后环境变化时复查。工具输出：实际路径/SHA256、版本原文、命令退出码、所需选项的帮助声明、有限设备属性及EID。正常查询两个帮助进程，兼容分支最多四个；每个最多5秒、64KiB捕获，仅打印相关选项行与有界诊断。`Options:`节及真实选项定义存在时才认定`option_help`，仅命令列表为`command_list`、所有未见选项保持`unknown`。`inventory_complete`只表示这些读取完成，**不表示SDK版本匹配、设备通信通过或性能通过**。

版本`content_status=recognized`表示参考源码格式的版本字符串，`undefined`表示精确匹配未定义版本提示；两者的`reference_source_match`都为`unknown`。信号退出、loader/error、未知输出、读取不完整分别标记`signal/error/unrecognized/incomplete`。明确拒绝`--version`且附完整帮助时为`unsupported`，仅当诊断前缀无loader等真实错误才接受；版本身份仍未知。仅返回命令列表或不明帮助时保持未知；`readout_summary`把选项帮助可用与版本身份未知分开，`device_communication=not_tested`。帮助查询非零退出不自动解释为网络或设备故障。

L轮两端`/sys/class/ubcore/bonding_dev_0`均报告：JFS SGE13、remote SGE31、JFR SGE4，`max_msg_size=65536`，READ/WRITE上限各268435456字节；另一个uburma目录缺失属性不抵消已读取条目。真实context/provider接受的能力还需后续资源创建确认。`advertised`只表示帮助中有这个选项。探针不把perftest SHA当作运行时UDMA/ubagg/liburma的身份；运行库仍使用已有采集的实际路径和哈希核对。

初版[19项验证记录](validation/20261026-urma-baseline-probe/README.md)保留历史；[L轮25项测试](validation/20261026-l-probe/README.md)新增命令列表、固定fallback及1030两端输出重分类回归。本机缺少perftest时返回`binary_unavailable`、退出2，与目标已存在工具及目标设备是否可用是不同问题。

## 3. 原语测试有哪些容易误读的地方

下表是上述 UMDK SHA 的源码行为。目标工具未证明同版时，先保留原始表头/数值和工具身份，不自动套用换算。

| 项 | 核实位置与行为 | 报告要求 |
|---|---|---|
| `send_lat`、`write_lat` | `print_lat_report` 用相邻发送时间戳差，并除以 2 | 报为该工具定义的半往返估计，不命名完整 RPC RTT |
| `read_lat`、`atomic_lat` | 同函数的 `rtt_factor=1` | 不再次乘/除2；与SEND latency口径不同 |
| 尾部统计 | 迭代模式排序后从统计数量中去掉最大两个值；打印 max 索引与原全部样本最大值也不等同 | 保留算法身份；不能称为全样本P99/最大值或直接对比RPC直方图 |
| duration latency | 只打印平均及 pps | 不能凭此构造 P99 |
| `-D 10` 窗口 | 本版`update_duration_state`/`catch_alarm`用整数秒：`10/4=2`秒预热、`10/2=5`秒测量、`10/4=2`秒收尾 | 名义阶段共9秒，另有建链及调度延迟；BW分母用`tcompleted-tposted`对应的实际cycles时间，不用10秒或硬编码5秒 |
| bandwidth | 平均值由发送/完成窗口和操作字节数计算；peak 搜索子窗口 | 基线加 `-N`，主要读 average/MsgRate；峰值不是应用持续吞吐 |
| 单位 | 本版 `PERFTEST_BW_MB=0x100000`，显示却为 `MB/sec` | 保留原标签；确认源码相符后另列换算，不仅凭表头猜单位 |
| `-Q` | `--cq_mod`，选择每若干完成产生 CQE | 不是硬件通知合并周期，更不是每RPC的CQE数 |
| `-l/-r` | JFS/JFR post list 长度，受深度和整除关系约束 | 批量 post 和一条 WR 的 SGE 数分别记录 |
| `-e` | 使用 JFCE 的等待/重臂路径；不加时主要循环poll CQ | 不是本工程 adaptive timer；driver是否仍产中断另外观测 |
| 大包 `-Q` | 非event大消息设置多完成合并时会给出计算精度告警 | 首次大块BW用 Q=1，保留告警和最终有效配置 |
| `--sge_num` | size须可整除；本版 source SGE 地址是同一缓冲的连续等长切片 | 可检查设备/SDK描述符成本，不能代表随机分散字段、refcount或mixed ownership |
| CTP SEND大小 | 参考perftest与[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp)限制CTP SEND≤4096字节 | 不把sysfs的`max_msg_size=65536`当成CTP许可；Core的24字节头包含在4096内。READ/WRITE分别使用其操作上限，不套用SEND上限 |

`--seg_pre_jetty` 是按 Jetty 分配 segment 的开关，**不是 SGE 数量**；不能因手册某处简写“sge个数”而混用。选项解析以 `perftest_parameters.c` 为准。工具有可能调整 CQ depth、inline、priority 等值，保存实际打印，不能只留启动 argv。

## 4. 最小 SDK 基线：六个条件，各三次

以下是原18次计划及复现命令。首个SEND_LAT/64B在bind阶段失败，无成绩；旧explicit-ol暂停，1250已定位order参数路径差异；按[19.N](19-performance-diagnostics-workflow.md#n-next)显式使用tool-default新合同。1106帮助已齐，1040已补齐RPC数值，不重复查询或负载。原语首轮只回答：当前原语是否正常、小SEND的完成/发送能力、大READ/WRITE的完成/带宽能力。暂不扫描所有深度、batch、页型、JFCE/忙轮询组合。

| 条件 | 消息字节 | 关键参数 | 用途 |
|---|---:|---|---|
| `send_lat` | 64 | `-n 10000 -T 1 -R 512 -C 1024 -l 1 -r 1 -Q 1` | 低在途SEND参考，不含RPC |
| `send_bw` | 64 | `-D 10 -T 64 -R 512 -C 2048 -l 16 -r 16 -Q 16 -N` | 小消息发送/完成能力 |
| `read_lat` | 65536 | `-n 10000 -T 1 -R 512 -C 1024 -l 1 -r 1 -Q 1` | 单个READ完成参考 |
| `write_lat` | 65536 | 同上 | 工具WRITE半往返参考，不含应用消费信用 |
| `read_bw` | 2097152 | `-D 10 -T 16 -R 512 -C 2048 -l 1 -r 1 -Q 1 -N` | 大块READ持续带宽 |
| `write_bw` | 2097152 | 同上 | 大块WRITE持续带宽，非应用WRITE_IMM协议 |

这些深度和大小是候选基线配置，须由目标能力接受；不接受则记录原因并修订条件，不能静默缩小后沿用同一结果名。三次是重复性初筛，不是统计显著性承诺。不同轮次交换条件顺序，两端必须顺序一致。1106静态上限覆盖本表配置，实际创建/通信由第一对进程验证；任一失败即停止后续项。

下面是已核对语法的**单个条件双端命令**，沿用历史已出现的设备/EID/CTP/地址及CPU/NUMA集合，仅用于明确执行形状。server使用CPU48–51/NUMA1，client使用CPU0–3/NUMA0；这是允许调度的核集合，不表示perftest创建四个工作线程。端口占用、拓扑与设备对应关系须在当次空闲环境核对；`numactl`必须已安装，缺失即停止，不静默退化为不绑核/不绑内存。先启动 server，再在 agent 启动 client；不要用额外 TCP 连接探测 perftest 的唯一控制端口。

server1：

```bash
urma_baseline_bin=$(command -v urma_perftest) || exit 1
urma_numa_bin=$(command -v numactl) || exit 1
urma_case=(send_lat -s 64 -n 10000 -T 1 -R 512 -C 1024 -l 1 -r 1 -Q 1)
urma_endpoint=(-d bonding_dev_0 --eid_idx 0 -p 1 --ctp -J 1 -I 0 --order_type 3 -P 22115)
timeout --kill-after=5s 90s "$urma_numa_bin" --physcpubind=48-51 --membind=1 \
  "$urma_baseline_bin" "${urma_case[@]}" "${urma_endpoint[@]}"
```

agent1：

```bash
urma_baseline_bin=$(command -v urma_perftest) || exit 1
urma_numa_bin=$(command -v numactl) || exit 1
urma_case=(send_lat -s 64 -n 10000 -T 1 -R 512 -C 1024 -l 1 -r 1 -Q 1)
urma_endpoint=(-d bonding_dev_0 --eid_idx 0 -p 1 --ctp -J 1 -I 0 --order_type 3 -P 22115)
timeout --kill-after=5s 90s "$urma_numa_bin" --physcpubind=0-3 --membind=0 \
  "$urma_baseline_bin" "${urma_case[@]}" "${urma_endpoint[@]}" -S 76.53.151.39
```

运行其他条件时，仅按表替换两端相同的 `urma_case` 数组，如 `urma_case=(read_bw -s 2097152 -D 10 -T 16 -R 512 -C 2048 -l 1 -r 1 -Q 1 -N)`。`-I 0` 排除小消息inline与注册DMA路径混淆；`-p 1` 是RC，不是priority；`--order_type 3` 是OL。这些命令不主动切换bond mode，实际bond模式仍须保存。实际运行如出现timeout，两端要分别核对退出状态，不将单端返回提示符当成另一端已停止。

上面的 90 秒是每端进程保护上限，包含等待对端/建链/测量/收尾；不是测量时长。六条件三次共18对进程。带宽九对配置 `-D 10`，参考源码的每次名义阶段为2秒预热+5秒测量+2秒收尾，其BW使用实际时间戳窗口；其余九对按次数结束，不能据此承诺整个执行恰好90秒。若开始自动执行，应由已校验双机runner管理本次拥有的PID、stderr和期限，不直接用 `pkill` 清理或无限重试。

## 5. SG 专项怎样接在基线后面

先保留上述基线，再只加固定2048B SEND_BW的`--sge_num 1/2/4`三个条件，两端固定相同的`-D 10 -T 64 -R 512 -C 2048 -l 16 -r 16 -Q 16 -N`；2048能整除这三个值且低于CTP SEND4096上限。原设计的8已由L轮JFR SGE4读数排除，不执行超限8后把拒绝当成性能0。仍须目标帮助声明支持选项、实际context接受配置后才执行。

本版`check_dev_cap`同时校验`max_jfs_sge`、`max_jfr_sge`、`max_jfs_rsge`；同一参数还用于RX及READ/WRITE的remote SGE构造。因此现有perftest的共同上限为`min(13,4,31)=4`，不等于独立TX gather上限为4。将来TX多源、RX连续缓冲若分别配置，要按独立合同验证TX13与接收容量。此处对照中双端TX/RX描述符一起变化，不能独立归因于TX gather。

这里显式固定`-r 16`：本地参考源码的`run_send_bw`在`jfr_post_list==1`且小包条件下，重投后调用`increase_loc_addr(local_sge, ...)`只更新一个SGE地址，多SGE的地址推进存在疑似重叠风险，需要独立验证；不能仅据本地源码断言目标版本有此bug。固定r16绕开该分支，不代表其余SDK数据正确性已经通过验证。

它仍然不是 Cornflakes：参考工具使用连续切片，没有独立对象的随机地址/引用计数/冷数据工作集，也没有 Thrift 字段头和RX view寿命。后续由[40章P0/P1/P2](40-cornflakes-scatter-gather-probes.md)把连续与分散源、copy/gather/hybrid、ownership和实际WR对应起来。基线与穿刺共用身份/配置记录，不共用未经证实的收益结论。

## 6. Core/adapter 层需要补什么

建议下一件独立可交付物是 `urmalab_stream_bench`（**设计名称，当前没有此命令**），分别提供直接Core owner和Folly adapter两种驱动，使用同一生产Core/Native/注册池和Endpoint交换。请求/响应内容固定、带sequence，先建立连接和预热，再统一measurement window，最后排空并打印退役证据。最初只做SEND，验证测量合同后加WRITE_IMM/READ。

```cpp
// 拟议测量边界；不是现有可调用接口。
prepare_and_connect_outside_measurement();
warmup();
start_measurement();
while (within_window()) {
  submit_until_global_inflight_limit(); // C总在途、K连接、owner数分别定义
  drive_production_progress_policy();
  complete_only_after_full_response();  // write callback不是request completion
}
stop_new_submissions();
drain_and_report_cohort();
report_final_leases_and_retirement();
```

必须输出实际frame/WR/SGE/CQE、直接引用/复制字节、poll/arm/event/timer、池命中与retained peak；同窗CPU/RPC、RTT和错误。线程/affinity、page/NUMA、C/K、验证强度与RPC样本对齐，仍不做“RPC RTT减Core RTT=编码时间”。直接Core与adapter的差异也包括事件循环及回调安排，应靠同层开关对照和打点解释。

Redis的现成L1可复用**测试合同与runner设计**。其真实源接口`--send-mode registered`限制pipeline=1并需预配TX pool，`--receive-mode borrow`是在owner同步消费RX后释放；`--event-mode direct|aggregate`不是busy CQ模式。`transport_compare.py`现有执行为本机双进程，不应虚构远端host参数后称双机。若要在两台机直接复现Redis路径，分别启动`urma-transport-bench --role server/client`，保留其原schema与版本，不伪装成fbthrift Core测试。

## 7. 一键流程与低输出合同

当前只读探针、RPC runner/紧凑打印器以及SDK18对自动编排器均已交付；1106选项核对已完成，
[本轮30项探针与8项证据回归](validation/20261026-m-probe/README.md)保留版本不支持的准确解释。
SDK order诊断已在1250完成，Core规范双机benchmark尚未交付。L48次、M.1的31功能+12control及终端已齐；
N原语18项及TCP两次record、1421补打印均已完成。当前[19.O](19-performance-diagnostics-workflow.md#o-baseline-v1)
离线核验RPC v1，并选做原参数SEND_BW三次资源诊断；新增工具`--case send_bw --sample-resources`，
不重跑M/L/N或全景profile。资源观察窗不等于原语有效测量窗，不能换算CPU/operation。

后续完整入口的设计仍为：`inventory → 原语功能与六条件control → 已实现的Core对照 → RPC固定control → summary`。这不是要求将已经完成的L轮从头重跑；各层独立保留身份与执行状态。未实现的层输出`not_implemented`；能力不匹配输出`unsupported/unknown`；失败保存原件并停止真正依赖该结果的步骤，不补零；SDK建链失败不应阻断独立RPC功能验证。对每个实验重复记录身份与有效窗口即可，不每轮重印完整help/系统清单。

终端仅需：两端身份/能力各一条；每轮条件、实际参数、退出/错误和原始统计表一条；每条件三次的中位/范围一条；缺失/省略及结束记录。原始stdout/stderr和制品身份留在目标；对版本/警告/异常行完整打印，对正常长日志限量并声明省略。每个数字注明 `perftest half-RTT / local completion / stream RTT / RPC RTT / tool average BW`，不要统一改叫“网络时延”。

如果固定control出现回退或形状反常，才在该条件增加一次app/record，必要时再补相同窗口的PMU/BPF。这样基线能支撑每次优化的回归判断，也能为SG等穿刺提供可信对照，而不是又一次不可归因的大矩阵。
