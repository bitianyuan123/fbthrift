# 1055-003 record 独立审阅

审阅对象：[1055-003](../../../tmp_log/20261027/1055-003)。仅审阅已回传终端和现有工具源码；没有启动目标负载、重新录制、重新解码目标原件或修改采集工具。全量业务和阶段数据由本轮主证据另行保存，本记录只说明 record 完整性、归因边界和最小补印。

## 采集及打印完整性

日志47–48行确认已独立保存两端应用 ELF。server SHA256 为 `68037ade8026fbb16af971ba73ce701fcbb90851ea192b47fbed0035d9b3ea1e`，client 为 `40dfffbbd18d21c3aa0b3edad3cb09998b82efd2e04467096d5c69cf39854af2`；与 record 的 `binary_requirements` 一致。备份目录为 `/home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra/elf`。该日志证明保存步骤成功，不等于已经逐一验证系统库、SDK 和 vDSO 的历史符号文件。

新 record 目录为 `/home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra/record-c256`。两对业务都完成；`profile_capture` 四端返回0，四份 decode 均 `valid`，没有失败步骤。配置为64B、K4、C256、每对预热2秒＋业务15秒；perf 请求499Hz、10秒、`dwarf,8192`、不展开inline。实际事件名为 `cycles:P`。499Hz是请求频率，不能将各端样本数强行除以499推算CPU时间。

| 端点 | Run ID | 样本数 | sampled/reported TID | 解码秒数 | self/children原表完整读取 | 日志行 |
|---|---|---:|---:|---:|---|---|
| TCP server | `0000-274ec8fcf2` | 11744 | 13/13 | 2.175 | 是/是 | 262–267 |
| TCP client | `0000-274ec8fcf2` | 3351 | 6/6 | 1.357 | 是/是 | 298–303 |
| URMA server | `0001-fa88f14d3b` | 10555 | 16/16 | 2.025 | 是/是 | 330–335 |
| URMA client | `0001-fa88f14d3b` | 4191 | 10/10 | 1.459 | 是/是 | 369–374 |

合计29841个样本。四端 self `samples_column_sum` 与各自 inventory 精确一致；所有原表 `invalid_rows=0`、`truncated=false`，原表报告 `lost_samples_as_reported=0`。这是已报告的丢样数，不是对硬件采样及展开质量的无损保证。

327行首个 `profile_end` 给出 `next_offset=1`；328行确实继续第二页，402行最终 `next_offset=null`、`remaining_runs=0`、`read_errors=0`。403–404行记录打印和采集均完成。因此没有待续的业务/profile页，不需为完整性重跑或重录。Top8、每端Top4线程是有意压缩输出，不能称为丢失原件；`perf_self_totals` 在这些筛选之前汇总了所有已读线程和符号。

## self 分母和仍未知的部分

以下数值是每端本次 `cycles:P` 原 self 表的百分比，分母各自独立。它们不是CPU利用率，也不是完整15秒RPC业务窗的时间分解。表中百分比来自两位小数原行的相加，因此 self 总和无需恰好100；不能重新归一化或以`100−总和`命名丢失样本。

| 指标 | TCP server | TCP client | URMA server | URMA client |
|---|---:|---:|---:|---:|
| 所有原self行之和 | 99.78 | 99.93 | 99.37 | 99.77 |
| 匿名地址self | 22.83 | 29.23 | 23.00 | 21.82 |
| libc匿名地址self | 10.21 | 16.53 | 8.99 | 10.13 |
| vDSO匿名地址self | 12.62 | 12.70 | 13.73 | 11.10 |
| 应用DSO匿名地址self | 0 | 0 | 0 | 0 |
| kernel DSO self | 11.41 | 8.69 | 11.51 | 21.78 |
| `urmalab::`字面self | 0 | 0 | 4.56 | 8.58 |
| `timerfd`字面self | 0 | 0 | 1.06 | 5.46 |
| `clock_gettime`字面self | 0.76 | 0.44 | 0.62 | 1.14 |
| `RequestContext`字面self | 11.79 | 2.17 | 11.63 | 2.22 |
| `ThrottledLifoSem`字面self | 9.24 | 0 | 7.37 | 0 |
| `CPUThreadPoolExecutor`字面self | 4.03 | 0 | 3.25 | 0 |

来源为267、303、335、374行。`unknown_symbols=0`只表示没有字面`[unknown]`行；匿名十六进制地址仍占上述权重，不能称为符号完整。`symbol_quality.status=not_assessed`也明确没有提供完整符号质量验收。

