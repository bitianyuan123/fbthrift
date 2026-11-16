# 功能、性能和采样指南

本指南面向开发者与性能分析工程师。构建见[开发者指南](developer-guide.md)，配置含义见[配置参考](configuration.md)，
已有数值结论见[综合性能分析](performance.md)。以下是可执行方法和验收设计，不表示已在新库化制品上完成硬件验收。

## 1. 负载先于工具

| 用例 | 实际执行 | 用途与限制 |
|---|---|---|
| `noop_evb/noop_cpu` | 空返回，事件线程/工作线程分派 | 小请求协议与调度成本；不是原语链路时延 |
| `echo_evb/echo_cpu` | IOBuf业务字段；可共享backing或显式编码内容 | 分离IOBuf共享与注册输出；strict模式需明确输入注册/serialize_copy路径 |
| `serialize_evb/serialize_cpu` | 普通binary/string字段编码与物化 | 对照完整编解码及执行位置；不是免序列化负载 |
| `work_iterations>0` | handler中与输入相关的整数运算 | 观察业务计算掩盖/放大传输成本；次数不对应固定µs |
| `closed_loop` | 最多C在途，完成后下一EventBase轮补发 | 测固定并发吞吐；发生器补发间隔不在已完成请求RTT内 |
| `open_loop` | 全局rate_rps固定间隔计划到达 | 观察目标到达率下排队和丢弃；不是Poisson，需报告生成器迟到 |
| `connection_rounds>1` | 同进程连接、负载、排空、关闭多轮 | 检查资源归还；汇总RPC RTT不等于短连接建链时延 |

```cpp
// 当前client闭环的概念流程；每个IO线程有独立槽，不跨线程借槽。
on_start: fill_available_slots();
on_response_or_error(slot): record_result(); schedule_next_event_loop_turn(slot);
on_next_turn(slot): if (now < measure_end) submit(slot);
after_measure_end: stop_new_requests(); drain_submitted_cohort(); close_connections();
```

QPS按业务窗口内成功数计算；cohort记录窗口内发起操作的最终结果，包含排空后的完成。
两种计数不能互换。client RTT、同请求server阶段、线程CPU与生命周期传输计数各有独立分母。
P99为直方图桶边界，不按显示小数位解释精度。具体字段及六段时延见[性能分析](performance.md)。

## 2. 软件回归与原生用例

先构建所需目标，再运行CTest；`ctest -N`只列出注册项，不证明可执行程序存在。

```bash
ctest --test-dir .build-fbthrift-lab/urma/build -N
ctest --test-dir .build-fbthrift-lab/urma/build --output-on-failure
python3 -B -m unittest discover -s tools/fbthrift-build -p '*_test.py'
python3 -B -m unittest discover -s tools/fbthrift-lab/tests -p 'test_*.py'
```

| 现有本地测试 | 覆盖 |
|---|---|
| `fbthrift_transport_lab_histogram/client_stage/request_sampling/reply_timestamp/retirement_wait` | 统计桶、阶段顺序、抽样覆盖、响应提交时间戳、最终退役等待规则 |
| `fbthrift_response_factory` | Binary/Compact与Rocket metadata输出工厂、异常恢复、跨线程工厂寿命；软件分配来源验证 |
| `fbthrift_tcp_tx_buffer_pool`及`fbthrift_tcp_tx_pool_integration` | 池上限、释放、真实本机TCP进程间编码池行为 |
| `fbthrift_request_sampling_integration` | 多连接hash采样、全采且cap限制、关闭采样 |
| `fbthrift_urma_binding_test` | 薄Thrift能力绑定；不是UB设备测试 |
| `fbthrift_urma_prepared_pool_test` | 有界预备资源、补充、取消与关闭 |
| `fbthrift_urma_rocket_shutdown_test` | Rocket关闭、超时及持有缓冲，使用软件provider |
| `installed_folly_contract`（可执行文件`urma_folly_consumer`） | 安装库公开接口、CQ/EventBase、读写回调和寿命；源码开发模式可执行文件为`urmalab_transport_test` |

