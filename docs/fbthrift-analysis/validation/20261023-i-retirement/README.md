# I 轮退役：H→I 对照与通知接口审阅

原始输出：[1619-017](../../../../tmp_log/20261023/1619-017)；对照
[H 轮](../20261023-h-retirement/README.md)；结构化结果
[i-retirement.json](../../evidence/20261023-i-retirement.json)。

```bash
python3 docs/fbthrift-analysis/validation/20261023-i-retirement/analyze.py
```

脚本重新检查两份终端日志中的 24 个端点验收对象，再按传输方式和轮间间隔配对。
I 的六项均执行完成，server/client 每项各退役 20 条连接；active、TX/RX in-use、
quarantine、import active refs、pending 全部归零，wait/FD error 和 async fault 为 0。
client 的 `retirement_wait.status=complete`、5000ms 预算、起止时间和终态快照一致。
I 的验收位于原文 107–112 行，汇总结束位于 114 行。

| 条件 | H client 末等待 ms | I client 末等待 ms | 降低 | H/I 倍数 |
|---|---:|---:|---:|---:|
| SEND，pause 0ms | 573.646323 | 30.506205 | 94.6821% | 18.804 |
| READ，pause 0ms | 1026.474406 | 45.319626 | 95.5849% | 22.650 |
| WRITE_IMM，pause 0ms | 976.937726 | 45.266726 | 95.3665% | 21.582 |
| SEND，pause 20ms | 566.446163 | 30.541945 | 94.6081% | 18.546 |
| READ，pause 20ms | 1042.152249 | 46.342068 | 95.5532% | 22.488 |
| WRITE_IMM，pause 20ms | 988.402192 | 45.285106 | 95.4184% | 21.826 |

`降低 = (H.elapsed_ns - I.elapsed_ns) / H.elapsed_ns`。
每项为一次执行，不是多重复中位数。末等待在 worker 析构后开始，是 client 进程的剩余
退役观察时间；不能除以 20 当作连接销毁时延，也不是 RPC 时延或退役线程 CPU 时间。
部分退役在业务执行期间已经完成，当前打印不足以重建每连接从提交到释放的时间线。

两轮打印的全部执行参数（包括 capacity model）逐条件相同：64B、C4/K4、5 轮连接、
adaptive/timer、process pool、prepared=0、batch/signal=16。H 制品为 `227250e176`，
I 制品为 `219f6fa14b`，I server 仓库 clean；本地日志入库提交 `f970a1e87c` 不是目标
运行时版本。I server/client SHA256 分别为 `2ac90014…` / `d9855c7f…`，原文 104–105 行。
两轮同时含 timer 时刻复用变化；这不是仅更改一个变量的 A/B。结果与已验证的退役机制
一致：旧扫描每轮固定睡 2ms，新版在取得通知/CQ/flush 进展后有界重试，32 次 provider
调用或 250µs 后让出，持续 cursor 公平轮转，无进展/错误/外部 lease 等待仍退避 2ms。
250µs 只在 `Provider::retire()` 调用间检查，不能限制单次 provider turn 或阻塞 SDK。

## 通知工作量仍然存在

| 条件 | server H→I wait records | 变化 | client H→I wait records | 变化 |
|---|---:|---:|---:|---:|
| SEND，0ms | 76,274→77,089 | +1.0685% | 76,272→77,078 | +1.0567% |
| READ，0ms | 132,011→134,753 | +2.0771% | 132,015→134,756 | +2.0763% |
| WRITE_IMM，0ms | 128,087→128,475 | +0.3029% | 128,085→128,469 | +0.2998% |
| SEND，20ms | 76,137→75,672 | −0.6107% | 76,134→75,674 | −0.6042% |
| READ，20ms | 134,959→133,787 | −0.8684% | 134,956→133,782 | −0.8699% |
| WRITE_IMM，20ms | 129,267→129,630 | +0.2808% | 129,265→129,633 | +0.2847% |

十二个 I 端点仍为 `retire_wait_calls == retire_wait_events`，平均一次 SDK wait 得到
一条记录。每连接平均约 3784–6740 条通知；这不是 CQE 数，也不是物理 IRQ 数。
六组 compact retirement 输出没有逐轮成功 RPC 总数，不能把百分比解释为单位 RPC
通知量的变化。可确认的是尾部等待大幅减少，原有通知数量级未消除。仍需单独测量持续
短连接的资源高水位、admission、退役 CPU 和稳定性，不能由 5 轮/20 条连接验收推导容量。

## 目标通知配置与本地机制

I 原文 67、71 行读取了两个节点 `/sys/module/{cdma,udma}/parameters/jfc_arm_mode`，
四个值均为 `0`。逐模块的 `srcversion`、加载模块 note 内容的 SHA256、version、taint
在两端一致；各端 boot ID 不同。`cdma` 没有 version 字段，保留 missing。
note SHA256 不是 ELF Build ID，也不能证明模块与本地源码逐字一致。
H 没有同类探针，不能补写成“H 已验证相同配置”。

本地 kernel `b4dd2fe430c3` 的 `udma_construct_jfc_ctx()` 将 normal JFC 的
`jfc_arm_mode == 0` 映射为 `UDMA_CTX_ALWAYS_ARMED`。结合 I 的实际参数、业务采用
timer 而退役存在大量记录，证据进一步支持“应用不调用 rearm，驱动仍可产生完成通知”。
这仍没有识别 bonding 活跃物理路径、各 JFC 的实际硬件上下文和 IRQ 数。
不能仅因加载了 cdma/udma 就认为两者都承载当前连接。

本地 UMDK `adcf6e5c624a` 的通知处理为：

