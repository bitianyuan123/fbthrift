# N.0 SDK 原语结果复算

输入是[1403-007 终端日志](../../../../tmp_log/20261026/1403-007)，只处理其中的44条 `sdk_*` JSON，
不执行设备命令、不读取测试机文件、不将其后的RPC采样结果混入SDK成绩。
日志共106948字节、152行，SHA256为
`c2309898b920a41ed464cf931f45fc41a99794e20b55dc12ecef0e2ba63aff9e`。

[证据JSON](../../evidence/20261026-n-sdk-results.json)保存原始端点结果、退出与工具SHA、首轮实际配置、
源行号、每条JSON的哈希，以及逐列复算的中位/范围。18对进程均完成，36端点退出0，18份client表齐全。
READ_LAT的被动server没有测量表，不能把它记为缺失client成绩；也不把双端表当作两次独立重复。

| 条件 | 三次client原始值 | 三次中位 | 当前用途 |
|---|---|---|---|
| SEND64 latency，`t_avg[us]` | 1.80 / 1.80 / 1.79 | 1.80 | 当前工具口径的低在途参考 |
| READ64KiB latency，`t_avg[us]` | 3.67 / 3.56 / 3.67 | 3.67 | 当前工具口径的完成参考 |
| WRITE64KiB latency，`t_avg[us]` | 2.87 / 2.87 / 2.91 | 2.87 | 当前工具口径的低在途参考 |
| SEND64 BW，`BW average[MB/sec]` | 42.61 / 456.28 / 198.04 | 198.04 | 最大/最小10.708倍，不作为稳定容量值 |
| READ2MiB BW，原工具单位 | 78777.48 / 78384.53 / 78737.68 | 78737.68 | 观测极差/中位0.499%，保留为当前配置参考 |
| WRITE2MiB BW，原工具单位 | 76112.12 / 76368.94 / 75839.49 | 76112.12 | 观测极差/中位0.696%，保留为当前配置参考 |

三次只检查复现程度，不建立统计显著性或设备上限。SEND64的原始Mpps为
`0.698149 / 7.475691 / 3.244699`，不能挑最好一次作基线。
WRITE_LAT client所报max为9.12 / 49.84 / 11.70µs，平均值接近并不意味着尾部无抖动。

计量边界：

- 实际order为unknown，`tool-default`与旧explicit-OL失败分开记账，不改RPC Native的OL策略。
- 端点工具SHA均为`3bafd1548899a3e9fc2d8d5de85ef131945811bac3f8f072bc2e7558a8f67724`。
  plan中的kernel/device/EID来自之前保存的probe，不是本轮重新查询；工具SHA逐端点重查，不代替动态库身份。
- 终端只打印了repeat0六条件的12份配置，后两轮24份配置文本没有打印，保存在目标stdout。
  全argv和当前checkout SHA也没有回传。不能仅凭同计划认定实际配置与CPU亲和完全相同。
- 参考UMDK `adcf6e5…` 的SEND/WRITE latency除以2，READ除以1，还对极端样本作处理。
  目标源码对应关系unknown，因此保留`t_avg`、`99%`、`t_max`列，不改称RPC RTT或原始全样本最大值。
- 参考源码的`MB`分母为2²⁰；本轮BW、字节数与Mpps数值也与该分母相容。证据保留原表头，
  不把78737.68误写成十进制MB/s后换算物理线速，不用实际进程寿命作带宽分母。
- `BW peak=0`对应请求不计算peak；average和message rate均非0。
  `CQ Moderation=16`是完成频率配置，不是已测每16个WR一个CQE，也不是硬件中断合并次数。
- 没有本轮SDK CPU、调度、post/CQE、设备计数，不能将SEND_BW抖动归因于抢占、绑核、CQ或驱动。

下一步先只读补出SEND_BW三次（index1/11/12）的argv与实际配置；再围绕该条件采集有限的双端CPU、
调度和资源证据。不为这一项重跑整套18对，也不从SDK时延中减去RPC时延构造“软件开销”。

在仓库根目录复算和验证：

```bash
python3 docs/fbthrift-analysis/validation/20261026-n-sdk-results/analyze.py --check
python3 -m unittest discover \
  -s docs/fbthrift-analysis/validation/20261026-n-sdk-results -p 'test_*.py' -v
```

9项测试覆盖：重复/缺失条件、错误order/二进制、缺失client表、被动READ表、配置省略、单位表头变化、
汇总误算和强杀。测试不模拟硬件性能；[manifest](manifest.json)固定输入、实现与输出文件哈希。
