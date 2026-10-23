# G.2：七项已有 record 展开

输入：[1500-015](../../../../tmp_log/20261023/1500-015)，与
[1400-013](../../../../tmp_log/20261023/1400-013)逐项对齐。
本分析只读取终端文本，不访问目标，不把 G.1 或 G.3 的新制品/负载合入旧 record。
机器证据：[20261023-g-record.json](../../evidence/20261023-g-record.json)。

```bash
python3 -B docs/fbthrift-analysis/validation/20261023-g-record/analyze.py \
  --output docs/fbthrift-analysis/evidence/20261023-g-record.json
python3 -B -m unittest discover \
  -s docs/fbthrift-analysis/validation/20261023-g-record -p 'test_*.py' -v
```

4 项回归检查通过；其中包含变异检查：数值改变、非同一符号的名字替换不能被当作补打印。
JSON 保留两个日志的 SHA256、每个原始行号、原文百分比列、样本列、DSO、TID、事件名和省略数。

## 1. 完整性与源版本

G.2 在 1278 行打印 `FOCUSED_RECORD_PRINT_EXIT=0`。七个 `profile_end` 均为
`page_complete/read_errors=0`；`remaining_runs` 是原 16 项目录的分页余量，不代表当前选择漏打印。

| 条件 | 原 run_id | 1500 profile_run 行 | 1400 原采样窗的样本数 server/client |
|---|---|---:|---:|
| TCP 64B/C64/K4 | `0003-576f01ae44` | 148 | 1161 / 319 |
| SEND 64B/C64/K4 | `0006-b72a80a749` | 307 | 816 / 448 |
| WRITE 64B/C64/K4 | `0009-0eae52d530` | 475 | 1381 / 836 |
| READ 64B/C64/K4 | `0010-9a8cf9f9b8` | 643 | 1331 / 827 |
| SEND 2MiB/C1/K1 | `0000-cadb0d57f8` | 814 | 643 / 425 |
| SEND 64KiB/C4/K1 | `0008-3fac4559cb` | 967 | 1092 / 709 |
| TCP 2MiB/C1/K1 | `0012-d1b0980aee` | 1135 | 543 / 269 |

14 个端点 capture、decode、thread inventory 全 valid；28 张 self/children 源表未截断，
无 invalid row，报告 lost samples 均为 0。实际打印限制是 **Top8 符号 × Top4 TID**，
仍省略 110 个 TID 选择、10517 条符号表行；不是全线程、全符号或调用栈导出。

对齐结果：7 个 profile_run、14 个 capture、14 个 decode、28 张表元数据、166 个 TID 权重
与 1400 逐字段相同。原 Top3 的 298 条符号全部保留，数值/事件/样本/DSO/TID 一致；
18 个原来截断的名称被展开。另新增 438 条符号展示，共 736 条，未新增采样或重复实验。
这次打印的 decode elapsed 是保存的 F.2 解码记录，不是 G.2 又执行了一次 profiler/decode。

捕获制品仍是 F.2 的 `89bd640bf3`：server
`381a8cc4d73922432dfd131a8376e64302744034f67dfb492a10b190274dd27f`，client
`48411eb6ec2fc5c071d8672f689954bfe63b8b426ffb13824994944b12428c7b`。
身份来自 1400 的 10114–10116 行，覆盖原 16 项 record。1500 第 66 行的 checkout
`a759218cbfaaf60dac298dff32d4c2d48c54b48b` 属于当前操作会话；G.1/G.3 新二进制不能替换历史捕获身份。

全部 record 为独立 10 秒、99Hz `cycles:P` 采样，`dwarf,8192`，summary、inline=false。
**Self/Overhead 是该端点原报告的事件权重百分比，不是线程归一化比例、CPU 利用率或 wall time。**
Children 是重叠的累计调用成本，不是阻塞占比。样本列不能直接换算为微秒；TID 权重加和
100.01% 等现象保留原始舍入，不人为裁剪成 100%。

## 2. 小包 K4：已经出现的具体 CPU 路径

