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

## 应用如何构建

应用入口是 [server.cpp](../../thrift/benchmark/transport_lab/server.cpp) 和
[client.cpp](../../thrift/benchmark/transport_lab/client.cpp)。构建依赖按以下顺序展开，
不需要预先安装另一套 Thrift 编译器：

```text
固定提交的 Folly / Fizz / Wangle / mvfst + 系统开发依赖
  → 本仓库 thrift 编译器、thriftcpp2 / Rocket RPC 库
  → TransportLab.thrift 生成的 C++ 类型、客户端和服务端处理器
  → fbthrift_transport_lab_server / fbthrift_transport_lab_client
  + --urma：URMA Core → NativeProvider / Folly AsyncTransport → Rocket 建链工厂
```

[TransportLab.thrift](../../thrift/benchmark/transport_lab/TransportLab.thrift) 定义业务接口，
[应用 CMake](../../thrift/benchmark/transport_lab/CMakeLists.txt) 调用仓库内 `thrift`
目标生成代码，再编译 `fbthrift_transport_lab_idl`。修改 IDL 后重新构建即可，
不要手工修改生成目录。业务、负载参数与 benchmark 的测量范围见
[应用说明](../../thrift/benchmark/transport_lab/README.md)。

一键入口默认明确构建 **10 个目标，不包含 `ProtocolBench`**：

| 类别 | 目标 |
| --- | --- |
| 双端应用 | `fbthrift_transport_lab_server`、`fbthrift_transport_lab_client` |
| 应用回归 | `fbthrift_transport_lab_histogram_test`、`fbthrift_response_factory_test` |
| 传输回归 | `urmalab_core_test`、`urmalab_transport_test`、`urmalab_polling_test`、`urmalab_native_load_test`、`urmalab_process_pool_test` |
| 预备连接池回归 | `fbthrift_urma_prepared_pool_test` |

编译器、生成代码库和 native ABI shim 是这些目标的依赖。`ProtocolBench` 是
[编解码微基准](../../thrift/lib/cpp2/test/ProtocolBench.cpp)，可手动构建；它不产生
双机 RPC。注意：[build.py](build.py) 自身不传 `--target` 时默认构建
`thriftcpp2` 和 `ProtocolBench`，与一键入口的目标集不同。

## 构建依赖与固定版本

[layout.py](layout.py) 同时支持直接 clone（源码在工程根目录）和历史源码包
（源码在 `ROOT/fbthrift`）。默认工作目录为 `.build-fbthrift-lab`；脚本显式禁用
Folly/Fizz/Wangle/mvfst 系统包查找，使用下列提交。完整版本以当前仓库的
[固定提交文件](../../build/deps/github_hashes)为准，构建清单记录完整提交和归档哈希。

| 源码依赖 | 当前提交前 12 位 | 固定版本文件 |
| --- | --- | --- |
| Folly | `c517b06a4bfc` | `facebook/folly-rev.txt` |
| Fizz | `7924cf1d5ecd` | `facebookincubator/fizz-rev.txt` |
| Wangle | `16e660e4c1df` | `facebook/wangle-rev.txt` |
| mvfst | `473f490101e2` | `facebook/mvfst-rev.txt` |

其他依赖由[顶层 CMake](../../CMakeLists.txt)及固定 Folly 的
`CMake/folly-deps.cmake` 检测。系统安装并不由上述四个提交锁定；记录实际包版本、
`CMakeCache.txt` 和链接库，不能只记录 fbthrift 的 Git 提交。