```cpp
// 源码流程缩写；文件、行号、SHA256 见 source-references.json。
bondp_wait_jfc(virtual_jfce, requested_count, timeout, out) {
  ready_fds = epoll_wait(virtual_jfce.fd, requested_count, timeout);
  for (physical_fd : ready_fds) {
    n = urma_wait_jfc(physical_jfce, 1, 0, &physical_jfc);
    if (n > 0) {
      urma_ack_jfc(&physical_jfc, one_event, 1);
      out.push(physical_jfc->jfc_cfg.user_ctx); // 对应 virtual JFC
    }
  }
}
// physical UDMA wait → urma_cmd_wait_jfc → ioctl → 内核批量取出事件。
// 当前 physical ioctl 上限 MAX_JFCE_EVENT_CNT = 16；bond 路径只请求 1。
```

原生 NativeProvider 已传 `kPollBatch`，继续增大应用请求值不会绕过上述 physical
count=1。bond virtual ACK 是空操作，真正 ACK 在 physical wait 后完成。
本地 `BONDP_USER_CTL_GET_JFCE_FD_LIST` 仅返回物理 FD，不提供完整的批 wait、
physical→virtual 映射及 ACK 契约，不能当作可以直接 `read(fd)` 的替代接口。
直接设备的公开 `urma_wait_jfc()` 已有批量能力；当前 bonding 路径没有现成、语义等价的
应用级开关。可在 SDK 的 `bondp_wait_jfc()` 内有界批取物理记录，保持输出容量、
各 FD 公平性、每条 physical ACK、错误和虚实映射；需要匹配 SDK 版本的独立修改及测试。
若使用 fd-list 与 provider 内部命令函数构造专用实现，也必须承担同样的生命周期合同，
不应进入通用应用传输层或伪装成可移植 API。

## 按 JFC 不绑定 JFCE：可实现的下一项，尚未启用

不能把当前状态写成“SDK 完全没有按 JFC 避免用户通知的能力”。源码存在如下路径：

```cpp
urma_jfc_cfg_t cfg = ...;
cfg.jfce = nullptr;
urma_create_jfc(ctx, &cfg); // core API 不拒绝；bond 也可传递到 physical JFC
// urma_cmd_create_jfc: jfce_fd = -1
// uburma_cmd_create_jfc: 没有要求 jfce_fd >= 0
// uburma_jfce_handler: 无有效 jfce 时不进入 uburma_write_event
```

这样可避免用户通知记录的分配、排队及 wait/ACK 积压；`udma` 的 normal JFC 初始化
仍由模块参数决定 `arm_st`，所以不能称为“硬件免中断”。公开头把 `jfce` 标为 Required，
而本地实现接受空值；目标 SDK 未打印完整能力版本和该路径的功能结果，不能直接作为
默认保证。`non_blocking` 控制 delete 等待事件 ACK 的行为，不是通知关闭位；
`rearm(solicited_only=true)` 是选择 solicited 通知，也不是通用 disarm。

建议功能契约及必需工程点：

| 路径 | 明确的实现要求 |
|---|---|
| 配置/能力 | 增加显式 `completion_notifications=disabled`，默认保留现状；只允许 busy 或 adaptive/timer。输出请求值、实际 JFCE 创建状态、provider 身份。空 JFCE 创建失败须报告，不静默退回或假装无通知。 |
| create/connect | 跳过 JFCE create/fcntl，JFC 传 nullptr；共享进程池的连接、预备连接必须采用一致且可核对的配置。CQ、Jetty、JFR、segment 和 async channel 照常创建；wire descriptor 不因此省略 DMA 必需信息。 |
| poll/arm/eventFd | CQ poll 保持；eventFd 返回 −1。初始化、attach 和策略变更必须拒绝 event/idle-event，无有效 FD 不能悄悄不注册 watcher。arm/consumeEvents 不得伪造成功；正确配置下不应调用。 |
| wakeup | 保留本地 release eventfd、owner callback、timer/busy 调度和异步错误 watcher；无 JFCE 不代表所有唤醒通道均可删除。 |
| retire/ACK | 从创建起无 JFCE 才能跳过完成通知 drain/FD-empty；仍必须 peer quiesced、Jetty ERROR、CQ/flush、有界重试、对象删除与外部 lease 隔离。async event ACK 保留。禁止运行中直接断开已有 JFCE 以丢弃已上报的 ACK 责任。 |
| error/rollback | JFC 创建失败、后续资源创建失败、异步错误、delete EAGAIN、连接断开均需无空指针/泄漏；完成事件与异步故障是独立通道，不能一并关闭。 |
| 验收 | 配置/终态输出显式区别“未创建 JFCE”和“已创建且 FD 判空”；仅前者允许 wait/FD-empty 都为 0。继续要求完成数、active/quarantine/pending 全零，不能把 0 通知当资源已回收证明。 |

本轮只完成审阅，没有修改运行时。下一步共享 timer 改动应先独立验证；随后对无 JFCE
模式做模拟 provider 的非法策略、创建回滚、错误与退役测试，再在匹配的目标 SDK 上做
显式开启的功能/退役和小范围性能对照。其收益应分别记录为“用户通知积压减少”与
“目标 IRQ 是否变化”，不能用前者代替后者。若要真正按 JFC 禁止硬件通知，需要正式的
provider/driver 能力；当前核对的普通 JFC 公共属性只有 moderation，没有 disarm 字段。

外部源码文件、准确行号、git 身份和 SHA256 见
[source-references.json](source-references.json)。本次未连接测试机，未改模块参数、SDK
或传输运行时；只根据返回终端及本地源码分析。
