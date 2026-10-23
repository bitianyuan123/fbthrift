# 1400/1405：OS、线程、record、退役证据

输入仅为 `tmp_log/20261023/1400-013`、`1405-014`；旧 OS 比较使用 `1256-012`。
未连接目标、未修改采集器、未重跑负载。结构化结果为
[20261023-f2-os.json](../../evidence/20261023-f2-os.json)。源码版本、打印版本、安装二进制分别记录。

```bash
python3 -B docs/fbthrift-analysis/validation/20261023-f2-os/analyze.py \
  --output docs/fbthrift-analysis/evidence/20261023-f2-os.json
python3 -B -m unittest discover \
  -s docs/fbthrift-analysis/validation/20261023-f2-os -p 'test_*.py' -v
```

6 项回归检查通过：执行完成与回收失败分开、OS 字段与 boot、旧投影恢复、退役计数、record 选择边界、线程省略。
JSON 中 `os.rows` 使用 `metric_names/units/statuses/windows_ns` 字典；`null` 保持缺失，不填零。
所有行号是原始终端文本物理行。`tabular_parser_diagnostics` 的 18 条 JSON-like 提示来自
9229–9298 行功能 smoke 的多行 JSON；支持多行 JSON 的入口解析无错误，性能表无冲突。

## 1. 完成度与身份

| 1400 事件 | 证据行 | 结果 |
|---|---:|---|
| before control | 4384 | 48 项执行完成，打印返回 0 |
| functional 三计划 | 9521–9524 | 22+7+2 项 passed，缺失 0；不据此验收短链资源回收 |
| retirement | 9579 | 6 项执行/身份/打印返回 0；回收计数另判 |
| after | 17182 | 48 control、16 app、16 record，执行完成，打印返回 0 |
| 身份覆盖 | 321、9559、10116 | before 96、退役 12、after 160 条 host 记录完整 |

before 安装制品为 server `cfd1f457…bc53394`、client `98f8e93d…a01eb6`；after/退役为
server `381a8cc4…dd27f`、client `48411eb6…428c7b`，见 319–320、9557–9558、10114–10115 行。
server checkout 在 before 已是 `89bd640bf3`，不能把 checkout SHA 当成旧安装制品的构建来源。
内核均为 `6.6.0-666.0.7.138.oe2403sp3.aarch64+`；perf 工具仍为先前 sp4 版本。

before/after 的 server boot 均为 `7dae4b14-c8cf-43a5-a108-8e9601164ee6`，client 均为
`e6d72766-dfdb-4510-8595-a7ea3845eafb`；两者都已区别于旧 D/wire 的 boot。
因此本轮 before/after 可在同 boot 下比较；旧故障消失不能归因于应用补丁。

## 2. OS 与旧投影恢复

1400 的 96 control 共 192 个 OS segment，读取错误、原件截断、指标预算省略、设备身份预算省略均为 0；
本分析列出的 required 字段均存在。IRQ、disk、network 的已跟踪记录没有无效差分。
PSI 的 cpu/memory/io 三项在全部 192 段仍为 `not_found`，这不是有效的零压力证据。

1405 第 41 行独立 reporter 为 `c2c1b646c86802eabc3191505e2592b9ae95aafc`，模块 SHA256 为
`87c24fea268881af97843fb9297b513f42743f1fae76923c3ee5eafb2a5be5bf`。
第 147 行 `OS_REPRINT_EXIT=0`。只打印 D 索引 67–89、wire-before 索引 0–11，共 35 run/70 segment。
按 `(source, run_id, identity)` 与 1256 对齐：读取字节/行数一致，共同指标的数值、状态、窗口完全一致。
53 个端点分别恢复 `pgfault`、`pgmajfault`、`pswpin`、`pswpout`、`pgscan_direct`、`pgscan_kswapd`、
`Tcp.RetransSegs`、`TcpExt.TCPTimeouts`；每项恢复 53 个端点。required 缺失和指标省略均为 0。
网络字段改成独立 Top16 投影，未展示的闲置接口不等于原始文件丢失。这 35 项不增加执行次数。

新 F.2 内存：192 段 `MemAvailable` 均非零；server `MemTotal=267721555968` bytes，client
`267721486336` bytes，before/after 全程不变，分别比旧 wire-before 多 4096 bytes。
相比旧异常 after 两端各多 4GiB+4KiB；旧 4GiB 缺口不再出现，但并非与旧 before 逐字完全相同。
`Hugetlb=18874368000` bytes 全程不变。before 各端点窗口最小 Available 范围
232865280000–237308366848 bytes，after 232529100800–236966440960 bytes。
这些是不同窗口的范围，不是某一时刻两端总内存。

