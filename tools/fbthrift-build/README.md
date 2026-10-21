# fbthrift 双机构建与执行入口

从[第 16 章：双机测试、采集与结果判读](../../docs/fbthrift-analysis/16-two-host-workflow.md)开始。该章给出 server1/agent1 的地址、CPU/NUMA 预算、功能门禁、基线、进程池与短连接、独立应用/perf/BPF 诊断和回传步骤。当前目标是真实 UB 双机验证；本机 TCP、软件状态机和 ABI shim 的通过记录不能替代它。

## 克隆并生成计划

在 server1 使用专用目录；从该目录运行入口：

```bash
git clone --branch dev/urma-two-host-perf-20261021 \
  git@gitcode.com:m0_55516326/fbthrift.git /home/bty/dev_fbthrift
cd /home/bty/dev_fbthrift
bash tools/fbthrift-build/run-server1.sh --help
bash tools/fbthrift-build/run-server1.sh --plan-only --scale quick \
  --suites functional,baseline,pool \
  --output /home/bty/fbthrift_diag/plans-$(date +%Y%m%d-%H%M%S)
```

`--plan-only` 不访问硬件或 SSH，不构建、不发 RPC。输出包含
`workflow-index.json`、`v2-plans/`、`connection-plans/` 和保留的历史回归输入。
索引记录每份计划是否选中、用途、轮数、实际时间窗、状态和结果目录。
`not_executed` 与 `skipped` 不能解释成测试通过。

[run-server1.sh](run-server1.sh) 默认使用 server1 `76.53.151.39`、CPU `48-51`、
NUMA `1`，agent1 `root@76.53.151.40`、CPU `0-3`、NUMA `0`；两端
`bonding_dev_0`、EID index `0`、CTP、`standalone-iodie`，端口 `19390/19391`。
这些是输入，脚本仍检查实际环境。server1 必须能非交互 SSH 到 agent1。
2026-10-21 从开发机连接两台目标机均在连接阶段超时，未到认证阶段；
本次尚无真实 UB 双机成绩。

## 执行阶段与套件

首次执行构建、分发和短矩阵：

```bash
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,build,deploy,run,analyze \
  --suites functional,baseline,pool --scale quick --jobs 2 \
  --output /home/bty/fbthrift_diag/quick-$(date +%Y%m%d-%H%M%S)
```

| 参数 | 范围 |
| --- | --- |
| `--stages preflight` | 本机 CPU/NUMA、SDK/runtime、设备与工具检查 |
| `--stages preflight,build,deploy` | 编译、本地回归、分发和对端核对 |
| `--stages preflight,run,analyze` | 复用已建制品，仍验证源码/构建及两端环境/二进制身份 |
| `--suites functional,baseline,pool` | 默认：双端数据正确性、无 profiler 基线、活跃/短连接/预备连接池 |
| `--suites app,perf-stat,perf-record,bpf-syscalls,bpf-offcpu` | 独立诊断轮；外部 profile 两端，不与正式基线混组 |
| `--suites all` | 以上全部套件；不代表自动执行所有消融 JSON |
| `--scale quick` | 基线 64 B/64 KiB、C1/4、一次重复；池 K1/4、5 轮短连接 |
| `--scale full` | 展开基线与池矩阵；并发、编解码、轮询、batch/moderation 另有可选计划 |

任何 `run` 套件都先执行 v2 payload 与 v3 共享池功能门禁，失败即停止后续性能轮。
功能打开两端逐字节校验；基线关闭校验和应用采样。SEND、WRITE_IMM、READ
使用相同业务和 CPU 预算；2 MiB SEND 另要求双端 RX/CQ 深度足够，不足保存
明确的 `skipped`，不静默缩小 payload。CTP SEND 的 4072 字节分片加 24 字节头
为 4096 字节；分配槽容量与分片大小不同。

`--warmup-ms/--duration-ms` 作用于基线与 `v3-active`；短连接保留每轮 100 ms，
诊断保留 2 s 预热/15 s 测量，功能使用专用窗口。`--repeats` 作用于入口的
非功能套件；额外消融计划保留自身配置。具体值见生成计划。每个 case/repeat 重启
双端进程，同一 case 内 `--connection_rounds` 才保留同进程池反复建链。
默认不要求同 EID 的 CTP loopback；`--local-only` 的同机 URMA 检查单独标注，
不能代替双机功能验证。

## 构建位置、固定依赖与 SDK

[layout.py](layout.py) 同时支持直接 clone（源码在工程根目录）和历史源码包
（源码在 `ROOT/fbthrift`）。默认构建在 `.build-fbthrift-lab`，依赖提交来自
[build/deps/github_hashes](../../build/deps/github_hashes)。Folly/Fizz/Wangle/mvfst
均从固定提交构建，显式禁用这四个系统包的查找；关闭可选 LibUring，保持
本实验的 libevent TCP 路径。不覆盖系统 Folly、URMA 或 Redis 制品。

仅准备依赖，或在没有网络的目标机导入已有固定归档：

```bash
python3 tools/fbthrift-build/build.py --prepare-only
# 在首次构建前执行；缓存文件名须为 <name>-<固定提交>.tar.gz。
python3 tools/fbthrift-build/build.py --prepare-only --offline \
  --dependency-cache /path/to/pinned-archives
```

