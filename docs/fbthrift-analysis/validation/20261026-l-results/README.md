# L：48 次 RPC 基线的终端证据复算

输入是 [1030-002](../../../../tmp_log/20261026/1030-002)，312193 字节、506 行，SHA256：
`fcd964f6fa62632abbe19d16e6b98b0081cdeff18a2745e83a15e4d6e115e50b`。
输出 [20261026-l-results.json](../../evidence/20261026-l-results.json) 保存每个条件、每个 run、原始行号、窗口、计数覆盖率和比较结果。

在仓库根目录执行；只读已有日志，不连接目标机，不运行负载：

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-l-results/analyze.py --check
python3 -B -m unittest discover -s docs/fbthrift-analysis/validation/20261026-l-results -p test_analysis.py
```

不带 `--check` 时重建该 evidence JSON。8 项回归覆盖重复打印、缺失条件不补数、统计重算、同批 TCP 对照、K 制品与配置差异、计数覆盖和资源窗、冲突重印拒绝、QPS 校验。

## 完整性与身份

前面的 48 条 runner 结果全部 `completed`。307–402、410–505 行是两次相同的 baseline 打印，各 96 条 JSON；只保留一次，不能计成 90 个重复。
两个 `baseline_end` 都明确：16 条件，45 个 run 已打印，3 个 run 与 1 条 summary 被 102400 字节预算省略。403 行 `focused_end.capture_status=completed`、`print_returncode=2`，是打印不完整，不是 RPC 失败。

遗漏的是 c15：`WRITE_IMM/64B/C64/K4`。对应 runner 行：

| run_id | 行 | 可恢复 |
|---|---:|---|
| `0017-328d3f553c` | 156 | 参数、completed、error=null、两端原件取回状态 |
| `0025-9bd0d4d3c4` | 196 | 同上 |
| `0035-64eb801333` | 246 | 同上 |

不能从这些 runner 行恢复成功数量、QPS、RTT、CPU 或 transport counters。c15 的 condition、合同 hash 和实际 hugetlb profile 已打印；指标仍为 `null`，不是 0。补充打印已有原件即可，无须重跑这 48 次。

308/309 行双方身份各覆盖 48 个 run，server/client 可执行文件 SHA256 与 K 完全相同；server checkout 为 `26f85d7eeee3a2a40648ed526c7dccf0aebcb617` 且 clean，client 未提供独立仓库身份。checkout 更新不代表可执行文件变化。没有 SDK/provider 动态库内容哈希，不能宣称整套依赖身份相同。

合同：client `io_threads=1`，CPU `0-3`，NUMA0；server `io_threads=1/cpu_threads=3`，CPU `48-51`，NUMA1；closed-loop，warmup2s、measure15s，app/record/PMU/BPF 关闭。仍启用 1s 进程采集与 5s smaps，但本次紧凑打印没有输出这些明细。
URMA 为 adaptive/timer、spin50µs/min8µs、polls8/turn25µs、idle10µs–1ms、batch16/signal16；`shared_poll_timer` 未显式传参，白名单值为 null。完整合同仅有 hash，隐藏 env/argv 无法在此独立重算。不能把 null 解释成实测参数 0。

这与 K 的 fixed10µs/shared0或1 不同。本轮 SEND64B/C64/K4 的约75.3kQPS不能拿来证明 K 的121.7kQPS优化消失。双方可执行文件相同，但配置、运行时间和采样总体不同。

## 三次中位结果

`C` 是总在途上限，`K` 是连接数；本表写作 bytes/C/K。P99 为直方图桶上界，max 为各次最大值再取中位。每一列独立取中位，user/system 中位不可相加代替 total。各次原值和 min/max 均在 evidence 内。

| bytes/C/K | 传输 | QPS | 平均 RTT µs | P99 µs | max ms | client CPU µs/RPC |
|---|---|---:|---:|---:|---:|---:|
| 64/1/1 | TCP | 17591.867 | 56.491 | 64.511 | 0.473 | 7.117 |
| 64/1/1 | SEND | 47633.333 | 19.722 | 22.015 | 1.315 | 20.901 |
| 64/1/1 | WRITE_IMM | 37853.667 | 24.444 | 34.815 | 0.668 | 22.587 |
| 64/1/1 | READ | 38320.333 | 24.181 | 30.207 | 0.466 | 25.984 |
| 64/64/4 | TCP | 167687.800 | 351.780 | 438.271 | 2.272 | 2.092 |
| 64/64/4 | SEND | 75303.533 | 792.812 | 1081.343 | 1.739 | 5.130 |
| 64/64/4 | WRITE_IMM | 缺 | 缺 | 缺 | 缺 | 缺 |
| 64/64/4 | READ | 113000.933 | 500.523 | 712.703 | 3.367 | 6.844 |
| 65536/4/1 | TCP | 13953.200 | 283.499 | 356.351 | 0.716 | 44.174 |
| 65536/4/1 | SEND | 26936.867 | 136.984 | 176.127 | 1.377 | 24.899 |
| 65536/4/1 | WRITE_IMM | 52682.267 | 64.392 | 78.847 | 1.402 | 18.137 |
| 65536/4/1 | READ | 59097.200 | 60.173 | 75.775 | 2.377 | 16.409 |
| 2097152/1/1 | TCP | 185.467 | 5391.713 | 5636.095 | 5.769 | 1372.128 |
| 2097152/1/1 | SEND | 681.067 | 1422.936 | 1785.855 | 1.839 | 529.627 |
| 2097152/1/1 | WRITE_IMM | 1364.467 | 730.606 | 1023.999 | 1.067 | 345.205 |
| 2097152/1/1 | READ | 1345.067 | 741.325 | 827.391 | 1.066 | 365.281 |

45 个已打印 run 均 errors/timeouts/cancelled=0、parse_errors=0；33 个 URMA run 的两端 transport 17 个计数覆盖完整。c15 未打印的三次不能继承这些逐项零值。

## 能由本轮支持的系统认识

- 小包单并发：SEND QPS 是 TCP 的 2.708 倍，平均 RTT 减少65.09%，client CPU/RPC 增加193.67%。SEND client 近似业务窗平均0.996核，TCP约0.125核；SEND user18.061/system2.840µs/RPC。空轮询比约98.55%，提示轮询成本值得追踪，但计数比例不是 CPU 占比，也不能由进程均值断言某线程已经饱和。平均/P99 改善不意味着所有 max 改善。
- 小包 C64/K4：SEND QPS 比 TCP 低55.09%，RTT 高125.37%，CPU/RPC 高145.28%；client 近似平均0.385核，不像整个进程 CPU 饱和。client timer settime/read 中位550381/460825，WR/post约15.216。结合 K 的定向实验，应保留 timer/交接路径假设；本轮没有线程、offcpu 或请求阶段数据，不能给出阻塞点的 CPU 因果比例。
- 64KiB/C4：READ QPS 是 TCP 的4.235倍，client CPU/RPC 减少62.85%；WRITE 为3.776倍、减少58.94%。READ client 近似平均0.976核，下一步需要区分编码、应用、CQ 处理成本。TCP client minor faults 为766636/819304/823272，约3.66–4.05次/RPC；system CPU 中位36.218µs/RPC，明显高于 URMA。触页/分配是定向线索，minor fault 不是磁盘 I/O，也未证明它解释了全部 system CPU。
- 2MiB/C1：WRITE QPS 是 TCP 的7.357倍，CPU/RPC 减少74.84%；WRITE/READ 约是 SEND 的2倍吞吐。SEND WR/post约15.636，而 WRITE/READ约1；不能把更大批次当作性能优劣的单一标准。现有数据没有 native 设备时间，不能把730µs RTT拆成传输和编码的精确加和。
- 所有已打印 URMA 两端 adapter copiedTX/RX、pool miss、credit stall、uncertain post、protocol/write errors均0；due continuations为0。SEND registration_calls为每连接1，WRITE/READ为每连接2，总数随K变化；它们是生命周期计数，不应除以业务成功数，或仅凭总数断言每次注册发生的时刻。
- 12 个 URMA condition 的实际 profile 都是 hugetlb，包含缺失性能的 c15；profile的 mapped/logical bytes 与贡献连接数已保留。这不等于进程 RSS，未证明共享池所有权前不能直接相乘。client major faults均0，但 server/page reclaim/PSI/IRQ/链路统计未打印，本轮不能作整个系统无内存/调度/网络压力的结论。

CPU/RPC使用近似业务资源窗；本批 begin offset13.913–59.013µs，end offset13.206–61.098µs。QPS由 completion window 重算；RTT是 request cohort。transport覆盖预热/排空及连接寿命。不能跨这些窗口拼装可加的全RTT拆解，也不能用QPS反推未知阶段的耗时。

本轮优先补打印c15并固定这张同批参考表；再按小包轮询/交接、TCP64KiB分配触页、64KiB READ编码/CQ成本分别取少量定向证据。原语能力探针只能证明命令/设备信息，不能代替URMA原语性能基线。
