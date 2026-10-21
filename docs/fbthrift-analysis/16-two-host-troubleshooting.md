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

**判断边界：** 客户端 `main()` 捕获 `std::exception` 时返回 1，并在 stderr 写 `transport_lab_client: ...`。普通 RPC 错误、超时或关闭失败的汇总结果通常返回 2。仅凭退出 1 不能判定 DMA 故障或性能不足，应先读本次已回收的 `client/client.stderr`、`server/server.stderr` 与 JSONL 记录。成功的其他传输模式不能替代失败项证据；后续未执行项也不能记为通过。

**取证与下一步：** 所有文件已回收到控制端的 `results/v2-functional/0006-221b4fa2bf/`。先打印两端 stderr 最后约 2 KiB，以及 summary 的 `first_error`、退出和传输字段，无需重跑、上传完整日志或调整超时。当前根因仍待该异常文本确认，功能矩阵通过前不进入性能对照。

**诊断字段修复：** 资源准备提前失败时，旧 native provider 从尚未赋值的运行配置取 `transfer_mode`，可能显示默认的 SEND（0）。现单独保存本次请求配置，打印真实模式、`slot_bytes`、所需读写字节数及设备公布的能力；进程池能力不足异常也附相同数值。该修复不改变能力门槛和传输行为，旧失败日志中的 `transfer_mode=0` 不能单独证明实际改走 SEND 或 TCP。本轮是否由设备能力门槛触发，仍需 stderr 确认。