下表全为原报告 Self 百分比，新增展示只是原来排名 4–8 的行，并非新版本退化。

| 条件/线程 | CPU 路径与权重 | 1500 行号 | 可确定的含义 |
|---|---|---:|---|
| SEND client | `do_timerfd_settime.part.0` 2.23% | 425 | 设置 timerfd 的 CPU 成本确实被采到；不是总睡眠时间 |
| SEND client/server IO | `pthread_spin_lock` 2.34% / 1.93% | 424、334 | 加锁/竞争路径有 CPU 成本；没有锁地址和 caller，不能认定全为 JFC 锁 |
| SEND client/server IO | `bondp_poll_jfc` 4.21% / 1.76% | 421、335 | provider 轮询本身有成本，不能由此证明 CQE 等待占比 |
| SEND server IO | CPU 队列 `addWithPriority` 1.58% | 336 | IO→worker 入队处理被采到 |
| SEND server worker | `AtomicNotificationQueue<QueueReplyInfo…>` 2.12% | 385 | worker→回复队列处理被采到；不等于每个请求一个系统调用 |
| WRITE server IO | `unix_dgram_sendmsg` 2.03%、`skb_queue_tail` 1.46% | 504–505 | Unix datagram 内核处理存在；caller/FD/目的地仍未知 |
| WRITE client | `Core::completeBulk` 3.47%、`Core::pumpBulk` 2.32% | 592、594 | 大块模式的小消息仍承担完成/推进状态机成本 |
| READ client | `Core::pumpBulk` 3.15%、spin lock 3.19% | 761、760 | 推进与锁路径仍应分别分析 |
| TCP server IO | `malloc` 2.53%、RequestContext 析构 2.46%、saveContext 1.61% | 169–170、173 | 普通分配与上下文传播是北向 RPC 工作，不是 URMA 专有成本 |
| TCP client | `mod_timer` 3.15%、`fput` 3.08% | 256–257 | TCP/内核 timer 和引用释放路径；不能混同 URMA adaptive timer |

K4 SEND 的最大采样权重线程是 server ThriftIO0（约 65.12%）及 client owner（约 99.94%）；
这是运行时 CPU 采样的归属，不能推出线程处于 runnable/sleep 的时间比例。
client `UrmaAsyncTransport::drive` Children 65.70%（435 行）说明调用归属，其内部 poll、
协议推进、回调与调度互相包含，不能再与子函数百分比相加。

G.3 已另外执行 adaptive/busy 对照；本章的旧 adaptive profile 不能被当作 busy profile。
这些新增热点支持把 timer 策略、provider poll/锁、worker 交接分开计量；不支持仅凭 CPU 采样宣布
所有尾延迟都来自 timerfd，也不支持直接去掉 SDK 锁。SDK 异步恢复与 CQ 清理并发合同仍需保留。

## 3. SEND 大包：片段释放与元数据成本仍存在

| 2MiB SEND 线程 | Self | 1500 行号 |
|---|---|---:|
| server worker | `Lease::reset` 6.26%，`MetadataPool::Slot::do_deallocate` 2.76% | 840–841 |
| server IO | `Core::collectReleased` 3.74%，`Core::complete` 3.68%，`Core::deliver` 2.22% | 856–857、860 |
| server IO | `pthread_rwlock_unlock` 3.05%，`pthread_rwlock_rdlock` 1.17%，`IOBuf::cloneOneImpl` 1.14% | 858、862–863 |
| client owner | `Lease::reset` 2.57%，metadata deallocate 2.34%，`Core::complete` 2.15%，`IOBuf::freeExtBuffer` 2.02% | 914–917 |

这与“RX 合链减少上层回调，但仍保留每片 lease、信用和最后引用释放”一致。
它给出了进一步减少元数据工作、归还扫描或重复锁操作的候选位置，不证明某把 rwlock 可以删除。
跨 worker 最后释放、资源寿命和通知发布仍是真实并发合同。

