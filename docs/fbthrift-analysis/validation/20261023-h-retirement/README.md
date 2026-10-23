# H 轮退役：终态通过，通知处理成本仍在

证据：[1548-016](../../../../tmp_log/20261023/1548-016) 第 82–92 行；
[逐项结构化复算](../../evidence/20261023-h-retirement.json)。
在仓库根运行 `python3 docs/fbthrift-analysis/validation/20261023-h-retirement/analyze.py`
可重建 JSON；脚本只读已保存的终端日志，不连接测试机。

目标采集到的仓库 HEAD 为 `227250e17655dd9ab24a060dd18e937024c9d7f5`，
server SHA256 为 `59d1ad069685052d9d2513d3013ca9613f75ca57f7ef17ec95737b4a847d2fda`，
client 为 `cdb000085bdb8d3e1bad4b44a94514e9a38d0b0c5e10dc1f3fb0a9953012ea36`。
HEAD 是采集时工作区身份；二进制 SHA256 作为实际制品身份。两端内核报告
`6.6.0-666.0.7.138.oe2403sp3.aarch64+`。

| 原文行 | 模式 | 轮间暂停 ms | server wait / events | client wait / events | client 末等待 ms |
|---|---|---:|---:|---:|---:|
| 85 | SEND | 0 | 76,274 | 76,272 | 573.646 |
| 86 | READ | 0 | 132,011 | 132,015 | 1,026.474 |
| 87 | WRITE_IMM | 0 | 128,087 | 128,085 | 976.938 |
| 88 | SEND | 20 | 76,137 | 76,134 | 566.446 |
| 89 | READ | 20 | 134,959 | 134,956 | 1,042.152 |
| 90 | WRITE_IMM | 20 | 129,267 | 129,265 | 988.402 |

每个端点均完成 20 次 provider 退役；连接、活动 import 引用、TX/RX 在用和隔离资源均归零；
没有非零 pending stage、wait/FD 错误或 async fault。client 的新增
`after_retirement_wait` 快照与 `retirement_wait.metrics.pending_retirements == 0`
补齐了 G 轮缺失的最终观察。六组资源验收通过。

这里的 wait 是 SDK 通知读取，events 是通知记录数，不是 RPC 数、CQE 数或硬件 IRQ 数。
client 末等待从全部 worker 销毁之后开始，服务于所有已退役/待退役连接；不能计入
单 RPC RTT，也不能视为单连接删除耗时。五轮共 20 个连接仍不足以证明持续短连接
建链率、最大隔离资源占用和长时间稳态容量。

## 通知为什么这么多

当前源码可分解成三条独立路径：

```cpp
// 应用路径：PollingConfig::usesCqEvents()
if (busy || (adaptive && idleFallback == Timer)) {
  // 不订阅 CQ 通知 fd；Core::progress 仍轮询 CQ。
}

// 本地驱动源码：udma_construct_jfc_ctx()
ctx->arm_st = jfc_arm_mode ? UDMA_CTX_NO_ARMED
                           : UDMA_CTX_ALWAYS_ARMED;

// 本地聚合 SDK：bondp_wait_jfc()
ready = epoll_wait(virtual_jfce_fd, ...);
for (physical_jfce : ready) {
  count = urma_wait_jfc(physical_jfce, 1, 0, &physical_jfc);
  urma_ack_jfc(&physical_jfc, &one_event, 1);
  output[actual++] = physical_jfc->jfc_cfg.user_ctx;
}
```

本地 `kernel` 仓库为 `b4dd2fe430c3639bee54ae12d50b7db124211a04`：

- `drivers/ub/urma/hw/udma/udma_jfc.c:23`，第 32–35 行设置 ARM 状态。
- `drivers/ub/urma/hw/udma/udma_main.c:1710`，`jfc_arm_mode` 参数默认 0，权限 0444。
- `drivers/ub/urma/uburma/uburma_event.c:65`，通知写入独立链表；第 125 行的 JFCE 回调入队；
  第 361–365 行在 wait ioctl 返回记录时从链表取出并释放。

本地 `umdk` 仓库为 `adcf6e5c624a633aeff9df423c3458c822a55e28`：

- `src/urma/lib/urma/bond/bondp_api.c:2383`，聚合 wait 对每个就绪物理 fd 只请求一条记录；
  第 2435 行 virtual ACK 为空函数，因为 physical ACK 已在 wait 内完成。