名称以上游注册的CTest为准，映射见[benchmark CMake](../../thrift/benchmark/transport_lab/CMakeLists.txt)、
[URMA RPC CMake](../../thrift/transport/urma_rpc/CMakeLists.txt)、[薄绑定CMake](../../thrift/transport/urmalab/CMakeLists.txt)。
Core/native、内存池及native ABI shim测试在[独立库](https://gitcode.com/m0_55516326/urmalib/tree/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/tests)运行。
软件provider可控制完成顺序与故障，不能证明真实设备DMA已停或硬件性能无回退。

fbthrift原生测试应保留原断言，替换建立传输的夹具后再验证URMA路径：

| 原生测试文件与选用项 | 要验证的行为 | URMA接入限制 |
|---|---|---|
| [RocketClientChannelTest](../../thrift/lib/cpp2/transport/rocket/test/RocketClientChannelTest.cpp)：`SyncThread`、`SyncFiber`、`ThriftClientLifetime`、`LargeRequestResponse` | 同步/纤程包装、客户端销毁、大请求响应 | 默认创建AsyncSocket；原样通过只证明TCP |
| 同文件：`SyncThreadOneWay`、`SyncFiberOneWay`、`SyncThreadCheckTimeoutPropagated` | 单向调用和超时传播 | 不把TransportLab unary通过等同这些语义已验收 |
| [StreamingTest](../../thrift/lib/cpp2/transport/rocket/test/StreamingTest.cpp)：`SimpleStream`、`RequestsOrder`、`ChunkTimeout`、`CloseClientWithMultipleActiveStreams` | 顺序、消费超时、多流断连 | 后续stream消息的注册分配覆盖另验；严格模式拒绝不是业务通过 |
| [SinkServiceTest](../../thrift/lib/cpp2/async/tests/SinkServiceTest.cpp)：`SimpleSink`、`SinkClientCancellation`、`SinkServerCancellation`、`ClientTimeoutNoLeak` | 双向取消、超时资源寿命 | 禁用项不自动启用；新增目标夹具及注册输出检查 |
| [InteractionServiceE2ETest](../../thrift/lib/cpp2/test/e2e/InteractionServiceE2ETest.cpp)：`BasicSync`、`SerialInteraction`、`StreamExtendsInteractionLifetime` | interaction状态、串行执行与流延长寿命 | 应用状态寿命不能由连接CQ完成代替 |

这些原生测试未由TransportLab构建自动注册。启用上游测试还需GTest等依赖；URMA夹具适配仍是后续工作。
纯内存协议用例可直接复用；涉及socket故障注入、TLS、fd传递的用例应保留TCP原测，再定义传输无关等价断言。
原生`ProtocolBench`适合编码器比较，单进程`RpcBench`不能代替双机URMA测试；并发/stream负载需分别确认构建依赖与实际连接路径。

## 3. 双机基本验收与一键入口

准备两个相同架构、匹配SDK/runtime的主机。控制端需可SSH到peer，代码、独立库和编译依赖由构建指南准备。
双端CPU/NUMA分别配置，不把绑核等同于独占CPU，也不假定设备一定在该NUMA节点。

在控制端定义环境后生成计划；下列变量必须由实际环境填写，不使用脚本的旧实验默认地址：

```bash
export FB_SERVER_ADDRESS=192.0.2.10
export FB_PEER=labuser@192.0.2.11
export FB_PEER_ROOT=/work/fbthrift
export FB_SERVER_CPUS=0-3 FB_CLIENT_CPUS=0-3
export FB_SERVER_NUMA=0 FB_CLIENT_NUMA=0
export FB_SERVER_DEVICE=YOUR_SERVER_DEVICE FB_CLIENT_DEVICE=YOUR_CLIENT_DEVICE
export FB_SERVER_EID=YOUR_SERVER_EID FB_CLIENT_EID=YOUR_CLIENT_EID
export FB_URMA_HEADERS=/path/to/deployed/include FB_PEER_HEADERS=/path/to/deployed/include
export FB_URMA_LIBRARY=/path/to/liburma.so FB_PEER_LIBRARY=/path/to/liburma.so
export URMALIB_PREFIX=/opt/urmalib

FB_HOST_ARGS=(
  --address "$FB_SERVER_ADDRESS" --peer "$FB_PEER" --peer-root "$FB_PEER_ROOT"
  --server-cpus "$FB_SERVER_CPUS" --server-numa "$FB_SERVER_NUMA"
  --peer-cpus "$FB_CLIENT_CPUS" --peer-numa "$FB_CLIENT_NUMA"
  --urma-device "$FB_SERVER_DEVICE" --peer-urma-device "$FB_CLIENT_DEVICE"
  --expected-eid "$FB_SERVER_EID" --peer-expected-eid "$FB_CLIENT_EID"
  --urma-eid-index 0 --peer-urma-eid-index 0
  --urma-bonding none --peer-urma-bonding none
  --urma-include "$FB_URMA_HEADERS" --peer-urma-include "$FB_PEER_HEADERS"
  --urma-library "$FB_URMA_LIBRARY" --peer-urma-library "$FB_PEER_LIBRARY"
  --urmalib-prefix "$URMALIB_PREFIX"
)
bash tools/fbthrift-build/run-server1.sh "${FB_HOST_ARGS[@]}" \
  --plan-only --suites functional,baseline --scale quick \
  --output /tmp/fbthrift-plan-new
```

此入口的URMA计划使用CTP；bonding选择必须与设备适配，RTP场景用手工C/S或修改明确的计划。
`--expected-eid`填写完整EID值，和EID index不同。输出目录必须新建，由工具创建；先核对输出目录中计划与索引的机器、命令、场景及预算。
`--plan-only`会写本地invocation、计划、索引并运行计划校验；不访问设备、不SSH、不构建、不发压。
删除`--plan-only`并换新`--output`后，默认串行执行preflight→build→deploy→run→analyze。
它会向peer部署私有应用及所链接的UrmaLab共享库，不替换系统liburma。`--skip-build`仍检查构建/二进制身份。
所有步骤在前台运行；Ctrl-C只停止工具拥有的进程，异常结束应先检查报告的残留PID再启动下一轮。

功能至少覆盖：TCP与URMA三种模式；64B、64KiB及设备能力允许的2MiB；普通binary与IOBuf编码；
双向字节校验、严格模式、正常drain、断连/取消，以及注册引用最后释放。大块SEND需更深RX/CQ，不能因不满足能力静默改用WRITE。
具体已生成计划与设备能力决定执行数，不把“quick”理解为一个RPC或固定耗时。
quick默认非功能组重复1次，full默认2次；上述baseline默认预热1秒、测量3秒，只适合快速检查。
需要三重复性能对照时，在相同终端保留`FB_HOST_ARGS`，明确生成另一份计划：

```bash
bash tools/fbthrift-build/run-server1.sh "${FB_HOST_ARGS[@]}" \
  --plan-only --suites functional,baseline --scale quick --repeats 3 \
  --warmup-ms 2000 --duration-ms 15000 --output /tmp/fbthrift-performance-plan-new
```

核对后删除`--plan-only`、将输出改为`/tmp/fbthrift-performance-new`执行。
`--warmup-ms/--duration-ms`在这里控制baseline comparison，功能门禁和诊断组仍采用各自计划窗口，必须检查生成计划。

性能对照先选择明确工作点：例如64B/C1/K1、64B/C64/K4、64KiB/C4/K1。
若单独裁剪为一个工作点、2个传输，3次重复×(2秒预热+15秒测量)共102秒名义业务时间；
上述一键baseline包含多个工作点/模式，不能据此估算为102秒。总数以生成索引为准，另含建链、排空、进程收尾和采集。
同一参数改变下交错运行两臂；对比均值、P99、QPS、双端CPU/操作和资源峰值，不能只取最高吞吐。

## 4. 应用打点与系统采集分轮执行

| 轮次 | 应用设置 | 采集与解释 |
|---|---|---|
| control | client/server sample_every=0；server enable_observer=false、profile_every=0、scheduler_sample_every=0 | 业务QPS/RTT及必要轻量资源快照，作为性能比较主体 |
| app | client sample_every=1000；server enable_observer=true，sample_every/profile_every/scheduler_sample_every=1000，预留records | 同请求阶段、编码解码、执行器/IO loop；检查cap/drop和采样覆盖 |
| perf-stat | 应用开关同control | cycles、instructions、task-clock、context-switches、cpu-migrations、page-faults；事件不可用明确记录 |
| perf-record | 应用开关同control；单个瓶颈工作点 | 99Hz、有界调用栈、线程覆盖、匹配ELF；不默认扩大到全部负载 |
| BPF | 独立诊断轮 | syscall、offcpu或指定PID栈；附加成本不能计入control |

只对已经选定的瓶颈工作点生成诊断计划；例如64B/C1的一组应用打点：

```bash
bash tools/fbthrift-build/run-server1.sh "${FB_HOST_ARGS[@]}" \
  --plan-only --suites app --diagnostic-points 64:1 --scale quick --repeats 1 \
  --output /tmp/fbthrift-app-plan-new
```

检查后移除`--plan-only`、改用`/tmp/fbthrift-app-new`执行。此时自动选择对应`diagnostic-control`和app，
两者独立运行；功能门禁仍会执行。需要符号热点时另选`--suites perf-record`，不自动追加BPF或全部负载。
参数`64:1`表示payload:全局inflight；连接数、执行方法、传输模式和采样窗口以所生成的cases/argv为准。

已有可移植执行计划可直接运行：

```bash
python3 tools/fbthrift-lab/run.py /path/to/plan.json \
  --output /tmp/fbthrift-run-new --validate-only
python3 tools/fbthrift-lab/run.py /path/to/plan.json \
  --output /tmp/fbthrift-run-new
python3 tools/fbthrift-lab/analyze.py /tmp/fbthrift-run-new
```

第一条只检查计划；执行/分析输出留在目标机，不提交。计划字段和生成器见
[plan.schema](../../tools/fbthrift-lab/plan.schema.json)、[v2_plans.py](../../tools/fbthrift-lab/v2_plans.py)。
修改计划时用生成器保持双端业务参数一致；不同C点若资源额度也变化，不能把性能变化只归因于并发。

手工采样已有诊断进程时，PID须来自本次启动，不按进程名任意附加：

```bash
FB_PID=12345  # 替换为当前诊断进程PID；先确认cmdline、启动时间和二进制。
perf stat -p "$FB_PID" -e task-clock,cycles,instructions,context-switches,cpu-migrations,page-faults -- sleep 10
perf record -p "$FB_PID" -F 99 --call-graph dwarf,8192 -o /tmp/fbthrift.perf.data -- sleep 10
```

两条在不同负载轮次运行；后者保存原件，权限/事件不支持时明确失败，不先修改系统策略。
系统观察配合`/proc/PID/task/*/stat`、`schedstat`、`status`、`smaps_rollup`、NUMA页分布、软中断/IRQ、
TCP重传及UB设备计数。CPU user/system、runqueue等待、offcpu等待分别解释；缺失PSI/设备IRQ归属不能填零。

```bash
# 原端点、匹配原ELF/DSO；只读perf.data，输出必须是新目录。
python3 tools/fbthrift-lab/decode_profile.py /tmp/fbthrift.perf.data \
  --role server --output /tmp/fbthrift-decode-new --timeout-seconds 300 --detail summary
# 已确认需完整栈时，换新目录并使用--detail full；默认不展开inline。
python3 tools/fbthrift-lab/syscall_focus.py "$FB_PID"
# 确认身份后，独立负载轮才增加 --capture，执行有界BPF采样。
```

解码超时不是RPC失败。优先关闭昂贵inline/树形报告，保留原perf.data、Build ID和匹配二进制，
不因打印或解码缺项重新发压。self为采样事件权重，children可重叠；均不能直接乘另一轮CPU/RPC计算函数耗时。
`syscall_focus`仅采有限sendto栈及fd来源，syscall名称本身不证明URMA数据经过TCP或SDK日志路径。

## 5. 只允许终端回传时

普通baseline和诊断control是不同suite。第3节的`functional,baseline`结果使用以下只读分析及逐运行表；
不要对它直接调用默认读取`diagnostic-control`的`baseline_terminal.py`。

```bash
FB_WORKFLOW=/tmp/fbthrift-performance-new  # 实际已完成的一键执行目录
FB_READOUT=$(mktemp -d /tmp/fbthrift-readout.XXXXXXXX)
python3 -B tools/fbthrift-lab/analyze.py "$FB_WORKFLOW/results/v2-comparison" \
  --output "$FB_READOUT/baseline-analysis.json"
python3 -B - "$FB_WORKFLOW" "$FB_READOUT/baseline-analysis.json" <<'PY'
import csv, json, sys
from pathlib import Path
workflow = json.loads((Path(sys.argv[1]) / 'workflow-index.json').read_text())
entry = next(p for p in workflow['plans'] if p['id'] == 'v2-comparison' and p['selected'])
runs = json.loads(Path(sys.argv[2]).read_text())['runs']
ok = len(runs) == entry['process_pair_runs'] and bool(runs)
out = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
out.writerow(['run', 'status', 'transport', 'mode', 'method', 'bytes', 'C', 'K',
              'window', 'latency', 'resource', 'success', 'window_ns', 'QPS',
              'latency_count', 'mean_us', 'P99_us', 'client_CPU_us_per_RPC',
              'resource_begin_offset_ns', 'resource_end_offset_ns',
              'error', 'timeout', 'cancelled'])
def scaled(value, divisor=1):
    return 'NA' if value is None else value / divisor
for run in runs:
    p = run['parameters']
    summaries = run['roles']['client']['summaries']
    ok &= (run['status'] == 'completed' and bool(summaries)
           and run['transport_validation']['status'] == 'valid'
           and run['urma_feature_validation']['status'] in ('valid', 'not_requested')
           and run['comparison_parameters']['measurement_profile']['layer'] == 'baseline'
           and all(not run['roles'][role]['parse_errors'] for role in ('client', 'server')))
    if not summaries:
        out.writerow([run['run_id'], run['status'], 'MISSING_CLIENT_SUMMARY'])
    for s in summaries:
        w, h, c = s['window'], s['success_latency'], s['resource_window']
        ok &= all(x.get('status') == 'valid' for x in (w, h, c))
        ok &= all(value is not None for value in
                  (w.get('successful_rpc_per_second'), h.get('mean_ns'), h.get('p99_ns'),
                   c.get('cpu_seconds_per_successful_rpc')))
        ok &= all(w.get(k) == 0 for k in ('error', 'timeout', 'cancelled'))
        ok &= all(s['cohort'].get(k) == 0 for k in ('error', 'timeout', 'cancelled'))
        out.writerow([run['run_id'], run['status'], p.get('transport'),
                      p.get('transfer_mode'), p.get('method'), p.get('payload_bytes'),
                      p.get('inflight'), p.get('connections'), w.get('status'),
                      h.get('status'), c.get('status'), w.get('success'), w.get('elapsed_ns'),
                      w.get('successful_rpc_per_second'), h.get('count'),
                      scaled(h.get('mean_ns'), 1000), scaled(h.get('p99_ns'), 1000),
                      scaled(c.get('cpu_seconds_per_successful_rpc'), 1e-6),
                      c.get('begin_offset_from_application_window_ns'),
                      c.get('end_offset_from_application_window_ns'),
                      w.get('error'), w.get('timeout'), w.get('cancelled')])
print('READOUT', 'complete_valid' if ok else 'INCOMPLETE_OR_INVALID',
      'observed_runs', len(runs), 'expected_runs', entry['process_pair_runs'])
raise SystemExit(0 if ok else 2)
PY
```

该表逐次输出，不合并P99、不跳过失败运行；`NA`表示缺失。CPU是client近似业务窗，偏移一并打印。
末尾非`complete_valid`时，先检查本地新分析文件中的状态和原运行缺项；只读补分析不会重跑负载。
此表是业务表现摘要，不能替代线程、系统和阶段证据；记录原参数、实际页型和制品身份后再做比较。

第4节app诊断workflow则使用下面的有界打印器；record命令仅适用于确实执行过perf-record的workflow：

```bash
python3 tools/fbthrift-lab/baseline_terminal.py /tmp/fbthrift-app-new \
  --suite diagnostic-control --max-bytes 65536
python3 tools/fbthrift-lab/baseline_terminal.py /tmp/fbthrift-app-new \
  --suite app --max-bytes 65536
python3 tools/fbthrift-lab/system_terminal.py /tmp/fbthrift-app-new --section cpu --max-bytes 32768
python3 tools/fbthrift-lab/system_terminal.py /tmp/fbthrift-app-new --section app --max-bytes 32768
python3 tools/fbthrift-lab/profile_terminal.py /path/to/record-workflow \
  --mode perf-record --max-bytes 32768 --top 8 --thread-limit 4
```

输出预算按完整记录分页。末尾检查`next_condition`或`next_offset`、省略计数和缺项；非空则按打印命令/游标继续读取。
`capture_status`、打印完整性与性能验收是三件事。摘要足够时不打印全部原始栈；必须保留样本分母、未知符号、
丢弃/截断、线程覆盖与工具错误。终端摘要无法恢复未保存的perf.data，因此原件始终留在采集端。

## 6. 稳定性与后续验收

| 场景 | 必须检查 |
|---|---|
| 持续连接与慢消费者 | TX/RX信用与描述符有界、回压可恢复、无热路径临时注册/隐式扩容 |
| 反复建链与关闭 | 活动/Prepared/退役/隔离分别计量；FD、窗口、导入活跃引用回到预期，不以汇总RPC成功代替 |
| 提交不确定、设备错误、peer消失 | 不重放未知操作，不提前free；隔离容量有限且错误可观测 |
| 跨线程IOBuf最后释放 | owner唤醒与资源归还正确，业务超时不等于DMA停止 |
| stream/sink/异常/压缩/TLS | 原生语义加注册内存覆盖；目前未全面硬件验收，不能从普通unary外推 |

先有限功能循环，再选择代表负载做30分钟/24小时持续运行；这是新增能力的验收设计，不是已完成结果。
当前主要性能问题按[性能报告的定向实验](performance.md)推进，不要求重复历史全景采集。
每项优化先列假设、实际命中计数、固定比较参数与拒绝条件；同时评估尾延迟、CPU和资源，避免只优化均值。
