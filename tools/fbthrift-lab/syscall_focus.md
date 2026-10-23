# 按需定位 sendto/getpid/gettid：明确 PID 的独立 10 秒诊断

此项用于证伪“高频 sendto 是 SDK syslog”这个候选，不是又一轮完整全景采集，也不能从 syscall 名称直接判断 URMA 数据走 TCP。

先单独启动一个诊断 RPC 负载，选出现问题的 `64B / C64 / K4 / adaptive-timer` 或缩小到能复现现象的条件；为两端留约 90 秒存活时间，等待 warmup 完成。保留原端口、CPU/NUMA 绑定、transport/method/mode 参数。明确记录本次启动产生的服务端或客户端 PID，只对其中一个 PID 执行下面命令。不要对仍在运行的 control/app/stat/record/BPF 正式队列叠加本项采集。此诊断的吞吐和延迟不能并入 control 对照。

工具：`tools/fbthrift-lab/syscall_focus.py`。无 `--capture` 时只检查指定进程的身份、socket FD、日志环境白名单，不附加 BPF。`--capture` 明确启动一次限时诊断。工具不会查找进程名、不会启动 RPC、不会向被测 PID 发信号；退出时只停止它自己创建的 bpftrace 子进程。

```bash
cd /home/bty/dev_fbthrift
# 必须替换为本次独立诊断负载的真实 PID，禁止照用示例值。
DIAG_PID=123456
sudo python3 tools/fbthrift-lab/syscall_focus.py "$DIAG_PID"
sudo python3 tools/fbthrift-lab/syscall_focus.py "$DIAG_PID" --capture
```

若目标 checkout 路径不同，先进入实际工程目录。打印的 `scope.target` 应与本次诊断二进制和 PID 一致，先核对只读输出再运行 `--capture`。

## 确切采集范围

- tracepoint `syscalls:sys_enter_sendto`：TID、comm、fd、调用次数、请求字节数；每个 TID 最先出现的 4 个 sendto 采集最多 16 层用户栈。
- `syscalls:sys_exit_sendto`：有对应 enter 的返回次数、成功返回字节数、负 errno。它们不是 syscall wall-time；采集边界允许 enter/exit 数差少量未完成调用。
- 配置采集 10 秒，在 interval 到达时先关闭事件计数，再输出 map，避免 END 打印期间计数继续更新。`SENDTO_END window_ns` 给实际窗口，不假定恰好整数秒。
- map 上限 512 keys，终端每张 map 只打印 top64。初始进程超过 128 线程或 512 FD 时停止，要求缩小诊断负载。每 TID 的 4 个栈用于确认调用来源，不是按 CPU 时间加权的热点比例。
- 初始、attach 前、运行中、结束后检查进程身份，读取当前 socket FD 到 `/proc/PID/net/{unix,tcp,tcp6,udp,udp6}` 的映射。`unix` 行表示本地 socket；其 path 是本地绑定路径，不是远端路径。未绑定的 syslog 客户端 socket 可以没有 path。FD 可复用，前后快照不能无条件证明窗口内每次 fd 都指同一 socket。
- 环境只打印 `URMA_LOG_LEVEL` 和 `UDMA_LOG_LEVEL`，不打印完整 environ 或 sendto 消息内容。变量未设置不等于目标 SDK 实际生效级别已证明，默认值仍需结合 SDK 身份。
- 依赖 Linux pidfd 和 Python `os.pidfd_open`；不支持时明确失败。pidfd 监控所选进程退出，结合 start_ticks、exe inode/dev、boot_id 核对身份。目标退出或身份变化时整个采集标失败，即使 bpftrace 自身返回 0。
- 启动及采集监督上限 45 秒；BPF 工具版本/字段检查各限 10 秒；工具日志超过 2 MiB 阈值时停止采集。stdout/stderr 都保留，终端各最多打印 192 KiB，超出时显式 `truncated:true`。工具的 BPF helper 警告可能打印在 stdout，必须一起保留。