SEND 64KiB 的 server IO 还显示 `Core::complete` 2.37%、`deliver` 2.17%、
`udma_u_post_one_wr` 2.03%（994–996 行）；client `Core::complete` 4.41%、
`bondp_poll_jfc` 6.54%、spin lock 5.12%（1083、1080–1081 行）。
已有批 post 不消除 SDK 对每条 WR 的处理，不应把这些行解读为批 post 未启用。

最大的未解析大包热点仍在 libc：SEND2MiB server worker 0x99cf8/0x99cf0 为
22.21%/14.18%（838–839 行），client 为 37.46%/8.89%（911–912 行），
新展开还出现 0x99cf4/0x99cfc。这里只能保留地址与权重，不能猜为 memcpy 或 memset。

## 4. TCP 大包：复制、缺页与解除映射互相印证

TCP2MiB server IO 的 `__arch_copy_to_user` 13.14%、`__arch_copy_from_user_opt` 2.90%
（1155、1158 行）显示内核/用户数据复制成本。
`free_pcppages_bulk` 2.39%、`folios_put_refs` 1.77%、`folio_remove_rmap_ptes` 1.72%、
`zap_pte_range` 1.48%（1159–1162 行）显示页释放与解除映射处理。
server worker 同时有 `el0_da` 8.21%、`handle_mm_fault` 3.40%、`do_anonymous_page` 2.99%、
`__pi_clear_page` 1.78%（1173、1175–1176、1180 行）。

这些 CPU 热点与 F.2 control 的 TCP server 约 475 万 minor fault 相互支持：
普通大对象分配、触页和释放值得做 allocator/缓冲复用的独立实验；两者来自不同采样窗，不能相加或逐请求扣除。
不是磁盘 major fault 的证据，也不能通过省略业务数据或编码获得“性能改善”。

TCP client `ep_send_events` 7.56%、`__skb_datagram_iter` 4.23%、`nft_do_chain` 2.19%、
`sch_direct_xmit` 1.97%（1228、1231–1233 行）体现 epoll/socket/网络栈处理。
这不足以把内核防火墙配置指定为主瓶颈，更不授权为基准修改系统规则。

## 5. 剩余未知与最小补证据

展开后仍有 79 条 self、110 条 children 行为未解析地址；部分 children 是 libc/libstdc++
中的高权重祖先地址。`decode valid` 证明命令、表解析和线程覆盖通过，不证明每个 DWARF 栈都完全符号化或展开正确。
继续扩大 TopN 不会自动把这些地址变成函数，也不会产生等待时间。

按现有数据可以先完成以下取证，无需重跑七个 record：

1. 选原 SEND2MiB `0000-cadb0d57f8` 双端，读取已保存 build-id 清单，核对 perf build-ID cache 中
   的原 ELF、libc、libstdc++、vDSO 身份。当前安装二进制已更新，不能拿 G.1 制品替代 F.2 ELF。
   对 0x99cf0–0x99cfc 及 vDSO 0x49c/0x4bc/0x4cc 解析符号/指令，保留模块相对地址与运行时地址区别。
2. 只对两个已有 run 导出有界调用链：K4 WRITE `0009-0eae52d530` server 的 Unix datagram caller，
   SEND2MiB 双端的 rwlock/lease/metadata caller。已有 `perf.data` 含 dwarf stack，使用
   `decode_profile.py --detail full` 写**新目录**且保持 `inline=false`；不要覆盖原 summary 或重开旧无限 inline 展开。
   堆栈质量和匹配 DSO 需单独确认，缺帧保持未知。
3. 若需 Unix datagram 的 FD/目的地址，旧进程已经退出，不能用当前 `/proc/PID/fd` 冒充旧进程。
   先用旧调用链确定 caller；只有 caller 仍不闭合时才新采一个小范围 syscall/FD 实验。
   off-CPU 等待时长同样不能由这次 on-CPU report 补出，应与已完成 G.3 的吞吐/CPU代价一起决定是否必要。

G.2 已完成其预期，不需要再次全量打印或采样。可以立即审阅片段释放/metadata 工作和 timer 策略；
锁删除、未知 libc 改写、Unix datagram 来源认定必须等匹配的符号和 caller 证据。
