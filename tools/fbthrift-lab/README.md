# fbthrift TCP / URMA 测量工具

当前执行[19.X](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#x-causal-attribution)：
1009已完成57对及有限打印。保持a8cb二进制，先保存匹配ELF，再做C256 app/record和C64 CPU/EVB定点对照。
`--phase reply-dispatch --reference-control CAPACITY --point capacity-c64 --output NEW_DIR --execute`
先4次字节验证，再12次交错control；只改变实际method，保持SHA、绑核及资源，复用既有标准门禁。
后续app/record可以选择`tcp-evb`或`gather8-spin8us-turn1-evb`，一次只比较两个已有条件。
旧V record读取成功但栈和匹配应用ELF不全，不继续把反复旧解码作为主要采集任务。
当前C64/256 CPU成本和描述符内存放大尚未关闭，功能或打印完整不表示性能基线验收。

双机实验先按[操作指南](../../docs/fbthrift-analysis/16-two-host-workflow.md)执行，其第 1 步已填好双机环境。本文仅作为 runner、计划和数据字段参考，无需先读完再运行测试。历史静态模板不代替当前生成的计划。

`profile_terminal.py`新增`perf_self_totals`：所有解析到的self行先汇总再做Top/TID筛选，保留单事件原百分比、DSO与未解析地址权重。
字面filter分别汇总且给出去重union，组间可重叠不能相加；Children永远不求和。不重新归一，也不把百分比当业务窗CPU时间。
读取截断/坏行/无事件名保留partial或unavailable，最多12个DSO，长DSO名称不合并，未匹配不代表零成本。

`profile_focus.py RECORD_DIR --run-id ID --role server --timeout-seconds 45`只读取一个已完成record端点，
默认打印12个匿名leaf地址和12条caller边，每端最多32KiB；client单独调用。
`RECORD_DIR`为workflow目录或包含`run.json`的单次目录。输入必须包含已存`perf-record.data`、
`buildids.txt`、`self.txt`和`decode.json`；缺项保留状态，不要求重跑负载。
应在覆盖原可执行文件前执行，其他DSO也按Build ID核对。

工具先在总预算内用最多3秒的`perf script -h`读取当前parser能力，再运行有界离线解码。
不按版本字符串猜参数：`--no-inline`和必需输出字段缺失就停止；`--demangle`、`--addr2line`、
`--max-stack`仅在实际帮助声明支持时传入。帮助未列出`dsoff`时，再用有界`--header-only -F ...dsoff`探针检查实际参数解析；
这覆盖6.6帮助把`dsoff`和`addr`误拼成`dsoffaddr`的情况。探针未成功时仍可打印caller，但地址解析显式不可用，
不得把原始运行时IP当作ELF文件偏移。`capability_probe`给出实际选项/字段及省略理由。

0845回传中旧工具四端均usage129、0样本；它无条件传入的`--addr2line`不在本机openEuler6.6
源码的script选项表中。旧stderr只保留尾部，不能从回传独立确认具体首行错误；新版保留头尾各1024字节，
并标明重叠/遗漏。无论该选项是否支持，私有PATH中的`addr2line`和`llvm-addr2line`均指向`/bin/false`；
不展开inline、不请求srcline。能力探针成功不等于数据解码成功，仍核验实际退出码、样本数和原inventory。
旧记录保持完好；只读重新解码，不重新采集。
45秒预算覆盖能力探针、解码流及ELF符号检查，三者共用解码deadline；ELF另有总128MiB读取及200000函数项上限。
初始元数据读取、一次有界读取和收尾/临时目录清理可能使整条命令超过该预算；这不是硬实时期限。
每个事件单独给分母；超时、截断、坏样本、inventory不一致时不给完整事件百分比。
空栈、格式异常、超出127帧保留上限分别计数，附最多4条坏行示例；分类可能重叠，不能相加替代`invalid_samples`。
caller来自相邻展开帧，可能受尾调用、内联关闭、DWARF栈深127截断和展开质量影响；
`leaf_period`是本工具self，其他edge period是包含callee以下栈的权重，多条edge会重叠不能相加。
这不是调用次数、RPC窗口CPU时间或跨机时延。按各字面组轮流选Top，避免高权重URMA包含边挤掉所有clock/timer边。

匿名地址只有在recorded Build ID匹配ELF、文件偏移属于唯一可执行`PT_LOAD`、
虚拟地址落入有长度的`FUNC/IFUNC`符号区间时才恢复名字；没有最近符号猜测或addr2line调用。
动态库隐藏实现缺失符号时继续报告未知。具名perf帧也给当前DSO Build ID核验状态；
无法核验的vDSO/kernel/native名字明确unverified，不能据此完成函数级归因。
原build-ID缓存只读查询；perf使用自动清理的独立临时缓存，且禁用debuginfod和全局配置。
因此原记录/报告/缓存不修改，但解码会有临时文件和本机CPU/IO开销；请放在新性能测量之前。
输出`status=partial/unavailable/output_budget_exceeded`返回2，保留诊断；不要因缺少ELF重新采集。
地址/边输出超预算时可降低`--top-addresses`/`--top-callers`后只读重试，或最多设置`--max-bytes 65536`。
当前库与记录不一致时，`--buildid-cache ORIGINAL_CACHE`只能用于检查记录对应的旧ELF区间，
不能使未核验的perf具名帧自动可信。旧缓存恢复的C++符号可能保持mangled形式，选择字面时须留意。

| 工具 | 输入与输出 | 是否启动负载 |
|---|---|---|
| `profile_focus.py RECORD_DIR --run-id ID --role server` | 单事件period、有限匿名地址/Build ID与相邻caller；默认每端45秒解码预算、32KiB终端输出 | 否；仅旧perf.data离线解码，临时缓存隔离 |
| `convergence_workflow.py CONTROL_PLAN --phase capacity --gate-workflow NEW_FUNCTIONAL --output NEW_DIR` | K4/C16、64、256，两臂三重复；一次按最大C计算池/准入预算，点间不动态扩池 | `--execute`先6项字节验证再18次control；须与功能门禁制品相同 |
| `convergence_workflow.py CONTROL_PLAN --phase selected-turn --gate-workflow NEW_FUNCTIONAL --output NEW_DIR` | 两工作点TCP与已测SG8-turn1，同版制品/实际窗口/turn预算校验 | `--execute`先4项字节验证再12次交错control；后续app只选两个已有条件 |
| `convergence_workflow.py CONTROL_PLAN --phase io-turn --gate-workflow NEW_FUNCTIONAL --output NEW_DIR` | 新31项门禁；small50µs/multi8µs各自TCP/SG8-turn8/SG8-turn1；实际active/min/polls_per_turn/poll_turn_ns双端校验 | `--execute`先6项字节验证再18项交错control，默认有限双端CPU打印 |
| `convergence_workflow.py CONTROL_PLAN --phase cpu-candidates --gate-workflow NEW_FUNCTIONAL --output NEW_DIR` | 新31项门禁；TCP/SG8/SG12/SG8-spin8us两点，每臂yield关闭；实际双端active/min字段校验 | `--execute`先8项功能再24项交错control，默认有限双端CPU打印；SGE不足直接失败 |
| `convergence_supplement.py ROOT --app-directory APP --section app --section app-threads --section app-cpu` | 已存独立处理器/执行器/事件循环、线程与CPU；每节2页×32KiB，可按节续页 | 否；新同请求拆分仍由app业务`--print-existing`续页，不能用本工具替代 |
| `convergence_workflow.py CONTROL_PLAN --phase candidate --gate-workflow NEW_FUNCTIONAL --output NEW_DIR` | 新制品31项门禁；small/multi×TCP/SG8/SG8+RX-yield六项字节校验，随后六条件×3次交错控制；SG8固定adaptive/timer/shared、10µs | 默认仅准备；`--execute`运行24对，功能先于性能；默认另打印双端紧凑CPU |
| `convergence_workflow.py CONTROL_PLAN --gate-workflow NEW_FUNCTIONAL --output NEW_DIR` | 验证31项标准功能覆盖/原件/analysis/制品；64B两工作点×TCP/timer/fixed/shared/busy五策略×3次交错重复 | 默认仅准备；`--execute`运行30对，新进程启动前核验两端可执行文件SHA |
| 同一工具`--phase gather --reference-control CONTROL --arm shared --output NEW_DIR` | 独立gather=1/8候选；先4次字节校验，再两工作点×两策略×3次control | `--execute`运行16对；功能失败不启动后续control，无复制回退 |
| 同一工具`--phase app`或`--phase perf-record --reference-control CONTROL --point multi --arm tcp --arm shared --output NEW_DIR` | 明确一个工作点、两个已有策略；app本机同请求阶段及覆盖，record热点/线程及省略量 | `--execute`只运行2对；不自动追加其他采集层 |
| 同一工具`--print-existing WORKFLOW --start-condition N` | 只读打印已存结果，完整条件块分页；record另有`--profile-offset N` | 否；默认指标最多两页、每页64KiB；record热点另最多两页、每页64KiB |
| `baseline_v1.py --check` | 离线复算L48次，核验原件/负载/制品并比较冻结JSON；`--write`显式重新生成 | 否 |
| `saved_supplement.py WORKFLOW` | 原workflow中54池实验的数值、首control双端IRQ原因；终端输出，原件不改 | 否 |
| `focused_workflow.py WORKFLOW --print-existing --layers perf-record` | 选定hotpath/large/iobuf条件，展开已存Top符号、标明省略 | 否 |
| `focused_workflow.py WORKFLOW --output NEW_DIR` | 精确复用已保存计划，校验业务argv/env/绑核/时间窗；生成新计划与预算 | 默认否；加`--execute`才串行执行/分析/打印 |
| `urma_baseline_probe.py --device bonding_dev_0` | 已安装原语工具的版本、hash、帮助声明和有限sysfs；命令列表不等于选项帮助 | 否；顶层被明确拒绝后可查询固定send_lat help/version，最多4个子命令各5秒 |
| `urma_perftest_workflow.py --server-probe JSON --client-probe JSON --peer HOST --output NEW_DIR` | 六原语条件×3；旧probe复核、工具哈希、owned PID、期限与原始表格；首失败停止 | 默认仅计划；`--order-policy tool-default --execute`运行新合同18对；旧explicit-ol暂停 |
| 同一工具加`--case send_bw --sample-resources --order-policy tool-default` | 只保留原SEND64三次，owned PID轻量资源观察；有界汇总与覆盖状态 | 默认仅计划；`--execute`运行3对，最多12次资源快照/端 |
| 同一工具加`--bind-check` | 最小配置→仅order3→原配置，各1对；首失败停止，保留argv/输出及本次退出PID journal | 默认仅计划；1250已完成定位，此入口留作复现 |
| `urma_perftest_terminal.py SDK_RUN --case send_bw --max-bytes 32768` | 最多3次保存的plan/run argv、实际stdout、哈希与缺项；next_offset续页 | 否；不调用SSH、工具或解码 |
| `tuning_plans.py CONTROL_PLAN --kind callback-batch` / `--kind tcp-tx-pool` | 各一负载、两策略×3；保存新workflow并打印有限baseline | 默认仅计划，须`--output NEW_DIR`；`--execute`运行各6对 |
| `baseline_terminal.py WORKFLOW --condition 15 --max-bytes 32768` | 稳定条件编号、依赖身份/合同、三轮性能、CPU、传输效率与缺项 | 否；完整条件块预算，按next_condition续打，不重跑负载 |
| 同一工具加`--suite perf-record` | 显式选择采样运行的业务读数；profile配置参与分组 | 否；默认control不变，两者不混算 |
| `campaign_terminal_analysis.py EXEC_LOG PRINT_LOG --output NEW_JSON` | 从回传终端文本重建覆盖/性能/热点证据，原输入只读 | 否 |
| [`syscall_focus.py PID`](syscall_focus.md) | 指定诊断进程身份、SDK日志变量白名单、fd/socket；加`--capture`采10秒sendto栈 | 不启动/停止目标；仅显式capture启动BPF |

新candidate完成后，app使用`--phase app --reference-control CANDIDATE_DIR --point multi --arm tcp --arm gather8`，
并指定新的`--output`；默认准备，`--execute`才运行2对。两臂来自经过核验的实际执行计划和原件，
不从可被另行编辑的顶层计划取负载。旧制品功能记录不能作为新二进制的通过证据；启动前仍核验两端SHA。
candidate的6项功能与18次控制不重复旧P全矩阵，比较结果仍需人工审阅，不能自动变成首版性能验收通过。
三臂按每轮small、multi依次交错，每个工作点顺序为`tcp`、`gather8`、`gather8-rx-yield`。
RX-yield仅改变双端`--urma_yield_after_rx=0/1`，其他URMA条件一致；控制结果确认后，
可显式用`--arm gather8 --arm gather8-rx-yield`生成两臂app或record，不自动扩大采集。

P控制对照要求源计划2秒预热、15秒测量、5秒排空上限，沿用线程、绑核、NUMA和环境。
control30、gather16、candidate24、app/record2的名义预热+测量时间分别为510、206.8、310.2、34秒，
不含构建、31项功能检查、建链、排空、元数据、解码、分析和打印。
每phase的runner+analysis默认墙钟预算7200秒（可设30–14400秒），
超时对本次拥有的runner发中断并给30秒清理；清理不确定时报告`possibly_active`。
构建与打印不在该预算内。原始长日志留在新目录，终端每15秒给进度；失败最多打印两段各4096字节的日志尾部。

`capture_status`表示采集，`reporting_status`表示当前打印是否完整，两者独立；
`performance_acceptance`始终待审阅。超出页数返回2并保留`next_condition`/`next_offset`，
按游标只读续页，不能因打印未全重跑负载。每次打印保留实际二进制SHA、工作负载、每轮指标与失败信息。
candidate默认在业务/机制页之后打印双端CPU，最多两页、每页32KiB；`next_cpu_offset`未空时用
`system_terminal.py CANDIDATE_DIR --section cpu --offset N`只读续页。服务端CPU仍是proc采样窗口，
不能除以客户端业务窗RPC数充当同窗CPU/RPC。可选热点补打印使用
`profile_terminal.py ... --symbol-contains Core --symbol-contains clock`，按字面量OR筛选已有符号；
保持原百分比分母和未过滤的线程排序，不重新解码，未命中不能解释为零开销。
URMA成功批量使用`accepted_batch_wrs/accepted_batch_posts`，Part与post直方图按端、按连接生命周期求和；
旧制品缺字段不能当零。gather配置与实际`gathered_send_wrs/parts/bytes`分别输出，没有命中不能声称收益。
RX-yield配置与`rx_progress_yields`逐端输出，缺字段阻止新候选验证；有效零值允许通过功能检查，
但不能当作该机制带来收益的证据。计数含预热/排空，不等于RPC数或内核唤醒数。
app仅汇总本机同样本阶段，另给保留/缺失/无序/丢弃计数；不把独立observer或跨主机时间戳拼成网络时延。

`focused`默认hotpath12条件：64B/C1/K1、64B/C64/K4、64KiB/C4/K1 × 四传输。
`--group hotpath --group large --layers diagnostic-control --repeats 3 --print-section baseline`
生成16条件、48次control，业务预热/测量下界816秒；`baseline`节直接调用紧凑打印工具，
不展开全部线程/OS/record。这里只描述计划，仍须`--execute`才运行。原语半RTT、局部完成、
Core流RTT与RPC RTT的区别见[43章](../../docs/fbthrift-analysis/43-urma-performance-baseline.md)。
100KiB不是任意48次报告的大小保证；单个完整条件含全部run/summary及所需身份/合同。
超预算返回2并给出`next_condition`，使用`--start-condition N`续打；或重复`--condition N`
选取缺项。两种选择不可并用。`selection_complete`仅指所选条件，
`whole_population_printed`明确是否本次打印了全部总体；校验错误仍涵盖整个保存总体。
帮助探针仅在完整命令列表明确拒绝顶层选项时尝试固定兼容形式；版本未知仍保留，
帮助声明、设备静态能力和实际通信测试是三个不同层次。
control3+app1+record1为60轮/17分钟业务时间下界，不含启动、建链、排空和解码。
`--polls-per-turn 8,32,64`是显式单变量实验，默认不改轮询策略。失败停止后续层；新输出目录不得位于原workflow内。
独立报告checkout读取时，两只读工具支持`--capture-tools /原checkout/tools/fbthrift-lab`，用于识别原路径活动runner。
该检查不覆盖其他用户、未知checkout或手动负载，读大文件仍应安排在空闲期。

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/host-args.sh
bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
  --plan-only --scale quick \
  --suites functional,baseline,pool --output /tmp/fbthrift-plan-review
```

`workflow-index.json` 是执行清单；`v2-plans/` 为传输/负载/诊断，`connection-plans/` 为私有池/共享池/短连接/prepared 对照。仅生成计划不代表真实硬件可用。

依赖 Python 3.9+，不需要 Python 第三方库。RPC 驱动在
[transport_lab](../../thrift/benchmark/transport_lab/README.md)；
本目录负责启动进程、运行矩阵、保存原始数据、归并直方图和采集 OS 数据。

```text
run.py
  ├─ host_agent.py @ server host → owned server process
  ├─ host_agent.py @ client host → owned client process
  ├─ collect.py → /proc + metadata + optional perf/BPF
  └─ analyze.py → analysis.json
```

`host_agent.py` 只允许停止自身创建、PID 与 `/proc/<pid>/stat.starttime` 仍匹配的进程组。
命令用 `argv[]` 启动，不经过本地 shell。SSH 远端命令由 `shlex.join()` 转义。
服务端 readiness 文件出现后才启动客户端；客户端结束后向服务端发送 SIGTERM，
等待服务端输出最终统计。默认最多等待 3 秒，之后终止仍未退出的自有进程组。
不会修改系统 `perf_event_paranoid`、THP、IRQ、URMA 库或其他服务。

`collect.read_interrupts()` 使用 `interrupts_sparse_v1` 保存完整 CPU 列及每 IRQ 的非零
`[CPU列索引,计数]`；省略的列只代表已读到的零值。旧 1 MiB 文本前缀在大核数机器上截断，
1356 回显中全部 IRQ 明细因此无效。当前另兼容ARM64的`Err:`标量行；0840的partial原因尚待补打印，不能认定全部仍是截断。新实现逐行读取，最多 16 MiB、单行 256 KiB、4096 CPU、
16384 行及 262144 个非零计数；超限、格式错误、权限失败均显式保存，不能生成有效差分。
这减少重复零字段的文件体积，仍需读取 procfs 并在采集器中解析，不代表消除了采集干扰。
`os_terminal.py` 同时读取旧文本和新格式，逐 CPU 检查计数回退；CPU 列或 IRQ 标签改变时拒绝差分。
终端最多跟踪 4096 个 IRQ 身份，默认输出变化最大的 16 个，超限省略仍报告。
旧截断原件不能靠新版打印恢复；新采集才有完整保存的机会。

## 本机方法验证

```bash
python3 tools/fbthrift-lab/run.py \
  tools/fbthrift-lab/plans/loopback-smoke.json \
  --output /tmp/fbthrift-loopback-001

python3 tools/fbthrift-lab/analyze.py /tmp/fbthrift-loopback-001 \
  --output /tmp/fbthrift-loopback-001/reanalysis.json

python3 -m unittest discover -s tools/fbthrift-lab/tests -v
```

静态 loopback 模板可能保留历史构建目录；使用前把 `variables.bin_dir`
设为本次构建实际的绝对 `build/bin` 路径。双机主流程由入口生成路径。`--output` 必须是不存在的目录，避免覆盖旧结果。
本机 loopback 用于功能和统计口径检查；虚拟机的 4 个 CPU 不能代替鲲鹏双机结果。

配置语法见 [plan.schema.json](plan.schema.json)，运行前可以只检查：

```bash
python3 tools/fbthrift-lab/run.py \
  tools/fbthrift-lab/plans/loopback-smoke.json \
  --output /tmp/unused --validate-only
```

`--validate-only` 使用标准库检查运行必需字段；完整 JSON Schema 可交给已有
schema 校验器。自定义参数通过 `{name}` 展开，例：

```json
{
  "matrix": {"inflight": [1, 4, 16, 64], "connections": [1, 4]},
  "client": {
    "cpu_set": "0-3",
    "numa_node": 0,
    "argv": [".../fbthrift_transport_lab_client",
             "--inflight={inflight}", "--connections={connections}"]
  }
}
```

`cpu_set` 交给 `taskset`，`numa_node` 交给 `numactl --membind`；
设置失败会使该轮失败，不自动忽略。provider 在进程内创建的 poller 线程包含在
进程 CPU 和逐 TID 采集中；进程外 daemon 与内核线程需要另列归属，不能算成免费资源。

## 双机部署与运行

操作指南第 1 步保存的配置在 server1 `76.53.151.39` 的 CPU `48-51`/NUMA `1` 上运行服务端，通过 SSH 在 agent1 `76.53.151.40` 的 CPU `0-3`/NUMA `0` 上启动客户端。专用工程目录 `/home/bty/dev_fbthrift`，TCP/URMA 控制端口 `19390/19391`；设备为各自的 `bonding_dev_0`、EID index `0`、CTP。命令显式传入这份配置中的两端地址、设备、SDK/runtime 路径；历史参数仍须通过本轮 preflight。

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/host-args.sh
RUN=/home/bty/fbthrift_diag/quick-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
  --stages preflight,build,deploy,run,analyze \
  --suites functional,baseline,pool --scale quick --output "$RUN"
```

每套运行先验证实际 TCP/URMA 及双向业务字节。正式基线关闭字节扫描和 observer；app/perf/BPF 另轮执行。`host_agent.py` 保留远端原件，controller 取回到每轮 `server/`、`client/`；SSH 错误不会改成本机运行。

需要单独跑已核对的扩展计划时：

```bash
python3 tools/fbthrift-lab/run.py "$RUN/v2-plans/concurrency-small.json" \
  --output "$RUN/concurrency-small-extra"
```

在同一制品功能已通过、两端资源和设备能力满足之后执行。该命令不会再次构建或部署。修改 JSON 应另存新文件，保留实际输入、身份记录和新输出目录。

## 文件不能回传时的终端入口

当前双机结果的完整执行块见[第 19 章](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#0-从已完成-stat-和-record-的阶段继续)。该章用独立 checkout 更新报告工具，保留活动采集工具及制品。无需构建或第三方 Python 包；只需 Python 3.9+。

```bash
# 具体默认目录绑定 2026-10-22 本轮；其他轮次必须显式改参数。
python3 tools/fbthrift-lab/next_step.py print-existing
python3 tools/fbthrift-lab/next_step.py collect-bpf
python3 tools/fbthrift-lab/next_step.py print-bpf
# 另一个终端可只读查看队列/进程，不执行完整扫描：
python3 tools/fbthrift-lab/next_step.py status
```

按顺序分别执行，打印有缺项时不要用外层 `set -e` 跳过后续步骤。`print-existing` 自动遍历 identity/cpu/app/transport/threads、旧 record 和新补采 record、control OS；`--section` 可按节打印。`print-bpf` 从状态文件定位两层新旧原件，失败和未启动状态仍保留。终端输出的是实际指标，不只给文件路径。较多条件可能产生数 MB 文本，应启用终端文本日志或逐节复制，不能只回传末尾摘要。

`collect-bpf` 使用原计划和 `--capture-tools` 下的旧 runner，按未启动项选择，先 syscall 后 offcpu，任一非零停止；不更新 agent、不部署、不改制品、不重跑 stat/record。状态文件必须不存在，已存在则拒绝，避免误重复采样。输出/状态是采集运行记录，留在测试环境；打印动作不写导出文件。156 项的 2 秒预热加 15 秒测量至少 44 分 12 秒，加上工具和收尾时间。不创建常驻任务，也不自动恢复；中断时向本次 runner 发 SIGINT 并最多等待 30 秒，若记录 `possibly_active`/`runner_cleanup_timeout`，返回提示符仍不证明 runner 已停。先查 `status`，不能删除状态重来。

参数 `--original`、`--review`、`--record` 分别指定原工作流、既有分析和 record 补采；`--state`、`--capture-tools`、`--output-parent` 指定 BPF 队列状态、原采集工具、输出父目录。打印默认每页 32 KiB；完整条件放不下且没有读取错误时自动加倍至 1 MiB，不能前进则报告错误并继续其他节。完整扫描和补采拒绝本机同用户、已知工具路径的活动 runner；其他用户或 checkout 的负载需操作者检查。

底层打印工具可单独使用，按末行 `next_offset` 续页；它们不启动 perf、BPF 或 RPC：

| 工具 | 输入与输出 | 默认取舍 |
|---|---|---|
| `system_terminal.py REVIEW --artifact-root ORIGINAL --section cpu` | 全条件 CPU/PMU、阶段、传输、线程，节名也可用 app/transport/threads | 实际字段/单位、窗口与缺项；线程前 16，附总数及省略 |
| `profile_terminal.py LAYER --mode perf-record` | 实际 self/children 符号、TID、样本权重、decode 质量 | 底层 top5/thread4，一键 top3/thread4；同事件 self 份额选线程，非 children 累加 |
| `profile_terminal.py LAYER --mode bpf-syscalls` 或 `bpf-offcpu` | syscall 次数/错误和微秒直方图、offcpu/runqueue | 次数排序不冒充时间；数值 syscall ID 不套用别的架构 |
| `os_terminal.py CONTROL_LAYER` | 保存的 proc 快照：CPU、内存、NUMA、vmstat、网络、I/O、IRQ、PSI | 每指标真实窗口；计数回退/身份变化/截断拒绝差分；磁盘/IRQ 前 16 |

`--top`、`--thread-limit`、`--symbol-chars` 可展开重点 record/BPF 轮次，最大分别 50/128/4096。缺值不补零，省略不算零成本。`next_step.py` 返回 0 只说明打印/队列命令完成，原业务/传输/诊断失败不因此通过；库路径或仓库 HEAD 也不证明实际库哈希/编译 commit。

## 已有 perf.data 的解码

解码失败时先重用原件，不重新运行负载。在采样端、保留原始二进制和 DSO 的环境执行：

```bash
python3 tools/fbthrift-lab/decode_profile.py \
  /absolute/path/server.perf-record.data \
  --role server --output /tmp/fbthrift-perf-redecode-001
```

输出目录必须不存在。默认 `summary` 生成无栈采样线程清单、flat self 和累计 children，
不展开内联函数；原始调用链保留在 `.data`。`--detail full` 另导出一份采样调用链，
`--inline` 显式增加内联展开；两种模式都受 `--timeout-seconds` 总预算约束。
返回 0/2 分别表示报告覆盖完整/不完整，符号和 unwind 质量单独检查。
工具保留输入 SHA256、工具身份和每步诊断，不修改旧 run.json 或失败记录。
线上自动解码对应 `profile.detail/inline/decode_timeout_seconds`，默认 `summary/false/300`。
已知 addr2line 故障及本轮具体恢复命令见[诊断参考](../../docs/fbthrift-analysis/20-performance-diagnostics-reference.md#11-perf-record-解码与故障恢复)和[操作指南](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#02-旧五组失败的按需离线恢复不重跑-rpc)。

## 原计划未执行项补采

原工作流停止后，先生成清单；这一步没有新负载：

```bash
python3 tools/fbthrift-lab/profile_recovery.py /absolute/path/results/v2-perf-record \
  --output /tmp/fbthrift-recovery-001
```

已有原件的解码失败列为 `redecode_existing`，业务/清理/采集失败或缺原件列为
`review_required`，只有没有任何执行记录的项进入 `retry-indices.json`。
未启动的层可用 `--plan` 指定原始保存计划。检查清单及原件后，非空索引才执行：

```bash
python3 tools/fbthrift-lab/run.py /tmp/fbthrift-recovery-001/retry-plan.json \
  --indices-file /tmp/fbthrift-recovery-001/retry-indices.json \
  --continue-diagnostics --output /tmp/fbthrift-missing-001
```

筛选保留原计划顺序、index、repeat；新目录保留原计划、选择哈希和单独分析。
它不自动合并多轮结果、不修复旧 status，也不增加功能/control/stat。
双端工具更新、已有 stat 分析和 BPF 补采见上述操作指南第 0 节。

## 数据与分母

每轮目录：

```text
0000-<id>/
  run.json                 # 参数、实际命令、时间、退出码、profiler 状态
  server-host.json         # git HEAD/dirty/diff hash、二进制 SHA256、机器与工具
  client-host.json
  proc.jsonl               # 原始进程/线程/宿主快照
  server/server.jsonl      # server lifetime 的 observer 直方图
  client/client.jsonl      # measure summary、原始抽样请求
  server/*.stdout|stderr   # 程序与 profiler 输出
  client/*.stdout|stderr
analysis.json              # 整个矩阵归并结果
```

`run.json.status=completed` 只表示进程按协议结束。性能结论还要检查错误、
丢弃、采样质量、实际 transport 和延迟。源码变更 hash 不包含未跟踪文件，
因此还保存 `git status`；正式结果应另归档完整源码/补丁。

驱动使用两种请求集合：

```cpp
// closed loop
cohort = requests whose actual start is in [measure_begin, measure_end);
// open loop
cohort = accepted requests whose scheduled arrival is in that interval;

window.success = requests whose successful completion is in that interval;
qps = window.success * 1e9 / (window.end_ns - window.begin_ns);

// cohort 完成可能晚于 measure_end；等待全部结束以后再输出 latency_ns。
// 不把 drain 期间成功数除以 measure 时长。
```

`latency_ns` 是成功 cohort 的 RTT 直方图；error、timeout 分开。
桶内值不能还原，P99 输出是对应桶上界。分析器先合并同布局桶计数，再求分位数；
**不平均各轮 P99**。驱动的 `log2_64_subbuckets_ns` 仅输出非零桶，
分析器校验已知完整桶布局后按上界并集合并，缺失桶视为 0。
未知布局要求逐桶一致，不同 scheme 返回 `incompatible_histograms`。
每轮原始分位仍保留，合并请求分布不能证明轮间稳定性。

可以把同一配置的后补矩阵一起分析，每轮保留 `source_directory`：

```bash
python3 tools/fbthrift-lab/analyze.py /results/tcp-main /results/tcp-c256 \
  --output /results/tcp-combined.json
```

归并键包含 `parameters`、实际 URMA 内存，以及从有效计划提取的
`measurement_profile`（应用采样、外部工具配置、collector、预热/测量时长）。
缺少旧配置时标为 `unknown`，不假称无采样。调用者仍须检查二进制版本、
CPU/NUMA、完整 server/client 命令和环境一致；分析器不是跨版本兼容性豁免。
本次实际结果与完整适用范围见
[历史本机 TCP 结果](../../docs/fbthrift-analysis/11-local-tcp-results.md)。

可选 `plot_results.py` 读取归并结果并输出闭环 QPS/P99 的 SVG、PDF、PNG
及逐轮 CSV。**这是历史单连接 TCP noop/echo 矩阵的绘图器，不用于新的双机
TCP/URMA 比较或连接规模扫描。** 它会拒绝 URMA、混合传输、开环及不支持的矩阵，
防止把不同传输画成同一条 TCP 曲线。新的对比读取双机指南中的逐轮/聚合 JSON 表；
需要绘图时必须按完整配置分别分组，保留实际传输、连接数、CPU 预算和逐轮变化。
绘图器需要独立安装 matplotlib；runner/collector/analyzer 不依赖该包。
绘图和安装应在性能采集结束后进行，避免占用被测 CPU。

server 的 `read_end_to_process_begin`、`process`、`write` 等计时来自
[TServerObserver](../../thrift/lib/cpp/server/TServerObserver.h#L73)。
它们是服务端墙钟范围，不是客户端 RTT、线程 CPU 或设备 DMA 时间。
`readEnd→writeEnd` 包含若干子范围，分析器禁止把这些分位数相加。
observer 最终报告覆盖 server lifetime，包含预热；需要精确 measure-only
服务端分布时，应增加服务端显式窗口切换协议，再量化控制开销。

客户端 `resource_window` 来自同进程 `getrusage(RUSAGE_SELF)`，
包含所有线程。分析器给出 CPU/成功 RPC，同时保存开始/结束读取时刻相对
应用窗口的偏差。这个归一值含错误工作的 CPU；边界有偏差，不能称严格同窗值。
`/proc` 全程 CPU 包含预热和 drain，默认不除以 measure 成功数。
本机同一 boot ID、相同 time namespace offsets 时，另外输出 measure CPU 的
上下界：内侧样本差为下界，外侧样本差为上界，并扩展两个 tick 的量化误差。
双机单调时钟不同，不用客户端时间戳截取服务端 `/proc`。

缺文件、权限不足、进程已退出、空直方图与真实零分别记录。
`/proc/<tid>/schedstat` 运行队列等待为零也可能是内核 schedstats 未启用；
读取 `server-host.json` 的 `sched_schedstats` 后解释。

## 并发与到达率

闭环按三条独立轴扫：

```cpp
connections = {1, 4, 16};   // Rocket channel 数
inflight    = {1, 4, 16, 64, 256}; // 全客户端在途上限
io_threads  = {1, 2, 4};    // EventBase 数；先保持另外两项不变
```

先 `noop_evb` / `noop_cpu` 对比线程交接，再 `echo_cpu` 扫请求/响应大小，
最后增加 `work_iterations`。`payload_bytes` 同时改变两个方向；
单方向归因应拆成 request_bytes 与 response_bytes 两个独立参数。
闭环延迟升高会降低产生新请求的速度，不能用它推断过载时固定业务到达率的行为。

开环参数：

```json
{
  "matrix": {"rate_rps": [10000, 30000, 60000]},
  "client": {
    "argv": [".../fbthrift_transport_lab_client",
             "--load_model=open_loop", "--rate_rps={rate_rps}",
             "--inflight=256", "--connections=4"]
  }
}
```

```cpp
generator_lag = actual_start - scheduled_arrival;
rtt          = completion - actual_start;
scheduled_latency = completion - scheduled_arrival;

scheduled == attempt + dropped_inflight + dropped_generator_late;
```

不为闭环伪造 `scheduled_arrival`。开环同时看 planned/accepted/drop、
调度迟到和两种延迟，不能只取成功样本。抽样记录的分位只代表发出的样本，
完整汇总优先使用驱动直方图。到达率应先围绕闭环容量附近逐步增加，
不要直接把发生器饱和误判为服务端饱和。

## 诊断采集

正式成绩、应用 observer、OS 采样分别运行相同参数，不同时打开所有工具。
完成同版制品部署和功能检查后，按[性能诊断操作](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md)
执行全景首轮，不只选择已知慢点。下面是同版制品已部署后，使用保存的双机配置补采全景 `perf-stat` 层的例子；首次完整采集用上述操作指南的完整命令：

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/host-args.sh
LAB_DIAG=/home/bty/fbthrift_diag/perf-stat-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
  --stages preflight,run,analyze --suites perf-stat --scale quick \
  --diagnostic-points overview --repeats 1 --continue-diagnostics \
  --urma-memory-mode prefer_hugetlb \
  --perf-events 'task-clock,{cycles,instructions},context-switches,cpu-migrations,page-faults' \
  --output "$LAB_DIAG"
```

查看 `$LAB_DIAG/workflow-index.json` 中的实际负载、采集状态和生成计划；
诊断结果不并入关闭采样的基线。指南显式选择 `--diagnostic-points overview`：
78 个条件覆盖 TCP、SEND、WRITE_IMM、READ，消息大小、全局在途数、连接数、
CPU/EVB 方法与轮询/唤醒策略，完整矩阵见[全景设计](../../docs/fbthrift-analysis/21-performance-panorama.md)。
六层均执行相同条件；设备队列容量不足的条件明确跳过，不算通过。
`--continue-diagnostics` 只让业务/清理正常但采集不完整的轮次继续，仍保留失败状态。
原有 CLI 默认仍为 `64:1`，也支持 `65536:4`、逗号分隔的点或 `baseline`
（64 B/64 KiB × 全客户端在途 1/4，均为 1 条连接）。选择器只改变诊断计划，不改变功能/基线/池。
选择任一诊断层会先执行同点、同长度的 `diagnostic-control` 无采样对照。
`--perf-events` 保存到实际计划；事件不支持时不偷偷移除。
分析分组包含有效计划的采集配置、应用开关和预热/测量时间，旧结果缺少配置时标为 unknown。

可以选择多个套件，依次独立运行，不在一个进程同时叠加。生成计划中的 `profile.mode` 含义如下：

| mode | 输出 | 解释 |
|---|---|---|
| `none` | 应用结果和可选 `/proc` | 正式成绩或单独应用 PROF |
| `perf-stat` | 事件值、单位、running 比例 | `not supported` / `not counted` 保留；不要当零 |
| `perf-record` | `perf.data`、self/children、script、build IDs、按 TID 报告 | 默认 99 Hz、DWARF；保留未知符号和展开失败 |
| `bpf-syscalls` | 按 TID/syscall 的次数、错误、墙钟直方图 | 阻塞系统调用时间含等待，不是纯内核 CPU |
| `bpf-offcpu` | 按 TID 的 offcpu、可运行后等待直方图 | runqueue 是 offcpu 的部分，不相加 |

`python3 -B tools/fbthrift-lab/overview_report.py "$LAB_DIAG"` 先打印全部条件的对照成绩、
各采集层和容量缺口；默认列定义在 scope 中，`--detail` 展开。再用
`python3 -B tools/fbthrift-lab/profile_report.py "$LAB_DIAG"` 只读打印有限工具摘要，
包含事件值/单位/运行时/运行比例，默认最多 8 个诊断轮次、24 KiB；原件留在原目录。
该摘要不替代传输验收，不把连接生命周期 WR/CQE 总数除以应用测量窗口 RPC 数。

`python3 -B tools/fbthrift-lab/system_report.py "$LAB_DIAG" --section all --offset 0 --limit 2`
分页打印全局应用阶段、进程/线程资源、perf 事件和连接工作计数。按末行 `next_offset` 继续，
支持 app/cpu/process/transport 分节，不运行任何采集、不跨窗口强算 per-RPC，也不省略超预算条件后偷偷前进。

分析单独写到 review 时，目录参数必须用 review，并传 `--artifact-root ORIGINAL` 读取旧 stat 原件。
`overview_report` 在缺项时返回 2；放在 `set -e` 块中要先保存返回码再继续其他报告，不能让尚未执行的 BPF 阻断已有 app/stat 数值。
完整操作见[现有数据读取步骤](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#01-先读取已采完的-stat应用与系统数据)。

`system_report.py REVIEW --artifact-root ORIGINAL --output NEWFILE` 将全部条件流式保存为 JSONL，
不受终端 64 KiB 总预算限制；文件必须不存在，不能同时指定分页参数。
单条件记录最多 1 MiB，超限或解析失败会输出带原 index/id 的 `system_condition_error` 并继续其他条件；
终端 `export_summary` 给出成功、失败、未访问和省略数，错误返回 2。
`export_complete` 仅指导出完整，内部缺 PMU 事件或采样覆盖仍需读取原字段。
逐线程明细按已采 user+system CPU 秒数排序，默认最多 16 个生命周期，`--thread-limit 1..128` 可调；
保留 TID/start_ticks/线程名和省略数。线程计数总和仍覆盖全部已观察生命周期，不能把线程 CPU 秒数当 CPU 核数或百分比。

`perf-record` 参数例：

```json
{"profile": {"mode": "perf-record", "frequency": 99,
             "call_graph": "dwarf,8192", "duration_seconds": 10,
             "decode": true, "per_thread": true, "decode_timeout_seconds": 300,
             "detail": "summary", "inline": false}}
```

采样在 runner 观察到 warmup 时间结束后启动，附着和工具初始化有延迟，
采样窗口不等于应用 measure 窗口。不能把 perf 的 CPU 值直接除以应用成功数。
perf record 默认在原机先读无栈 TID 清单，再生成 header/build IDs、flat self/累计 children；summary 共五条命令，full 额外导出一份带调用链的 script。默认关闭内联展开，总预算 300 秒（`profile.decode_timeout_seconds` 可设大于 0、至多 3600 秒）。每份报告完成即核验线程覆盖；先回收业务与原始采样，再解码，超时保留不完整状态、原件和已核验结果。详细恢复用法见上文。
没有某线程的样本不等于它没有成本。`self` 与 `children` 是两种归属方式，
不可相加；PMU sample count 不是函数调用次数。

权限用实际 `perf stat -e task-clock -- sleep 0.02` 探测；
`perf_event_paranoid=3` 不直接判定不可用。BPF 的实际附着结果在每轮 stderr、
退出码和生成的 `.bt` 中，不把版本查询成功当作附着成功。
BPF runqueue 只覆盖已识别的目标 TID；启动时列举现有线程，新线程首次运行后
加入。首次运行前的等待、采样首尾未配对事件保留为覆盖缺口。
工具异常、采样提前结束与丢失事件需要看原件，不能用一条成功退出码证明完整。
运行前读取 `sched/sched_switch/format`，保存原文和 SHA256，并从该内核的
print format 解析 `R+` 抢占位。当前 Linux 6.12 的位值是 `0x100`；
`prev_state == 0` 和 `prev_state == 0x100` 都是可运行线程切出，应开始计
runqueue 等待。脚本不把这个值套用到所有内核：格式不可读、表达式不识别或
状态位划分不一致时，只保留按原始 state 的 offcpu，关闭 runqueue 归因，
并在 stdout、run 的 profile_start 和 `.sched-switch-layout.json` 明示。

## OS 压力到源码的核对

| 观察 | 接着核对 | 不直接推出 |
|---|---|---|
| 每成功 RPC CPU 上升，IO 线程占满 | Rocket 编解码、IOBuf、write batch、EventBase callback self 栈 | 必然是网络设备慢 |
| CPU worker 等待上升 | RequestPile、executor task、OS runqueue 的包含关系 | 三种等待可直接相加 |
| futex 墙钟高 | CPU 队列为空还是有积压、唤醒到运行、信号量策略 | 所有 futex 都是锁竞争 |
| eventfd/epoll 多 | 通知批量、跨线程回复、实际等待长度 | 一次 RPC 等于一次 eventfd |
| RSS/注册池占用上升 | 唯一 backing allocation、在途及 CQ 持有引用、池高水位 | 每个 IOBuf slice 都占一份物理内存 |
| TCP 重传/softirq 上升 | 设备/namespace 共享范围、同窗链路、端点 CPU | 全部流量属于本服务 |
| URMA post→CQE 观察变慢 | 空 poll、poller 调度、CQ backlog、信用与批量 | 裸 DMA 时延变大 |

源码入口：
锁定 Folly 的 `folly/executors/ThreadPoolExecutor.cpp`、`ExecutionObserver.cpp`（构建后的依赖目录）、

[RequestPile 实际取出](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L142)、
[Rocket write observer](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnectionObserver.h#L34)。
应用 PROF 还应补 task/request/write batch/WR 的关联；
本工具能保留 `record_type=span`，但不会仅凭同 TID 或相似时间伪造因果链。
完整 CPU/内存/调度模型继续采用
[测量数据合同](../../docs/fbthrift-analysis/measurement-plan.json)。

## TCP / URMA 对比的输入约束

runner 不硬编码传输，可以为 server/client 传入另一对实现相同 JSONL 合同的
URMA 可执行文件。**仅修改结果标签不代表启用 URMA**。URMA 驱动需要输出实际
provider/device/EID、post/WR/CQE/copy/register/pool-miss 等计数，并通过
功能与寿命测试后，才并入同一组参数。

```cpp
assert(tcp.request_schema == urma.request_schema);
assert(tcp.success_definition == urma.success_definition);
assert(tcp.payload_lifetime_contract == urma.payload_lifetime_contract);
assert(tcp.tls_and_compression == urma.tls_and_compression);
assert(tcp.server_cpu_budget == urma.server_cpu_budget); // 含所有 poller
assert(tcp.client_cpu_budget == urma.client_cpu_budget);
```

`process_pool_snapshot.metrics.registrations` 是实际 SDK 注册成功数；
旧 `transport_summary.registration_calls` 是 prepare 标记，不能用其零值证明
稳态没有 SDK 注册调用。池耗尽、建链、关闭后的 DMA 退役仍需单独覆盖。零拷贝必须由实际 copy bytes、注册缓冲所有权
与业务有效载荷核对，不能从 `IOBuf` 或 URMA 名称推导。

`expected_transport` 要求 client 的 measure summary 与 server 的实际
`transport` 一致，并要求 `observed_transports[expected] > 0`、其他计数为 0。
它不接受 `configured_transport` 作为证据。不一致导致该轮失败；历史数据
缺少观测字段时，分析标为 `unverified`，不并入聚合吞吐或分位数。

`processor_summary`、`executor_summary`、`eventbase_summary` 分别保留分布、
采样频率、丢失记录、覆盖信息与输入分辨率。`transport_summary` 保留每连接
计数，不使用连接整个寿命的字节数除以仅 measure 窗口的成功 RPC 数。
三个 observer 的区间和样本不自动配成同一请求，也不相加。

当前主功能输入是入口生成的 `v2-plans/functional.json` 与
`connection-plans/functional.json`。`plans/two-host-urma-noop.json` 保留为历史
小消息回归，不能证明业务 payload 正确、大块传输或进程池收益。

当前 `maxParts` 随配置预分配，已解除旧版固定 16 个 IOBuf 节点限制；仍须为
Rocket SETUP、metadata、批量请求和控制帧留足容量。CTP SEND 的 4072 字节
payload 分片与 24 字节头组成 4096 字节帧；分配槽可大于 SEND 分片。
WRITE/READ 大块路径及严格输出合同见
[传输设计](../../docs/fbthrift-analysis/14-v2-transport-and-validation.md)与
[注册序列化](../../docs/fbthrift-analysis/13-serialization-and-registered-memory.md)。
stream/sink、压缩、异常路径未纳入本轮性能比较。

## 进程池和建链分析

```bash
python3 tools/fbthrift-lab/connection_pool_lab.py prepare \
  --base "$RUN/two-host-plan.json" --output "$RUN/custom-connection-plans" \
  --connections 1,4,16,64 --rounds 20 --repeats 2
python3 tools/fbthrift-lab/connection_pool_lab.py model \
  --config tools/fbthrift-lab/plans/connection-pool-model.example.json \
  --output "$RUN/capacity-model.json"
python3 tools/fbthrift-lab/connection_pool_lab.py analyze \
  "$RUN/results/v3-churn" --output "$RUN/churn-connections.json"
```

`prepare/model` 不发 RPC。生成器从展开后的两端 argv 检查 arena、RX windows
和 retirement 配额，包含 active、prepared 和一轮异步回收预算；模型不是实测。
全局 TX 槽不乘连接 quota，RX/control 按配置窗口预留。distinct peer pool
首次 import 仍存在，完整网状 bulk 场景全局仍为 `O(N²)`。

`--connection_rounds` 在同一进程里执行 connect/load/drain/close；每个矩阵 case
和 repeat 仍重启双端。每轮 measure summary 保留 `round_index`、
`process_instance`；连接记录保留 setup/close 独立状态与时间。ready 不含首次
Rocket SETUP/RPC，TCP 本地 close 和 URMA 协议关闭回调也不是同一退役边界。

分析保留原始建链样本、SDK 注册/import 与缓存计数、prepared hit/miss、
各进程 RSS/PSS/VmHWM、池容量和高水位。缺测不代填零，不平均各轮 P99，
不把独立进程/主机的单调时间戳相减，也不将两端不同时间的内存峰值相加。
具体流程和判读见[双机指南](../../docs/fbthrift-analysis/16-two-host-workflow.md)。

## 2026-10-22 性能分析与优化对照入口

- `terminal_log_analysis.py`：离线解析已返回的终端列式证据，按 scope 字典、plan/run/role 保留单位与来源；重复打印去重，不增加实验次数。实际结论见[24 章](../../docs/fbthrift-analysis/24-20261022-performance-analysis.md)。
- `next_step.py print-existing --section os` / `--section record-new`：只补当前尚未返回的保存证据，自动分页；`record-old` 单独读取旧失败记录。报告退出 0 不等于原采集有效。
- BPF runner 对实际请求的每端验收工具退出和正值聚合，缺失/空聚合保存 `profile_capture` 失败，业务结果仍另存。`profile.roles` 必须非空且只含不重复的 server/client；明确未请求端是 `not_requested`。
- `tuning_plans.py CONTROL_PLAN --kind io-threads|allocator --output NEW`：只生成新计划与预算；增加 `--execute` 才启动双机、分析并分页打印。三次重复、固定全局负载、两端配置身份与失败状态均保留。完整执行块、依赖、运行时间及 allocator 对照限制见[指南第 4 节](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#4-本轮优化后的线程与分配器对照)。

新完整工作流结束后执行 `next_step.py print-workflow --workflow RESULT`，按该目录自身的选中计划自动打印全部数值及缺项；不使用旧 `terminal-next-step.json`。可以按 `--section cpu|app|transport|threads|os|record|bpf-syscalls|bpf-offcpu|identity` 分节回传。详见[指南 1.1](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#11-新工作流结束后一键打印完整数值)。


### 2026-10-23 定向验收与短链原因

[30章](../../docs/fbthrift-analysis/30-20261023-focused-performance-analysis.md)读取四份A–C终端日志，
`focused_terminal_analysis.py`按source/run identity区分control、app、OS和record，不合并P99。
D轮询8/32/64、F.2及G/H/I均已完成。当前按19章J验共享timer功能并执行六轮control，更新前检查无活动runner且测试资源空闲。

`retirement_workflow.py SAVED_WORKFLOW --output NEW_DIRECTORY`只生成6项计划：
原v3-churn/churn-pause中K4、共享池、prepared0的SEND/WRITE/READ，保持原连接轮数、pause和业务合同。
显式`--execute`串行运行、打印identity和池数值，首个runner失败后停止后续计划；源目录/原件不改。
新诊断字段`retire_pending_*`为gauge，`retire_blocked_*`/attempts/completions为累计counter，缺失不补零。
内存读取真实`HugetlbPages`，与smaps的Hugetlb字段分别呈现、不相加。
[操作及生命周期](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md)给出当前六项退役验收与定向打印步骤。


### 2026-10-23 F.2后的小规模对照

`focused_workflow.py`保留原计划的业务、资源、主机和窗口合同，先验证各采集层一致性，再应用明确记录的覆盖：

- `--group small|multi|medium|large`分别选64B/C1/K1、64B/C64/K4、64KiB/C4/K1、2MiB/C1/K1；原`hotpath`仍是前三项。
- `--variant tcp|send|write_imm|read`可重复，默认四种；`--print-existing`也可据此只读选中原件。
- `--poll-modes adaptive,busy`仅用于生成/执行新计划，可取单项子集；与`--polls-per-turn`互斥，TCP-only时拒绝。选中的URMA按mode展开，TCP不重复。
- `--print-section identity --print-section cpu --print-section transport --print-section threads`只控制新工作流结束后的终端节，原始采集不删减；默认仍all。`--print-existing`不接受此覆盖。
- `--max-bytes 131072`限制每个旧record的打印预算；省略/缺项与非零退出保留，不能静默称为完整。

当前`multi + send + adaptive,busy + diagnostic-control + repeats3`恰好6run，无app/stat/record/BPF。生成器不自动运行，只有`--execute`才执行。实际路径、一次执行块、窗口下界和错误处理见[指南G](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md)；已有记录只展开7个条件。工具专项覆盖见[24项验证](../../docs/fbthrift-analysis/validation/20261023-focused-selection.json)。


### G轮后的终态验收与idle cap

当前执行入口是[19章H](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md)。`retirement_workflow.py`的新计划默认专项`--retirement-wait-ms 5000`，只给client追加`--urma_retirement_wait_ms`并增加runner退出预算；普通benchmark默认0。`--summary-only`打印身份和各端终态证据，`--print-existing --summary-only`只读已保存六项。RPC/capture0不再等于resource通过；缺client末态返回not_observed/非零，timeout/failed保留输出后停止。

`focused_workflow.py --idle-poll-max-ns 10000`保留原adaptive/timer条件与一个上限候选各3次。只改两端idle max，原min/spin/turn/工作量不变；与其他poll覆盖互斥。条件表追加idle min/max，避免同名条件；候选非最优值声明。G.2七项record已齐，本次不重印。

### 2026-10-23 H已完成，当前I

I的六项双端资源验收通过，收尾等待降到30.5–46.3ms；两项timer record有效。当前只执行[19.J](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md)的31项共享timer功能验收及6次同制品control。`urma_notification_probe.py`只读打印当前kernel和已加载模块的`jfc_arm_mode`及身份，missing不解释为关闭；不修改驱动配置。完整H证据见[36章](../../docs/fbthrift-analysis/36-20261023-h-retirement-and-idle-cap.md)。

## TCP池定点profile（M之后）

`tuning_plans.py CONTROL --kind tcp-tx-pool --repeats 1 --profile-mode perf-record --output NEW_DIR`
生成2对计划；显式`--execute`才运行，不构建/部署。仅TCP64KiB/C4/K1，两臂继承原CPU/NUMA/线程/时间窗，
每端10秒、99Hz、DWARF8192，summary/no-inline解码60秒/端。另支持显式`bpf-syscalls`，不自动追加。
默认无profile仍是原3重复control。采样只允许repeats1，拒绝其他负载/已采样源，不能用profile代替control。

执行后workload_metrics和profile各打印一页、各受`--max-bytes`限制，profile紧凑输出前8热点/4线程，符号最多160字符。
`baseline_terminal --suite perf-record`显式打印采样运行，scope/end携带selected_suite；不同采样配置分别分组。
`profile_terminal --compact`用每线程列式数组及本地comm/dso字典压缩重复字段，原self/children比例、分母、全部TID份额与省略信息保留。
`profile_end.next_offset`非null时仅用`profile_terminal.py`续页，首run超预算可扩大只读页预算；
不因打印不全重跑。`tuning_end.status`只记录执行，另有`reporting_status`和`terminal_progress`记录打印结果，
有剩余run即reporting_status=incomplete。`page_complete`不保证所有运行热点已打印，需看remaining_runs。
N采样及1421只读补打印均完成；历史命令保留，当前操作见[19.O](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#o-baseline-v1)。

## P结果补打印与TCP/SG8定点record

`convergence_supplement.py P_ROOT`只读打印1621日志缺失的control condition9及已存CPU/app/线程。
默认5节，每节最多2页×32KiB，输出不足保留`section`/`next_offset`；不重跑、不改原分析，
旧文件缺少channel计时保持not_available。完整命令和执行寿命见[指南P.4](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#p-results-continuation)。

`convergence_workflow.py --phase perf-record --reference-control P_ROOT/gather-shared --point multi --arm tcp --arm gather8 --output NEW_DIR --execute`
只执行两对：TCP来自已验证的父control；核对父/子保存计划、实际合同、placement、线程、collector及二进制SHA。
去掉`--execute`只生成计划。已有33bb制品可先采这两对热点，再重建空progress和channel仪表修改，避免覆盖尚需分析的制品。