- `src/urma/lib/urma/core/urma_cmd.c:2545`，physical wait 走 ioctl，接口本身支持多条返回。
- `src/urma/hw/udma/udma_u_jfc.c:822`，poll 读 CQ 并更新消费索引；没有读取 JFCE 通知链表。

这些源码解释了一个可验证的原因：关闭应用 CQ watcher 后，若目标驱动仍为 Always ARM，
CQ 轮询可以正常前进，内核通知链表却会继续积累，留到退役时读取。目标 sysfs 值和实际
模块与本地源码的对应关系尚未回传，当前只能列为源码支持的假设。
本轮没有修改全局驱动参数。

H 轮每次 SDK wait 恰好返回一条，支持聚合 SDK 单条获取的解释；每次 provider 退役
平均读取约 15.97–15.99 条，说明 16 批上限已经运行。SEND 每连接约 3,807–3,814 条，
READ/WRITE 每连接约 6,404–6,748 条。把 quota 改大只会减少退役轮数，不能减少通知总量。

## 本轮后续修改

原 `RetirementService` 在完整扫描后固定睡眠 2 ms；benchmark 的 1 ms 是末态观察采样。
源码旧调度的近似量级为：

```text
每连接平均睡眠量级 = 通知数 / 20 个连接 / 每次16条 * 2ms
SEND: 约476ms；READ/WRITE: 约801–843ms
```

此式排除了连接错峰、SDK 执行、调度和并行清理，不能作为实测时延归因。
它说明已有通知可消费时固定退避值得移除。

新实现位于 [Core](../../../../thrift/transport/urmalab/Core.cpp) 和
[NativeProvider](../../../../thrift/transport/urmalab/NativeProvider.cpp)：

```cpp
bool retired = Core::retireResources(resources, &retryReady);
if (retired && resources.use_count() == 1) {
  release_entry();
} else if (!retired && retryReady) {
  // 持续轮转 cursor；其他连接得到一次机会后可立即重试。
  next_retry = now;
} else {
  next_retry = now + 2ms;
}
// 服务线程每turn最多32次provider调用或250us，随后yield；cursor不重置。
```

`retirementRetryReady()` 默认 false。Native 只有消费了正数通知/CQE/flush 项，且仍因
notification/CQ/flush 未清空而阻塞时才返回 true。peer 未静默、错误、资源删除失败、
外部 lease 未释放保持退避。提示不能替代 `retire() == true`，不能授权解注册或释放内存。

每次 `wait_jfc` 前，包括每次退役的第一批，都先确认 FD 为 POLLIN；每 provider 每次仍
最多 16 批。ERROR、CQ 清理、flush 后的最终 FD 判空与删除顺序保持完整。
250us 是 `Provider::retire()` 调用间检查预算，不能限制单次 provider turn，也不能抢占正在执行的 SDK 调用。

新 virtual 改变 C++ ABI；源码派生类可沿用默认 false，旧二进制 provider/应用必须
和 SDK 一起重建。没有新增公共头文件，也没有承诺二进制兼容。

## 仍需降低的成本与下一次检查

1. 快重试减少固定睡眠，不减少通知/ACK 总量；目标回收时间和后台 CPU 是否改善尚未测定。
2. SDK 内把物理 wait 的 `count=1` 改为有界批量可减少 syscall；必须保留物理 JFC 映射、
   每条 ACK、错误与公平语义。它属于匹配目标版本后的 SDK 修改，不能在应用里直接读取 JFCE fd。
3. 停止不必要的通知生成应优先使用有明确能力/语义的每 context/JFC 配置。
   本地 `jfc_arm_mode` 是全局只读模块参数，不能作为当前应用自动调参项。
4. CQ 通知合并已有参数入口；其收益取决于目标驱动 ARM 模式及 CQE/通知比例，不能仅凭
   调大计数或超时便认定通知总量会按比例下降。

下一次保持原六组短连接条件，复核双端 20 完成、所有资源终态与错误计数，比较
`elapsed_ns`、`retire_attempts`、wait/events 和 wait/attempt。同步打印两端 kernel/boot、
`jfc_arm_mode` 实际值及模块身份。完整 RPC 性能矩阵不需要因此重跑。
新快重试的本地验证记录见 [JSON](../20261023-h-retirement-retry.json)；
H 轮通过的是修改前制品，不能用于宣称新调度已在硬件验证。
