# J 日志去重与线程复核（2026-10-26）

[1800-019](../../../../tmp_log/20261023/1800-019) 与
[1719-018](../../../../tmp_log/20261023/1719-018) 是同一批 J 结果。
前者以后者原有 102,927 字节为完整前缀，只增加 30 字节 shell 提示符；
393 个 JSON 对象、6 个 control 的 run ID、身份、采样及打印数据逐项相同。
功能仍是原来的 31 项，control 仍是 shared 0/1 各 3 次，不能当作另 6 次重复。

`analyze.py` 按终端自带 `columns` 解码，跨 cpu/transport/threads 重复打印按键去重，
重复键但值冲突会报错。吞吐及 client CPU/RPC 从原始成功数、时间和资源快照重算；
逐项比对[旧 J 证据](../../evidence/20261023-j-briefing.json)中的条件和测量值。
输出保留源行号、文件 SHA256、原始线程值和测量窗口，不根据字段缺失补零。

在仓库根目录执行：

```bash
python3 docs/fbthrift-analysis/validation/20261026-j-log-review/analyze.py --check
python3 -m unittest discover -s docs/fbthrift-analysis/validation/20261026-j-log-review -p 'test_*.py' -v
```

结果：[可复算证据](../../evidence/20261026-j-log-review.json)。这次只有本地证据分析，
没有新硬件执行、部署、采集或运行时修改。

## 性能结论和进一步缩小的范围

原 J 结论不变：QPS 中位 +1.82%，三次范围重叠；client 近似业务窗 CPU/RPC
6.662888→6.341395µs（−4.83%），系统态 −13.67%、用户态 +3.27%；client
近似业务窗自愿切换 +160.26%。完整表格见[报告 38](../../38-20261023-shared-timer-results.md)。

已有线程打印还能把增加范围缩小到 I/O 执行线程，但不能确定具体阻塞调用：

| 各自线程观察窗的中位数 | shared 0 | shared 1 | 变化 |
|---|---:|---:|---:|
| client 最高 CPU 线程自愿切换 | 602,043 | 1,587,081 | +163.62% |
| client 其他 9 个线程自愿切换合计 | 9,518 | 9,511 | −0.07% |
| client 最高 CPU 线程 runqueue wait | 2.276ms | 4.070ms | +1.794ms |
| client 最高 CPU 线程非自愿切换 | 20 | 18 | −10.00% |
| server `ThriftIO0` 自愿切换 | 456,355 | 850,919 | +86.46% |
| server 其他已打印线程自愿切换合计 | 521,464 | 513,886 | −1.45% |
| server `ThriftIO0` runqueue wait | 2.392ms | 2.056ms | −0.336ms |

client 每次 10 个线程全部打印，最高 CPU 的 `fbthrift_transp` 占已打印自愿切换
98.45%→99.40%。源码默认只有一个 benchmark EventBase worker，线程名本身未声明
owner 角色；精确归因应增加显式 owner TID/角色证据或捕获该 TID 的等待栈。
server 每次 19 个线程打印 16 个，三条被省略，不能宣称覆盖全部 server 线程。
以上线程窗口是各 TID 的首末观察，不是 client 业务资源窗口；不能拿两套增加量
相除宣称对业务窗差额解释了某个百分比。

这些值不支持把问题描述成 CPU 抢占或运行队列饱和。物理 timer read 减少和自愿切换
增多不矛盾：一次 EventBase 迭代可能处理多个已经就绪的独立 timer FD；`read` 计数
不是进入阻塞的次数。共享 timer 改变了回调和 epoll 等待的排列，是可检验的解释，
但目前没有 `epoll_wait` 调用/返回统计、off-CPU 栈或精确 owner 业务窗口，不能直接
把所有增加归于 epoll、futex、timerfd 或某个锁。

## 传输、内存与瓶颈边界

在同一连接寿命统计内，可以计算已有计数之间的比值：

```python
empty_poll_fraction = empty_polls / poll_calls
actual_send_batch = send_wrs / post_calls
completion_amortization = send_wrs / send_cqes
timer_coalescing = poll_timer_dispatches / poll_timer_read_events
```

client 外层空 poll 占比中位 98.778%→98.789%，server 98.526%→98.603%；
这说明调用数量多数没有完成项，不能解释成 CPU 时间的 98%。client 每次 post 平均
约 15.997→15.998 WR；server 13.943→15.566（+11.64%），选择性发送完成的
WR/CQE 比值相同。配置 batch=16 在这组数据中确实接近实际批量上限；继续单纯增大
batch 不一定解决最主要的等待。

adapter TX/RX 拷贝字节、pool miss、远端信用停顿、协议错误和不确定 post 均为 0。
这支持已有池化及适配器无 staging 路径正常工作，不证明整个 RPC 没有编码写入、
对象分配或内存带宽限制。client 近似业务窗 major fault 均 0、minor fault 为 1–2；
client/server 进程观察窗 major fault 也为 0。RSS 峰值仅是采样最大值（中位约
36.34→37.85MB 和 137.80→138.07MB），不能替代注册池预算和完整驻留峰值。

日志没有新的 app 阶段、PMU、record、BPF、OS 或 UB 端口硬件计数。已有 RTT 无法拆成
串行可加的序列化、网络、队列、handler 时间；timer 迟到均值也不能相加成 RTT。
下一次只需同制品、同负载、同窗口的 owner 等待/系统调用证据以及无采样 control，
不需要重复全量性能矩阵。