工具先打印 `bpftrace --version`、`--help` 和 `-lv` 字段，并核对实际 tracefs format 中 enter 的 `fd/len`、exit 的 `ret`。本次目标 aarch64 日志里的 206/172/178 是 sendto/getpid/gettid；脚本使用 tracepoint 名称和字段，不复制跨架构 syscall 数字。字段不符时直接失败，不用猜 offset 后继续。0.19.1 的环境变量名是 `BPFTRACE_MAP_KEYS_MAX`，新版本可能为 `BPFTRACE_MAX_MAP_KEYS`，工具依据 help 选择；语法依据 [bpftrace v0.19.1 官方参考](https://github.com/bpftrace/bpftrace/blob/v0.19.1/docs/reference_guide.md)。

## 输出怎么判断

`captured_review_required` 只表示指定进程存活、工具正常走完限时采集；不是“syslog 已证实”，也不是“BPF 无丢失”。同时检查 `bpf.stderr`、stdout helper 警告、栈是否只有裸地址、map 上限和打印截断信息。

1. 若主要 sendto 的栈包含 `urma_log` / `urma_vlog` → `syslog`，并且对应 socket 映射到 AF_UNIX，这是 SDK 日志路径的直接支持；再采限量相应日志消息，区分正常 debug/info 与正确性 warning/error，不能先全局降日志等级。
2. 若栈落在其他明确模块，则相应修正候选归属。AF_INET/AF_INET6 socket 或其他 fd 只能说明该次 socket 来源，仍需栈和连接用途才能判断是控制面、日志转发或数据。
3. 若只有裸地址、栈只有一层或相关 SDK 缺帧指针，不能用“没有打印 urma_log”排除 SDK。BPF ustack 不等同 perf DWARF 展开；需要补匹配的二进制/DSO 符号与有界调用链证据。
4. 未出现 sendto 可能是当前条件未复现、窗口未覆盖或采集失败，不能反驳前一轮 10 秒 BPF 计数。top64 或前 4 个栈也不是穷举所有发送路径。

本地 UMDK 候选路径：`urma_log.c:240/275` 取得 TID，默认 callback 调 `syslog`，openlog 使用 LOG_PID。这只能解释 syscall 三联为何值得定位，不能证明目标 SDK 的实际消息与日志级别。

若 `printed_file.truncated=true`，不用重跑 RPC。按返回的**实际文件路径**分段继续打印；下面 OFFSET 用上次 `next_offset`，每次 192 KiB：

```bash
python3 - /tmp/fbthrift-sendto-实际目录/bpf.stdout 196608 <<'PY'
import json, pathlib, sys
p=pathlib.Path(sys.argv[1]); offset=int(sys.argv[2])
with p.open('rb') as f:
    f.seek(offset); data=f.read(192*1024)
print(data.decode(errors='replace'))
print(json.dumps({'path':str(p),'offset':offset,'next_offset':offset+len(data),
                  'remaining_bytes':max(0,p.stat().st_size-offset-len(data))}))
PY
```

stderr 截断也用同样方法续打对应文件；不得只回传 map 而丢掉工具错误。目标环境只进不出时，保留这些终端输出即可，工具生成的 json/bt/log 文件留在目标原地。

## 本地验证边界

`tests/test_syscall_focus.py` 验证默认不附加 BPF、只打印两个环境白名单、明确 PID、缺 bpftrace 时失败但不结束目标进程。另用本地 AF_UNIX datagram fixture 进行真实 bpftrace 0.23.2 验证：正常完成 10 秒窗口，期间进程退出则拒绝采集，证据保存在[本轮验证记录](../../docs/fbthrift-analysis/validation/20261023-targeted-optimization.json)。这不等于 aarch64/bpftrace0.19.1/目标 SDK 验收。目标运行时工具仍执行字段和身份前置检查，并保留全部警告。
