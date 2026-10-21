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

**验证与操作：** 开发机使用已有真实 TCP 客户端连续执行新超时场景 5 次通过，完整 TCP smoke 15 项通过，9 项新增 Python 回归通过。目标 ARM 环境的本次修复仍待复测。更新后按操作指南第 2 步继续即可；保留编译缓存。若再次失败，先回传命令行指出的 `<case>-process.json` 和该用例 summary，不需要上传整个日志包。
