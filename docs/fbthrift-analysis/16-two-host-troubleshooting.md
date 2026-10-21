# 双机测试故障说明

本页保存现象、定位依据和修复说明。恢复执行统一回到[操作指南第 2 步](16-two-host-workflow.md#2-更新代码构建部署并做功能测试)，不用为每种故障维护另一套环境变量或重试流程。

## 先看哪份文件

先回传操作指南中的结果摘要和控制台尾部，无需上传完整压缩包。首个错误决定下一步读取范围。

| 失败阶段 | 优先查看 |
| --- | --- |
| 目录不被接管 | `status.json`、`git status --short` |
| 环境或设备检查 | `status.json`、存在时的 `preflight.json`、`urma-devices.txt` |
| 编译或制品身份 | `build.log`、`.build-fbthrift-lab/toolchain-check/*.log`、`completed-build.json` |
| 本机回归 | `tcp-functional.log`、`handshake-functional.log` 和对应逐项原件 |
| 部署和对端检查 | `peer-deploy.log`、`peer-preflight.log`、`peer-status.json`、`peer-report-retrieval.json` |
| 对端报告格式 | `peer-*.json.ssh-stderr.log`、存在时的 `peer-*.json.invalid.txt` |
| 双机功能或性能 | `<plan>.log`、`results/<plan>/<run-id>/run.json`、两端 stderr 和 JSONL |
| 分析或 profiler | `analysis/<plan>.log`、分析 JSON、profiler stderr |

后续 `blocked` 是前项失败导致未执行，不是独立的负载错误。`--local-only` 走 same-EID loopback，不能替代双机验收；部分 CTP 设备不支持它，其失败也不能直接证明双机不通。

双机用例现在直接打印失败阶段、两端退出状态、传输/特性验收的前几条原因，以及每端 stderr 最后 1 KiB（注明源文件和省略字节数）。客户端非零退出时仍分析已回收证据，保留原始失败原因。完整原因仍在 `run.json`；先看进程退出，再看缺失汇总，不能用客户端成功覆盖服务端崩溃。

## 编辑器目录被误当成工程改动

**现象：** 仓库只存在未跟踪的 `.vscode/`，入口仍报 `Unowned project directory`，尚未运行 URMA 检查。

**根因与修复：** 旧版目录接管检查将个人编辑器配置视为未知源码。现在根 `.vscode/` 被 Git 忽略并保留，同时排除在源码指纹和离线包之外。已跟踪文件修改及其他未知未跟踪文件仍正常检查。

**操作：** 更新分支后按操作指南重试，不删除 `.vscode/`，不手写 `.fbthrift-lab-owned`，不需要因这个问题重下载依赖。真实源码改动须自行保留和处理，不自动 reset/stash。

## SSH 提示混入 JSON

**现场：** `build-20261021-125133` 本机 Native 构建和软件检查完成后失败；`functional-20261021-125437` 同样在读取对端报告时失败。`peer-preflight.json`、`peer-binaries.json`、`peer-status.json` 的开头均是：

```text
Warning: Permanently added '76.53.151.40' (ED25519) to the list of known hosts.
Authorized users only. All activities may be monitored and reported.
{
```

错误为 `Expecting value: line 1 column 1 (char 0)`。当时 `peer-report-retrieval.json` 标为 `retrieved`，只说明收到非空文本，不能说明报告有效或部署验收通过。该失败发生在业务 RPC 之前。

**根因：** 旧版远端函数将 SSH stderr 合入 stdout，随后把合并内容保存成 JSON；SSH 登录提示成为 JSON 第一个字符，严格解析失败。

**修复：** SSH 禁用伪终端，stdout/stderr 分开。报告只接受完整 JSON 对象；SSH 提示存入 `peer-<报告名>.json.ssh-stderr.log`。无效 stdout 保存在 `peer-<报告名>.json.invalid.txt`，错误明确给出文件和原因。报告缺失、命令失败、对端状态异常和二进制哈希不一致仍阻止测试。

**操作：** 更新两端 Git checkout（无 Git 的部署目录由 deploy 更新），保留缓存，按操作指南增量构建、分发并做功能测试。不需要关闭登录提示或修改系统 SSH 配置。不要通过截到第一个 `{` 或手改旧报告来把历史结果变为通过。

构建工具源码变化需要 build 阶段刷新源码/制品身份；只用 `cmake --build` 或跳过 build 不能代替这一记录。此前已通过的本机测试仍是对应软件路径的证据，不是双机 URMA 已通过的证据。

## 本机 TCP 的 timeout_and_drain 偶发失败

**现场：** `ssh-report-retry-2srSd8QL/run` 的增量构建及八个软件测试程序通过，随后在 `smoke_test.py` 的 `assert result.returncode == 2` 处失败，错误正文为空。本轮停在本机 TCP 回归，尚未执行部署及双机 URMA；不能将其当作新的 SSH 或设备故障。仅凭这一断言无法知道实际退出码；旧原件的 `timeout.jsonl` 可补充请求结果。

**源码定位：** 旧用例用 `work_iterations=10000000`、`timeout_ms=1` 试图制造超时。`Common.h::doWork` 是数据依赖运算，结果写入响应，不是可以直接认定被编译器消除的空循环。但运算次数不保证墙钟耗时；Rocket 的 `RequestContext::scheduleTimeoutForResponse` 使用 Folly 定时器，当前依赖中毫秒级 HHWheelTimer 的默认 tick 为 10ms，并受 EventBase 调度影响。1ms 配置不保证在第 1ms 就执行超时回调，因此该用例不能稳定保证请求超时。旧断言还只打印 stderr，客户端未打印错误时就丢失了实际返回码。

**修复：** 用专属 loopback TCP 对端接受连接并读取请求，明确不返回响应。客户端单连接、单在途，提交窗口 200ms，请求超时 1000ms；不再依赖 CPU 运算速度。严格检查对端确实收到字节、`attempt=timeout>0`、成功/错误/取消均为零、窗口结束仍有一个在途请求、`drain_ns>0`，并回收对端线程和套接字。其他场景仍使用真实 Rocket 服务端；该故障注入场景验证客户端超时分类和窗口结束后的排空，不声称验证服务端 handler 超时。

**诊断与影响：** 每个客户端执行都会保存 `<case>-process.json`（命令、实际/期望退出码、进程超时状态）、`.stdout`、`.stderr`；超时场景另存 `timeout-peer.json` 和 `timeout.jsonl`。空 stderr 不再导致无信息的断言。修改仅涉及 smoke 测试脚本，未修改 TCP/URMA 数据面或性能负载。

**验证与操作：** 开发机使用已有真实 TCP 客户端连续执行新超时场景 5 次通过，完整 TCP smoke 15 项通过，9 项新增 Python 回归通过。后续 ARM 运行 `functional-lO595AS2/run` 已越过本机回归并进入双机测试，该次首个失败见下节。恢复执行使用操作指南第 2 步，保留编译缓存。若超时场景再次失败，先回传命令行指出的 `<case>-process.json` 和该用例 summary，不需要上传整个日志包。

## URMA 首项完成收发后，服务端 bad_alloc / SIGABRT

**现场：** `functional-lO595AS2/run` 已完成部署和对端检查，双机 TCP 首项完成。URMA SEND 首项 `0001-f17fc6b67d` 的客户端退出码为 0，有一条 URMA 连接记录，`send_wrs=20759`、`send_cqes=20758`。服务端退出码为 **−6（SIGABRT）**，`server.jsonl` 是空文件。旧控制台只报 `URMA feature validation failed`；其内部实际是 `unverified`、缺服务端总结，并非某个模式计数已证实不合格。

服务端 stderr：

```text
terminate called after throwing an instance of 'std::bad_alloc'
  what(): std::bad_alloc
```

用户回传的 core 调用栈包含：

```text
Parser.h:187                    readEOF()
urmalab/Core.cpp:1162            deliver()
urmalab/Core.cpp:1053            progress()
urmalab/UrmaAsyncTransport.cpp   drive()
```

**源码定位：** SEND FIN 是该适配器的传输终止通知。Core 关闭后禁止新 TX lease；`UrmaAsyncTransport` 向 Rocket 上报正常 EOF，`error()` 仍为 false。Rocket 的 `close()` 原先只检查 `!socket_->error()`，因此仍尝试序列化一个可选的连接关闭 ErrorFrame。当前响应分配器直接使用注册内存，关闭后无法取得 lease，明确抛出 `std::bad_alloc`；异常越过 `Parser::readEOF() noexcept` 后终止进程。这一调用链与 core 一致，也可用 FakeProvider 和真实 Rocket 对象在无 UB 设备机器复现；不能把它解释成机器物理内存不足。

**修复边界：** 使用注册响应分配器的传输已停止接受新发送时，Rocket 不再构造无法发送的可选关闭帧；该关闭通知的分配失败也必须收敛到连接关闭。普通业务响应的分配失败仍是错误。保留 TCP 的正常半关闭和发送路径，不把正常 EOF 伪装成设备故障，不切换到普通内存或 TCP。

**退出验收修复：** runner 检查两端退出码及是否强杀，并保留第一个失败原因。传输/特性证据仍单独核对，不能覆盖崩溃原因；即使存在完整汇总，退出异常也不允许通过。host agent 记录 TERM、宽限到期、KILL 和停止耗时，帮助区分崩溃与测试超时。本次是 SIGABRT，不是宽限到期的 SIGKILL，根因由上述关闭路径修复。另一个独立问题是旧 runner 的 3 秒退出宽限短于 ThriftServer 默认 20 秒 worker join；v2/v3 测试计划现为服务端配置 30 秒退出宽限，未配置字段的其他计划仍为 3 秒。该时间只用于工作负载结束后的进程清理，不改变 RPC 超时、传输 drain、性能测量窗口；崩溃和强杀仍判失败。

**同次审查发现的关联问题：** FakeProvider 调换完成记录的可见顺序，可使对端收到完整响应并发 FIN，而本地尚未取到响应 TX CQE。旧 Core 收 FIN 直接关闭，会把该发送计入 `write_errors`。现在停止新提交，保留在途 lease，等本地 CQE 后才回调成功和 EOF；失败或缺失 CQE 不能当成功。双边同时关闭时仍等待自己的 FIN CQE，不反发新的 FIN；默认 5 秒或配置的发送超时负责终止迟迟不完成的等待。这是独立复现的关闭竞态，不用它替代本次 `bad_alloc` 的已确认根因。

**无硬件回归：** 新增 `fbthrift_urma_rocket_shutdown_test` 使用真实 Rocket、URMA adapter 和 FakeProvider 验证正常 peer EOF、注册池耗尽；另外使用真实 loopback TCP 验证半关闭及写缓冲区已满时仍保持原有关闭通知行为。Core 测试覆盖 FIN/CQE 不同次序、失败与缺失 CQE、未发布尾部和重复安装读回调；AsyncTransport 测试覆盖默认超时的实际触发。新目标已加入两端构建、制品哈希和执行名单。本次本地验证通过 Core 27 项、AsyncTransport 10 项、Rocket 关闭 4 项、TCP smoke 15 项、无硬件握手 6 项，以及构建工具 84 项、测试工具 74 项。详见[验证记录](validation/20261021-rocket-shutdown.json)；不能用模拟设备测试替代真实 UB 验收。

**操作与判定：** 更新后执行操作指南第 2 步，先通过双机功能，再测性能。当前旧轮次不能改为通过：客户端 URMA 计数成立，但服务端崩溃，双端完整验收未完成。若新轮次失败，先回传控制台失败记录即可；已有 core 只需按需打印调用栈，无需传输 core 文件。

## 新结果父目录不同，但对端检查仍撞目录

**原因：** 操作指南为每轮创建唯一父目录，末级统一叫 `run`。旧 `check_peer()` 仅用末级名称生成远端 `.fbthrift-lab-peer-check/run`，第二轮可能碰到旧检查目录；这与业务 URMA 通信无关。

**修复与操作：** 每次对端检查使用独立 UUID 目录，并在本地 `peer-check.json` 保存该次对应关系。下载报告只读取本次目录，原始结果保留。用户继续原有操作指南，不需要手工删除旧目录。


## 64 KiB WRITE_IMM：客户端退出 1，服务端正常退出

**现场：** 后续 `functional-IcEy7V63/run` 的前六项完成：64 B 的 TCP、URMA SEND / WRITE_IMM / READ，以及 64 KiB 的 TCP、URMA SEND。`0006-221b4fa2bf`（64 KiB WRITE_IMM）客户端退出 1；服务端收到测试器 TERM 后正常退出 0，没有强杀。此前 SEND 的 SIGABRT 在这轮对应场景未重现，但不代表整个功能矩阵已通过。

**已回收证据：** 客户端 stderr 为 `worker setup failed: std::runtime_error: URMA resource preparation failed`，阶段是 `register_exported_window`；设备为 `bonding_dev_0`，WRITE_IMM、CTP、`process_pool=0`。设备公布 `max_read_size=max_write_size=268435456`，已经通过能力检查，不能将本次失败归因于大块长度上限。客户端 JSONL 只有三条池快照、连接记录和捕获覆盖记录，没有 summary；服务端没有业务连接记录。失败发生在本地导出窗口注册、TCP 控制建链之前，缺 summary 是 setup 失败的结果。

**布局缺陷：** arena 首地址按 4096 字节对齐，但旧布局直接将 RX 接在 TX 槽后。新用例 `slotBytes=262144, txSlots=32` 的 stride 为 `align64(262144+24)=262208`，RX 起点偏移 `8390656`，模 4096 余 **2048**。此前 64 B 用例采用 `slotBytes=8192, txSlots=64`，偏移为 `8256×64=528384`，恰好 4 KiB 对齐。因此此前小包通过并未覆盖这个布局条件。

**本地源码依据：** 参照 UMDK commit `adcf6e5c624a633aeff9df423c3458c822a55e28` 与 kernel commit `b4dd2fe430c3639bee54ae12d50b7db124211a04`；它们是本地审查版本，不代表测试机实际安装版本。

- [urma_cp_api.c:3041](https://gitcode.com/openeuler/umdk/blob/adcf6e5c624a633aeff9df423c3458c822a55e28/src/urma/lib/urma/core/urma_cp_api.c#L3041) 为未指定 token 的注册自动分配 token；[udma_u_tid.c:90](https://gitcode.com/openeuler/umdk/blob/adcf6e5c624a633aeff9df423c3458c822a55e28/src/urma/hw/udma/udma_u_tid.c#L90) 的默认分配使用 `MAPT_MODE_TABLE`。[bondp_segment.c:96](https://gitcode.com/openeuler/umdk/blob/adcf6e5c624a633aeff9df423c3458c822a55e28/src/urma/lib/urma/bond/bondp_segment.c#L96) 对底层设备沿用该分配路径。
- [perm_table.c:506](https://github.com/openeuler-mirror/kernel/blob/b4dd2fe430c3639bee54ae12d50b7db124211a04/drivers/iommu/hisilicon/perm_table.c#L506) 对 TABLE 模式检查起始地址是否按 `1<<12` 对齐，否则返回 `-EINVAL`；这处检查不要求长度为页的整数倍。这里的 4 KiB 来自 MAPT 注册要求，并非 ARM 的系统页大小；普通页、THP 与显式大页的边界见[注册对齐说明](14-v2-transport-and-validation.md#1411-注册对齐arm-页大小与大页)。

该缺陷与现场失败阶段吻合；旧日志将 SDK 返回空指针和返回了不支持的扩展描述合并为一个失败阶段，尚不能单凭它还原现场 SDK 的返回值或 errno。

**修复边界：** [MemoryLayout.h](../../thrift/transport/urmalab/MemoryLayout.h) 统一计算 WRITE_IMM 的 RX 起点，在 TX 与 RX 之间加入最多 4095 字节填充。本用例增加 2048 字节，RX 起点为 `8392704`，arena 总容量为 `16787456`。Core、NativeProvider、进程池和测试 provider 使用同一计算；填充计入内存预算与总容量，但不加入导出的 TX/RX 范围。READ 仍从 arena 基址导出实际 TX 长度；slot 容量、stride、窗口长度、Endpoint 字段语义和能力门槛不变。私有模式每连接计算填充，共享模式每池计算一次，见[容量公式](15-process-pool-and-short-connections.md#151-规模与容量)。

**诊断与验证：** 注册失败现区分 SDK 空返回和扩展描述拒绝，保留本次 errno（未设置时明确标注）、注册地址/长度/权限及扩展字段；不沿用无关旧 errno。资源准备早失败也保留真实请求模式、slot 容量和所需读写字节数。本地回归覆盖两种现场布局、共享池不同 TX 容量、精确预算边界、导出范围不扩张及错误分支；模拟设备结果不代替目标机重测。历史失败项仍为失败，后续未执行项不能记为通过；恢复执行继续使用原操作指南。

## 2 MiB SEND：请求调试缓存持有全部接收槽

**两轮现场：** `tmp_log/20261021/1530-001/log` 对应 `9ba04de9e0` 的 `functional-8VEWGcWb/run`；`more.log` 对应用户报告的新提交 `a0d7a6568f`、`functional-iSH9GSui/run`。两轮都是以下结果。提交由操作者报告，旧终端还显示运行后 HEAD 和干净工作树；未在本机独立读取目标二进制哈希。

| 测试组 | 每轮结果 | 已覆盖范围 |
| --- | --- | --- |
| 主功能 `v2-functional` | 22/22 完成 | `serialize_cpu`、`echo_cpu`；64 B、64 KiB 的 TCP / SEND / WRITE_IMM / READ，2 MiB 的 TCP / WRITE_IMM / READ |
| 重连与进程池 `v3-functional` | 7/7 完成 | 64 B、1 条连接、同进程 3 轮；TCP，以及 URMA 三模式各自池关闭/开启 |
| 条件大包 `v2-functional-send-large` | 1/2 完成 | 2 MiB TCP 完成；2 MiB URMA SEND 失败 |

每轮 **30 项完成（22 URMA、8 TCP），1 项失败**。完成项经过端点退出、传输及要求的特性检查，支持真实双机 URMA RPC 和双向负载校验。严格零拷贝检查针对适配层 staging copy，不表示整个编码/应用链路没有复制。进程池的三项配置执行成立，但回显没有池快照原件，不能量化注册次数、缓存命中和性能收益。单连接 3 轮也不等于高并发或长期稳定性。64 KiB WRITE_IMM 的原失败配置在两轮中通过，支持注册对齐修复在这些场景生效。

**失败与日志：** 旧失败 `0001-bbce101a91`，新失败 `0001-b6a9c0e49c`，均是 `serialize_cpu` 请求/响应各 2 MiB、1 连接、1 在途请求，SEND、adaptive、timer；`slot_bytes=4194304, tx_slots=16, rx_slots=1024, max_parts=16`。客户端退出 2，stderr 为空；服务端退出 0、未被强杀。两端传输和特性检查均为 valid，但业务失败，不能覆盖为通过。操作者随后打印的原 JSONL 在两轮中一致：

```text
client warmup: success=1, timeout=1
client cohort: attempt=0, success=0, error=0, timeout=0
client first_error: TTransportException: Timed out
client shutdown: attempt=1, success=1, timeout=0, error=0
server receive_posts=1025, receive_cqes=1025
server rx_held_slots=1024, rx_ready_slots=0
server app_rx_bytes=4165914, app_tx_bytes=2097218
server protocol_errors=0, write_errors=0
```

首笔预热 RPC 已成功，第二笔预热 RPC 等待超过 5 秒；这笔请求跨过整个 500 ms 测量窗口，导致测量 cohort 没有请求。`client.cpp` 因 cohort.success 为 0 返回 2；不能把空 cohort 解释为业务没跑，也不能把它仅当测量时间过短。关闭成功；主要故障是第二笔请求不能完整接收。服务端已收到约 4 MiB，并耗尽 1024 个 RX 槽，距离客户端已提交的两笔字节量还差 28627 字节。

**源码根因：**

1. [ThriftRocketServerHandler::handleRequestCommon](../../thrift/lib/cpp2/transport/rocket/server/ThriftRocketServerHandler.cpp) 对请求执行 `payload.clone()`，调试副本与业务输入共享 IOBuf 底层内存。
2. [RequestsRegistry](../../thrift/lib/cpp2/server/RequestsRegistry.cpp) 把副本交给 DebugStub；请求完成后仍保留最近完成请求的记录。默认上限见 [ThriftServerConfig](../../thrift/lib/cpp2/server/ThriftServerConfig.h)：每请求/每 Worker 正文预算 16 MiB，最近完成请求数 10。
3. [UrmaAsyncTransport 的 IOBuf 元数据池](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp) 仅在底层 IOBuf 最后一个引用释放后归还 RX lease。这是必要的内存安全约束。第一笔 2 MiB 请求约需 516 个 SEND 分片，其调试副本继续持有这些槽。
4. 剩余槽不足以接完第二笔。Registry 在完整请求注册或完成时检查留存上限，只有超出正文预算或完成数上限才实际淘汰；第二笔尚未完整就先耗尽槽，不能依赖后续请求触发回收。`enable_observer=false` 不会关闭这个独立的调试缓存。

```mermaid
flowchart LR
  A[首笔请求完成] --> B[调试副本继续持有 RX 槽]
  B --> C[第二笔仅能收到一部分]
  C --> D[全部 1024 RX 槽被持有]
  D --> E[无法形成完整请求]
  E --> F[无法靠后续请求推进缓存淘汰]
  F --> D
```

**修复范围：** 测试服务端在创建 Worker 前，统一对 TCP 和 URMA 关闭请求正文的调试留存；保留最近请求的元数据。服务端汇总记录实际配置。这样既释放完成请求的 RX，又让 TCP/URMA 性能比较采用相同观测策略。不改 SEND 协议、不强制回收合法 IOBuf 引用、不加隐藏复制、不扩大接收槽或超时。通用应用同样需要选择正文诊断策略，操作见[应用接入与接收槽管理](16-two-host-reference.md#请求调试缓存与接收槽管理)。

runner 同时补充失败时的 `client_workload_summary`：有限的 cohort/window/warmup/shutdown 和 first_error，标明缺失及省略。first_error 可能来自预热；原始失败原因保留，不改变通过条件。

**大页结论：** 新轮次失败项两端均报告 `requested_memory_mode=prefer_hugetlb, memory_mode=hugetlb, hugepage_bytes=2097152, memory_fallback_reason=null`，已使用实际 2 MiB HugeTLB 建链并完成首笔 RPC。本次故障与大页申请无关；这份证据不能替代所有用例的内存分配复核或完整大页性能验收。

**验证与继续：** [旧轮次](validation/20261021-functional-9ba04de9e0.json)、[新轮次](validation/20261021-functional-a0d7a6568f.json)保留逐项结果及操作者回传计数。本地使用真实 Rocket handler、生成的客户端、请求注册表和 FakeProvider 复现了默认缓存导致的停滞；关闭正文留存后连续三笔 2 MiB RPC 完成，每笔 RX 槽归零，完成请求元数据仍保留。FakeProvider 按 16 条 WR 整批接纳，因此停在 1012/1024；现场硬件能部分推进到 1024，二者不是同一个设备测试。该目标共 6 项回归、15 项 TCP 冒烟和 93 项 Python 测试通过，细节见[修复验证](validation/20261021-rx-debug-retention.json)。更新后仍执行[操作指南第 2 步](16-two-host-workflow.md#2-更新代码构建部署并做功能测试)，旧结果不改写为通过；功能矩阵通过后再进行性能比较，无需继续上传这两轮全量日志。

**后续目标机结果（1600-002）：** 两次功能矩阵各 31 项完成，2 MiB SEND 的 `0001-7dd8361fd3`、`0001-b628293caf` 均通过，队列容量仍为 1024 RX / 16 TX。该失败场景已完成两次硬件复测；后续 16 项性能基线也完成。具体范围见[本轮双机结果](18-two-host-results-20261021.md)，不据此将所有规模和池性能标为验收通过。

## 大页不可用时，功能是否应该失败

**需求与原因：** 大页是内存分配优化，不应成为普通 URMA 业务的必备环境条件。两端未配置 HugeTLB、所绑 NUMA 节点容量不足、权限或尺寸不支持时，业务可以使用普通内存注册并通信；但不能把这个结果算作大页性能验收。此前仅有 `posix_memalign`，没有显式大页路径；WRITE_IMM 注册起点的 4 KiB 对齐修复与这里的整块分配策略是两个问题。

**修复：** 新增 `prefer_hugetlb`，大页申请失败或取整后超预算时，记录原因后回退 `system`；新增 `hugetlb` 用于禁止回退的专项测试。非法配置、溢出、有效布局超预算、普通分配失败仍报错；注册和设备错误不会被吞掉。映射成功后使用可返回错误的 `MADV_POPULATE_WRITE` 预填页，避免把大页首次缺页失败直接变成 SIGBUS；预填失败先撤销映射，再回退或报错。两种申请均由统一 RAII 分配器管理，保持 DMA 安全退休后释放。共享池按整池申请，不逐连接重复申请大页。

**观测：** stderr 的 `URMA hugetlb allocation fallback` 含失败原因、errno、尝试的页/映射大小和实际模式；日志限频不影响 JSONL 中的实际分配汇总。`requested_memory_mode=prefer_hugetlb`、`memory_mode=system` 表示内存回退，不能据此判断 TCP fallback。URMA 是否建立并收发，仍核对原传输及业务验收。强制大页失败应先检查 `memory-preflight.json`、对端 preflight 和 stderr；无需上传整包。

**继续操作：** 更新工程后执行[操作指南第 2 步](16-two-host-workflow.md#2-更新代码构建部署并做功能测试)，其中已带优先模式。详细配置、NUMA、大页尺寸与性能比较见[内存分配说明](17-memory-allocation.md)。当前本地软件回归与目标 ARM/UB 硬件大页验收分开记录。