| 条件 | 需要的依赖与处理方式 |
| --- | --- |
| 配置和编译工具 | CMake ≥ 3.24、Ninja、C/C++ 编译器及支持本源码的 C++20 标准库；`pkg-config` 用于部分库检测。默认 `clang++-19` / `clang-19`，并非声明其他编译器都不支持 |
| Python 工具 | `tarfile.data_filter`，通常 Python 3.12+ 或带安全回移的版本；`--prepare-only` 不要求编译器/CMake/Ninja 已安装 |
| 基础库 | Boost ≥ 1.69 的 context/filesystem/program_options/regex、FastFloat、fmt、gflags、glog、libevent、OpenSSL ≥ 1.1.1、ZLIB、Zstd、xxhash、libsodium，以及线程和 Linux `libatomic` 支持；需开发头和链接库，不能只有运行库 |
| 可自动准备的后备路径 | 找不到时，固定 Folly 可按自身 manifests 获取 Boost/FastFloat/fmt/gflags/glog/libevent/OpenSSL；fbthrift 可按 [manifests](../../build/fbcode_builder/manifests) 获取 xxhash/libsodium。OpenSSL 源码构建另需 Perl 和 make，libsodium 源码构建需 make |
| 当前 wrapper 的 benchmark 配置 | **Google Benchmark 的 CMake package 必需**：脚本固定 `THRIFT_BENCHMARKS=ON`，配置阶段即执行 `find_package(benchmark CONFIG REQUIRED)`，即使本轮不编译 `ProtocolBench` |
| 可选能力 | BZip2/LZMA/LZ4/Snappy、libunwind/libdwarf 等按检测结果启用，不把它们全部视为应用的必装包；本 wrapper 关闭 LibUring，TCP 使用本实验的 libevent 路径 |

wrapper 关闭上游 `THRIFT_TESTS`、`BUILD_TESTS` 和两种 Python binding，故本流程
不要求为这些功能安装 GTest/Cython；上表中的实验回归目标有自己的构建规则。
这些规则不等于完整上游测试已运行。入口不安装软件包，不覆盖系统 Folly、URMA
或 Redis 制品。

## 分步构建与产物

以下命令均从工程根目录执行。prepare 只准备四份固定依赖并写清单；configure
执行 CMake 的依赖/编译器检查并生成 Ninja 规则；普通 `build.py` 调用再次配置，
然后编译指定目标，成功后才写 `completed-build.json`。

```bash
# 1. 准备源码依赖；不编译应用。
python3 tools/fbthrift-build/build.py --prepare-only

# 2. 配置 URMA 应用；改成目标实际安装的 SDK 头目录。
python3 tools/fbthrift-build/build.py --lab --urma \
  --urma-include /path/to/deployed/urma/include --configure-only

# 3. 编译与一键入口相同的 10 个目标。
python3 tools/fbthrift-build/build.py --lab --urma --jobs 2 \
  --urma-include /path/to/deployed/urma/include \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
    fbthrift_transport_lab_histogram_test fbthrift_response_factory_test \
    urmalab_core_test urmalab_transport_test urmalab_polling_test \
    urmalab_native_load_test urmalab_process_pool_test fbthrift_urma_prepared_pool_test

# 4. 本机软件回归；不代表设备 DMA 或双机性能测试。
for test in fbthrift_transport_lab_histogram_test fbthrift_response_factory_test \
  urmalab_core_test urmalab_transport_test urmalab_polling_test \
  urmalab_native_load_test urmalab_process_pool_test fbthrift_urma_prepared_pool_test; do
  ".build-fbthrift-lab/build/bin/$test" || exit 1
done
# native 无参分支检查缺失库等错误；显式传 shim 才执行额外的 SDK ABI 调用测试。
.build-fbthrift-lab/build/bin/urmalab_native_load_test \
  .build-fbthrift-lab/build/lib/liburmalab_native_shim.so
```

当前顶层构建用 `ctest -N` 可能发现零个测试，不以 CTest 空测试集作为回归通过。
一键入口直接执行上述 8 个无参测试，再执行应用与握手 smoke；带 shim 的额外
native ABI 分支使用上述手动命令。shim 不执行设备 DMA，也不是吞吐测试。

TCP-only 不传 `--urma`，无需 URMA SDK、liburma 或 UB 设备；仍保持
`THRIFT_RPC=ON`，会配置 Folly/Fizz/Wangle/mvfst。建议使用独立工作目录，避免
与一键流程的 URMA 构建缓存混用：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro \
  --lab --configure-only
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro --lab --jobs 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client
# 可选的本机编解码微基准。
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro --lab \
  --target ProtocolBench