缓存导入后，入口复用 `.build-fbthrift-lab/deps`。`--offline` 约束该 Python
工具的四个依赖下载；不是完整离线 SDK。CMake 的其他依赖仍须由环境满足，
xxhash、sodium、OpenSSL 等后备路径可能访问上游，离线构建需预先满足依赖。

开发机可单独构建目标；正式双机使用入口构建并验证其完整 target 集：

```bash
python3 tools/fbthrift-build/build.py --configure-only
python3 tools/fbthrift-build/build.py --lab \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client ProtocolBench
python3 tools/fbthrift-build/build.py --lab --urma \
  --urma-include /path/to/deployed/urma/include \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client urmalab_core_test
```

请求的编译参数为 `-O2 -g1 -DNDEBUG -fno-omit-frame-pointer`；依赖可能追加参数，
以 `compile_commands.json` 为准。默认单任务编译；入口 `--jobs` 可以调整。
`build.py --urma` 按显式路径、系统头、历史包参考头顺序寻找 SDK；参考头只支持
编译，不能证明部署 ABI。双机入口只接受目标已有安装，不用包内参考头冒充设备 SDK。

Python 需要 `tarfile.data_filter`（通常 Python 3.12+ 或带安全回移的版本）。
入口可用 `FBL_PYTHON=/path/to/python3`，远端可用 `--peer-python`。工具链默认
`clang++-19`；可指定 `--compiler`/`--c-compiler` 或入口的 `CXX`/`CC`，先检查
C++20 标准库。需要已有 `git`、`cmake`、`ninja`、`pkg-config`、`numactl`、
`taskset`、`readelf`、`ldd`、`urma_admin` 及 CMake 检查的系统开发依赖。
perf/BPF 只在选择相应诊断时要求。入口不执行 apt/dnf，不改内核或 Redis 配置。

两端 SDK/runtime 可分别指定：

```bash
bash tools/fbthrift-build/run-server1.sh \
  --urma-include /path/to/native/urma/include \
  --urma-library /path/to/native/liburma.so \
  --peer-urma-include /path/on/peer/include \
  --peer-urma-library /path/on/peer/liburma.so \
  --compiler clang++-19 --c-compiler clang-19 \
  --output /home/bty/fbthrift_diag/explicit-$(date +%Y%m%d-%H%M%S)
```

未指定时只发现实际已有安装；定位运行库需要 `ldconfig`。环境改变可通过
`--address`、`--peer`、CPU/NUMA、设备、bonding、EID 参数显式调整。
`--expected-eid`/`--peer-expected-eid` 默认沿用原 Redis 两机地址；传空字符串仅
取消固定地址核对，仍要求所选 EID 存在且非零。

## 分发与制品身份

成功构建写入 `build-manifest.json` 与 `completed-build.json`：固定依赖、源码
身份摘要、编译器、SDK 头和 target 二进制 SHA-256。源码身份包括实验工具与
构建输入，不含文档。入口复制前始终核对，`--skip-build` 或省略 build 阶段
也不绕过；缺记录、源码/SDK/二进制变化时要求重建。

入口把制品放在本工程 `install/bin`，只向 agent1 分发私有二进制、采集工具与
身份记录，不复制/替换系统动态库。远端可为新/空目录、已有本实验 ownership
标记的目录，或干净的专用 fbthrift clone；clone 中被跟踪的工具文件必须与上传
字节一致，不覆盖其源码。未知非空目录、系统目录和 Redis/Valkey 工程被拒绝。
可用 `--peer-root` 指定专用路径。

`preflight.json`/`peer-preflight.json` 保存设备与队列限制、所选 EID/CTP、
SDK/runtime 哈希、导出符号、软件包、CPU/NUMA 和 libc；
`binaries.json`/`peer-binaries.json` 保存 ELF、哈希和 `ldd`。
RPC 栈虽使用静态库，最终程序仍依赖 glibc、libstdc++、OpenSSL 等系统动态库；
两端同架构不等于动态库兼容。预检和本地单元测试是必要检查，真实 payload
RPC 仍必须通过。远端检查失败也尝试取回报告，详见 `peer-report-retrieval.json`；
没有取回报告不能解释为通过。

## 结果与离线重分析

输出目录必须新建。`workflow-index.json` 汇总阶段/套件、选中/跳过原因、
每份结果与采集覆盖；`status=completed` 不替代错误、超时、实际 transport、
复制、池、关闭和 profiler 缺测检查。原件保存在 `results/<suite-plan-name>/`。
回传完整目录与构建清单，不只回传聚合 QPS。

```bash
bash tools/fbthrift-build/run-server1.sh --stages analyze \
  --results /path/to/copied-completed-run \
  --output /path/to/new-analysis-directory
```

仅分析阶段不访问 SSH 或硬件，不重跑负载；可在结果目录搬迁后重新定位矩阵。
更多参数、分母和缺测解释见[采集工具](../fbthrift-lab/README.md)和
[双机指南](../../docs/fbthrift-analysis/16-two-host-workflow.md)。