| 指标 | before：96 端点窗 | after：96 端点窗 |
|---|---|---|
| host `pswpin/pswpout`、`pgscan_direct/pgscan_kswapd` | 全 0 | 全 0 |
| host `pgmajfault` | 2 个端点非零，最大 2 | 1 个端点非零，48；15586 行 client |
| 进程 `major_faults` | 全 0 | 全 0 |
| host `Tcp.RetransSegs` | 11 个端点为 1，其余 0 | 4 个端点为 1，其余 0 |
| host `TcpExt.TCPTimeouts` | 全 0 | 全 0 |
| process `read_bytes` / `write_bytes` | 读取全 0；写入最多 32768 bytes | 同左 |
| host iowait tick 增量 | 最大 4 | 最大 2 |

这组证据不支持 swap、直接回收、存储阻塞或 TCP 超时是本轮主因。host major fault 不能归为 benchmark fault。

硬件 CEQ 仍存在：after K4/64B 三次 control 的 `ubase2-ceq-0` 增量中位数为
SEND server/client 210562/241801（15482、15490、15554 行），READ 779025/850613
（15454、15458、15502 行），WRITE 962267/1004176（15478、15510、15550 行）。
这些 host 窗口约 22.23–22.35 秒；2MiB URMA 约 18.4–18.7 秒，TCP 约 17.1 秒，均不能当成 15 秒业务窗。
软件 `arms/cq_wakeups/cq_event_calls=0` 不能推出设备无中断。IRQ Top16、主机共享和缺队列归属限制仍保留。

## 3. 线程、CPU 与 K4 等待候选

线程打印共 2821 条；before/after control 各有 36 个 server 端点每项省略 3 个线程，合计各 108 条；
after app 另省略 36 条。client 线程均展示。所有 control 已打印 TID 的最大 runqueue 累计等待为
24.676580 ms（15023 行，after SEND64/C64/K4，server `ThriftSrv.N2`），不再出现旧 D 秒级 IO 排队观测。
这个最大值只覆盖已打印线程。不能把未显示线程写成零等待。

control 的 192 个进程 CPU 记录均 valid；server 96 个 CPU bounds 为 not_computed，
client 72 bounded/24 partial_bounds。线程 CPU 及 context switch 是各自首末采样窗口累计，不直接除以业务成功数。

after K4/64B 三次 control：

| 模式/owner | CPU 秒中位数 | runqueue 毫秒中位数 | voluntary switch 中位数 | 行号 |
|---|---:|---:|---:|---|
| SEND client 最忙 TID | 6.17 | 0.42867 | 110902 | 15011、15043、15075 |
| SEND server ThriftIO0 | 8.45 | 0.53000 | 154371 | 15022、15054、15086 |
| READ client 最忙 TID | 11.87 | 1.31100 | 185957 | 15143、15175、15207 |
| READ server ThriftIO0 | 15.22 | 0.51638 | 105827 | 15154、15186、15218 |

client 存在多个相同 `comm=fbthrift_transp` 的 TID，以上每轮按 CPU 选最忙 TID，再计算三轮中位数，未把同名辅助线程混成一个线程。
SEND server 三个 worker 各约 1.71–1.72 CPU 秒，每线程约 12 万 voluntary switches。
低进程平均核数不直接证明某个阶段没有瞬时饱和；但已见 IO/worker 交接和定时推进值得优先做单变量验证。

单个 SEND K4 run `0018-f6a830e643`：13218 行 client `timer_waits=508502`、
`requested_timer_ns=45454190000`、`timer_wakeups=462528`；13221 行 server 对应
511588、37831570000、432651。相邻 transport 行 13217/13220 的 `poll_timer_wake_late_ns`
分别为 6582657229/8378580162。都是多连接累计，可以重叠；requested 包含未走到 timer 回调的安排，
lateness 是已到期回调的累计迟到，不是 RPC 的延迟，也不是进程总睡眠时间。
此处 credit stall 为 0，不能用远端信用不足解释等待。

## 4. Record 完整性与可用热点

16 项新 record、32 个端点，capture/decode/thread inventory 全 valid；64 个 self/children 表读取未截断、
无 invalid row、报告 lost samples 均为 0。解码 0.898–1.158 秒，中位 1.050 秒；每端样本 137–1633。
这次没有此前 300 秒解码问题。

终端仅 Top4 TID × 每 TID/表 Top3 符号，累计省略 257 个 TID 选择和 22160 条符号表行。
Self 分母是独立 profiler 窗的事件采样权重，不是 CPU 使用率；Children 会重叠。
原始调用链仍为 `raw_only`。未展示某函数不能据此判为开销消失。

