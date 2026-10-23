# I 两个 record 的可复现核对

输入是 `tmp_log/20261023/1619-017` 的既有终端打印，输出是
`evidence/20261023-i-record.json`。本脚本不启动 RPC、perf、SSH，也不把
31 功能、6 退役、重复打印和两个 record 合并为性能重复轮次。

```bash
python3 docs/fbthrift-analysis/validation/20261023-i-record/analyze.py --output docs/fbthrift-analysis/evidence/20261023-i-record.json
python3 -m unittest discover -s docs/fbthrift-analysis/validation/20261023-i-record -v
```

两个 record 使用同一制品：server `2ac90014…`，client `d9855c7f…`；server
checkout `219f6fa1…` 只是采集时源码状态，不代替二进制构建溯源。G、H
控制轮的制品不同，证据保存其身份但不合并性能数字。I 每组只有一次
10 秒、99 Hz、`dwarf,8192` 采样，没有新增 control。

- baseline/cap 两端分别为 819/469 与 1400/848 样本，4 个 decode 均约
  1.00–1.16 秒完成；8 张表读取完整，报告 lost=0，线程覆盖有效。
- client 主线程 self 权重为 99.90% / 99.94%；server `ThriftIO0` 为
  64.89% / 65.85%，另三个 CPU worker 合计约 35%。这些是采样事件权重，
  不是 CPU 使用率，0.00% 线程仍可有非零样本。
- client `do_timerfd_settime.part.0` self 2.78%（12 样本）→4.01%（31），
  `el0_svc` 3.43%（15）→7.45%（50）；支持继续减少 timer 相关系统调用，
  不能把 `el0_svc` 全部归给 timer。`skb_queue_tail` 2.54%、
  `pthread_spin_lock` 2.28% 也不能单凭名称归给 SDK 日志。
- 当前 top8 × top4 TID 打印了 220 个符号行；选中 TID 内另省略 3808 行，
  36 个 TID 未打印符号明细。Children 前八大多是 EventBase/线程入口，
  这些累计比例相互覆盖，不能相加；完整调用链仍只在目标 raw 文件中。
- 未解析的 vDSO/libc 地址保留原文，不推断为时钟、复制或分配函数。
  单个样本可能有超过 1% 的权重，不能用样本数比例替代 period 权重。

下一项可执行工程对照是同一 EventBase 共享最早 deadline 的 timer，保持
每连接 PollingPolicy、turn budget、超时和唤醒语义；所有权、取消、跨线程
释放、回调重入和关闭须先通过软件测试。功能验收后，在同一新制品上固定
min=max=10us，仅对比独立 timer/shared timer 各三轮 control。
I 只支持这条路径的优先级，不证明该实现已经降低 CPU。
SDK 日志归因与完整 timer/read/epoll 拆分仍需栈/FD 或更完整的已保存报告；
不能通过删除锁、禁止日志或修改默认 busy 策略来替代证明。

测试拒绝未完成分页、采样失败、截断表、线程覆盖缺口、隐藏资源参数漂移、
缺失/重复符号与执行，并检查输出与原文行号一致。