```

URMA 构建需要 SDK 头，`NativeProvider` 通过 `dlopen` 在运行时加载 `liburma.so`；
编译和 FakeProvider/ABI shim 测试不要求硬件，真正的 URMA RPC 则要求两端有
匹配的 SDK/runtime/provider、内核驱动、有效设备/EID 和网络配置。
`build.py --urma` 按显式路径、系统头、包内参考头顺序查找 SDK；参考头仅用于
编译。双机入口只接受目标已有安装，不把参考头当作部署 ABI 的证明。

| 默认路径 | 内容 |
| --- | --- |
| `.build-fbthrift-lab/deps/` | 四份固定归档及解包源码 |
| `.build-fbthrift-lab/build/bin/` | `thrift`、应用、所请求的测试程序及可选 `ProtocolBench` |
| `.build-fbthrift-lab/build/lib/` | fbthrift/应用 IDL 等库；native 测试 shim 为 `liburmalab_native_shim.so` |
| `.build-fbthrift-lab/build/thrift/benchmark/transport_lab/gen-cpp2/` | 生成的 `TransportLabAsyncClient`、处理器、类型和元数据 |
| `.build-fbthrift-lab/build/` | `CMakeCache.txt`、`compile_commands.json` 和 Ninja 规则 |
| `.build-fbthrift-lab/` | `build-manifest.json`、成功构建后的 `completed-build.json` |

`--work` 改变上述前缀。wrapper 禁用安装规则，不执行系统 `cmake --install`；
一键入口另把已核验的制品复制到私有 `install/bin`。直接执行 `cmake --build`
不会刷新 wrapper 的制品身份记录；正式分发使用一键 build 阶段或上述完整目标集。
请求的编译参数为 `-O2 -g1 -DNDEBUG -fno-omit-frame-pointer`，依赖可能追加参数，
以 `compile_commands.json` 为准。默认单任务，可用 `--jobs` 调整；可通过
`--compiler` / `--c-compiler` 选工具链，`--linker default` 使用默认链接器，
否则默认自动选择已存在的 lld。

## 离线准备与运行环境

没有网络时，可导入已有固定归档；文件名须为 `<name>-<完整固定提交>.tar.gz`：

```bash
python3 tools/fbthrift-build/build.py --prepare-only --offline \
  --dependency-cache /path/to/pinned-archives
```

后续在同一工作目录复用 `deps`。`--offline` 只禁止 Python 工具下载这四份归档，
不约束 CMake 的 FetchContent/ExternalProject；其他依赖须预先安装到 CMake
可发现的位置，或另行备齐其源码缓存。prepare 成功不代表离线 configure/build
也能成功。[bundle.py](bundle.py) 可封装源码、工具、文档及已准备的四份归档，
可选携带 SDK 参考头；不包含整套系统开发包、驱动或可搬迁的 CMake 构建缓存。

双机执行除应用动态库外还需 Bash、Python、SSH、`numactl`、`taskset`、
`readelf`、`ldd`、`urma_admin` 等入口检查工具；perf/BPF 仅在相应诊断套件需要。
Git 用于 clone/源码身份和可用的本地依赖归档；已准备的无 `.git` 源码包也可构建。
入口 Python 可用 `FBL_PYTHON=/path/to/python3`，远端可用 `--peer-python`。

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

常见构建故障可先按下表定位，不通过改清单或跳过核验绕过问题：

| 现象 | 检查与处理 |
| --- | --- |
| `required tool not found` 或 C++20 编译失败 | 指定实际 `--compiler` / `--c-compiler`，同时检查标准库头与链接库；更换工具链使用新的 `--work`，不复用旧 CMake 缓存 |
| 找不到 `benchmarkConfig.cmake`、ZLIB/Zstd 等 | 补齐对应开发包及 CMake 查找路径；Google Benchmark 是当前 configure 的依赖，不能因目标列表未含 `ProtocolBench` 而省略 |
| `Missing pinned archive` / `existing source does not match` | 核对固定提交和缓存文件名；为新提交使用匹配归档及新工作目录，不改 `.transport-lab-revision` 冒充匹配 |
| 编译进程被杀或链接内存不足 | 查看进程退出原因和系统 OOM 记录，先降为 `--jobs 1`；应用运行时内存预算不等于编译所需内存 |
| 找不到实验 target / 运行时不支持 URMA | 配置和构建都保留 `--lab`；URMA 目标另需 `--urma` 和实际 SDK。TCP-only 二进制不会因运行时安装 liburma 而增加 URMA 能力 |
| `dlopen`/符号缺失、SDK 或制品身份不匹配 | 对照两端预检与构建清单，修正 SDK/runtime 路径或重建完整目标集；ABI shim 通过不能替代真实 provider 检查 |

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