应用DSO本次没有匿名self行，与1009旧record解码时应用ELF已经被替换的情况不同。这里可以使用具名应用路径作热点定位；仍不能把vDSO的`0x49c`、`0x4bc`、`0x4cc`直接命名为clock。后续解析必须验证录制Build ID及对应ELF区间。

`ThrottledLifoSem`组包括名称中含该模板参数的队列函数，例如283/354行的`PriorityUnboundedBlockingQueue<..., ThrottledLifoSem>::addWithPriority`；9.24%或7.37%不能全部归为信号量等待。`CPUThreadPoolExecutor`组也含模板名称。字面组可能相交，不可相加；`Children`累计权重更不可相加或当作函数自身成本。

## 当前可以定位到哪里

URMA client的首线程占本端self的99.72%（376行）；TCP client首线程为99.93%（305行）。本轮首要排查对象因此是客户端IO执行路径，而不是仅因存在CPUThreadPool线程就转向该线程池。

URMA client的 `do_timerfd_settime.part.0` self为3.55%，`el0_svc`为3.51%，`malloc`为3.40%（387行）。四个URMA SDK DSO合计self2.40%，`urmalab::`字面8.58%，kernel DSO21.78%。这些数字支持继续定位timer系统调用、轮询推进和IO调度；不能把kernel21.78%全算为timer，不能把SDK2.40%或Core8.58%解释为传输全部成本。

同一次record业务窗的客户端 `RUSAGE_SELF`（253、257行）提供另一类证据：

| 指标 | TCP | URMA |
|---|---:|---:|
| total µs/RPC | 1.862970 | 3.128625 |
| user µs/RPC | 1.691928 | 2.181274 |
| system µs/RPC | 0.171041 | 0.947351 |
| voluntary context switches | 13962 | 1136432 |

它们是带perf采样的15秒业务运行，与10秒perf请求窗口有区别；边界本身标为近似业务窗。可以说“该次URMA客户端同时出现较高system CPU及大量自愿切换，timerfd为具名热点”，不能说“全部自愿切换由timerfd引起”，也不能将self百分比乘上此处或control的CPU/RPC得到函数成本。

两种传输server都有明显RequestContext和任务队列路径，支持将CPU/EVB对照作为调度路径的因果实验。但相近的self百分比不证明两者绝对CPU消耗相同。server的本地CPU采样窗尚未与客户端RPC计数建立可信对应；216、227行明确拒绝跨主机单调时钟归一化。此边界仍不能由本轮record关闭。

## 最小下一步：一个已有端点的有限调用关系

没有发现本轮collector失败、漏页或足以要求改动工具的确定缺陷。现有数据足以选择优化路径，尚不足以证明“URMA引入的主要CPU瓶颈已消失”。不追加全景、BPF或第二次相同record。

若主线需要确认timer调用者，只对当前URMA client原件执行一次已修复的focus工具：

```bash
cd /home/bty/dev_fbthrift
LAB_Y_ROOT=/home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra
python3 -B tools/fbthrift-lab/profile_focus.py "$LAB_Y_ROOT/record-c256" \
  --run-id 0001-fa88f14d3b --role client --timeout-seconds 45 \
  --buildid-cache "$LAB_Y_ROOT/elf/debug" \
  --symbol-contains urmalab --symbol-contains SharedPollTimer \
  --symbol-contains clock_gettime --symbol-contains timerfd \
  --symbol-contains malloc --top-addresses 8 --top-callers 12 --max-bytes 32768
```

该命令不运行RPC、不录制新样本。45秒为能力探针、流解析和ELF检查共用预算，初始元数据、有界读取及收尾可略超；终端上限32KiB。默认私有缓存仅用于隔离perf的隐式写入，`--buildid-cache`指定已有只读符号来源。日志只证明专用缓存保存了应用ELF，未证明包含目标vDSO；因此vDSO可能继续missing。匹配ELF中若无有效函数区间，也必须保留unknown。

只使用有Build ID依据的具名调用者。若返回2，先看新加入的`empty_stack_samples`、`malformed_frame_samples`、`depth_limit_exceeded_samples`及最多4条坏行；不要为得到`complete`反复录制或删除未知样本。该一次补印的目标是确认或否定具体timer/Core调用路径，不是要求解析全部历史匿名地址。只有出现明确缺少哪一个文件或哪一种边界时，才选择保存对应ELF、追加一个对照端点或补有界仪表。