| 条件 | self 观测 | 行号 |
|---|---|---:|
| SEND64/K4 server IO | `el0_svc` 2.64%，vDSO 0x4bc 2.30%、0x49c 2.13% | 16219–16221 |
| SEND64/K4 server worker | `AtomicNotificationQueue` 2.12% | 16243 |
| SEND64/K4 client | vDSO 4.58%、`el0_svc` 4.50%、`bondp_poll_jfc` 4.21% | 16267–16269 |
| READ64/K4 server IO | vDSO 3.03%、`el0_svc` 2.17%、`Core::pumpBulk` 2.08% | 16616–16618 |
| READ64/K4 client | `el0_svc` 5.05%、vDSO 4.50%/4.16% | 16664–16666 |
| SEND2MiB server worker | libc 0x99cf8 22.21%、0x99cf0 14.18%、`Lease::reset` 6.26% | 15631–15633 |
| SEND2MiB client | libc 0x99cf8 37.46%、0x99cf0 8.89% | 15674–15675 |
| READ2MiB server worker | libc 0x99cf8 35.18%、0x99cf0 20.18% | 16117–16118 |
| WRITE2MiB server worker | libc 0x99cf0 32.60%、0x99cf8 16.49% | 16717–16718 |
| TCP64KiB server/client | `__arch_copy_to_user` 19.56%/33.74% | 15726、15768 |
| TCP2MiB server/client | `__arch_copy_to_user` 13.14%/29.37% | 16812、16853 |

K4 children 主要显示 EventBase 祖先：SEND server 57.76%/client 90.48%，READ 60.79%/88.95%。
这些祖先不能定位 timerfd、epoll、sendto 或 futex 的具体成本。上述 libc/vDSO 地址尚未符号化，不能擅自命名为 memcpy、memset 或 clock_gettime。

## 5. 退役失败与最小下一步

六组 pause0/20ms 的三种传输都完成 RPC，但 12 个端点 `retire_completions=0`。
`retire_attempts == retire_wait_calls == retire_wait_events == retire_notify_fd_ready == retire_blocked_notification_empty`。
wait empty/again/interrupted/errors 与 notify FD empty/errors 全为 0；字段完整、不是缺失补零。

| 模式 | pause ms | client/server attempts | counter 行 |
|---|---:|---:|---:|
| SEND | 0 | 2444 / 14700 | 9561 |
| READ | 0 | 2440 / 14784 | 9564 |
| WRITE | 0 | 2428 / 14844 | 9567 |
| SEND | 20 | 2776 / 15492 | 9570 |
| READ | 20 | 2860 / 15472 | 9573 |
| WRITE | 20 | 2832 / 15271 | 9576 |

server active/windows/quarantine/pending notification 均为 20；client active/windows 为 20，
quarantine/pending 为 16。client 最后 4 条可仍在最终快照生命周期内，但前 16 条和 server 20 条没有完成退役。
provider 尚未 retire 完成，不能用“仅业务引用未释放”解释全部现象。
SEND HugeTLB 状态为 12MiB、WRITE/READ 为 20MiB；client smaps Private_Hugetlb=0 与 status 有值的不同快照口径仍保留，不能说未用大页。

后续不需重采全景：

1. Native：优先核对目标 SDK 的 wait/ACK/JFCE FD 合同、是否重复报告同一对象、以及聚合 epoll 子 FD 的就绪状态。
   每次只补有界序列的返回值、JFC 身份、ACK 数、FD readiness；保留 CQ/flush/peer quiescence 和 DMA 释放条件。
   回收修复验收先用同六个短链条件，必须独立检查 completion 与窗口/引用回落，不能只看 RPC 退出码。
2. K4：复用既有控制组，仅比较 adaptive/timer 与有界 busy，保持 polls-per-turn、连接数、线程和负载一致。
   对比 CPU/RPC、吞吐、RTT 分布、timer 安排/实际回调/lateness、空 poll 和交接计数；busy 有收益才继续缩小退避与 owner 公平性问题。
   已有 Top3 record 不足以给 syscall 等待排序，先只读展开对应 run 的 self/children；需要 off-CPU 或 syscall/FD 归因再定向采一次。
3. 大包：先补保存二进制/build-id 对应的 libc/vDSO 符号与相关偏移反汇编。
   只有确认是物化/编码写入、库复制或填零后，才决定 payload 复用、序列化接口或 allocator 试验；零 staging 不等于这些成本已经消失。
4. CEQ：保留实际 IRQ/队列归属和驱动计数，不能仅凭软件 event counter 为 0 关闭通知或 SDK 恢复所需的锁。

上述是现有证据支持的优化/取证顺序，没有在本分析中改变默认策略或宣称新候选已取得目标收益。
