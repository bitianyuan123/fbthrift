# 从依赖到 TransportLab 应用的构建步骤

本文从源码构建一个可运行的 fbthrift RPC 测试应用。先完成 TCP 构建和本机功能测试，
再按第 8 步增加 URMA。双机地址、CPU/NUMA 分配、负载矩阵和采集步骤见
[第 16 章](../../docs/fbthrift-analysis/16-two-host-workflow.md)，这里不重复一键套件说明。

**已完成 TCP 入门、准备继续当前双机测试：直接执行[双机操作指南第 2 步](../../docs/fbthrift-analysis/16-two-host-workflow.md#2-更新代码构建部署并做功能测试)。**
该步骤包括增量构建、部署和功能测试；无需按本文再做一轮独立教学构建。
双机入口新增 `--urma-memory-mode system|hugetlb|prefer_hugetlb` 和
`--urma-hugepage-bytes`（0 为主机默认尺寸）；操作指南选择大页优先且允许回退。
分配规则与严格大页验收见[内存分配说明](../../docs/fbthrift-analysis/17-memory-allocation.md)。

三份主指南的分工是：**本文负责构建参考**，
[应用指南](../../thrift/benchmark/transport_lab/README.md)负责负载、指标和瓶颈分析，
[双机指南](../../docs/fbthrift-analysis/16-two-host-workflow.md)负责实际执行和验收。
功能已通过、需要定位 TCP/URMA 差异时，使用[性能诊断操作](../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md)：相同负载的无采样对照、应用采样、perf/BPF 分开执行。
已通过 TCP 本机测试、准备比较 TCP/URMA 的用户，直接按双机指南继续；不必先做
本文第 8 步的独立 `native-intro` 教学构建，再为组合入口重编一次。

以下命令从 fbthrift 仓库根目录执行。TCP 工作目录统一为
`.build-fbthrift-lab/tcp-intro`，URMA 使用 `.build-fbthrift-lab/native-intro`。
二者分开，避免同一 CMake 缓存反复切换编译器或传输选项。
组合入口固定使用 `.build-fbthrift-lab/build`，会在同一份 Native 应用中分别选择
TCP/URMA；它不会自动消费 `tcp-intro` 或 `native-intro` 的二进制。

现场故障和修复依据单独记录在[双机故障说明](../../docs/fbthrift-analysis/16-two-host-troubleshooting.md)，
负载矩阵与统计解释见[双机测试参考](../../docs/fbthrift-analysis/16-two-host-reference.md)。

## 1. 先准备哪些依赖

最终构建的是 [server.cpp](../../thrift/benchmark/transport_lab/server.cpp) 和
[client.cpp](../../thrift/benchmark/transport_lab/client.cpp)。它们使用生成的业务接口，
链接 `thriftcpp2` RPC 库；RPC 库又依赖下表中的基础组件。

| 源码依赖 | 在本工程中的作用 | 当前固定提交前 12 位 |
| --- | --- | --- |
| Folly | EventBase、线程池、Future、IOBuf、异步 socket 和同步工具 | `c517b06a4bfc` |
| Fizz | TLS 支持；本实验的明文 TCP 不因此变成 TLS | `7924cf1d5ecd` |
| Wangle | 服务端连接接入、连接管理等网络基础设施 | `16e660e4c1df` |
| mvfst | QUIC 支持；当前 TCP/URMA 测试不使用 QUIC 传输 | `473f490101e2` |

[build.py](build.py) 从本仓库 [build/deps/github_hashes](../../build/deps/github_hashes)
读取完整提交，准备这四份源码，禁用它们的系统包查找。后续 CMake 按目标依赖编译，
无需先分别安装四个项目。TCP-only 仍配置它们，因为脚本启用了 `THRIFT_RPC`。

构建机还须提供以下工具和开发依赖；头文件、链接库和 CMake package 都可能需要，
仅安装运行库不够。系统包名随发行版不同，下表使用源码实际查找的库名。

| 项目 | 要求 |
| --- | --- |
| 编译工具 | CMake ≥ 3.24、Ninja、成对的 C/C++ 编译器与 C++20 标准库；可显式指定，也可自动发现，规则见第 4 步；部分库检测使用 `pkg-config` |
| Python | 具有 `tarfile.data_filter`，通常为 Python 3.12+ 或带安全回移的版本；准备依赖阶段不要求编译器已安装 |
| Folly/RPC 基础库 | Boost ≥ 1.69 的 context/filesystem/program_options/regex、FastFloat、fmt、gflags、glog、libevent、OpenSSL ≥ 1.1.1、ZLIB、Zstd、xxhash、libsodium；Linux 还使用线程库和 `libatomic` |
| Benchmark 库（按需） | 仅启用 `ProtocolBench` 微基准时需要 Google Benchmark 的开发库和 CMake package；TransportLab server/client 不需要 |
| 按需检测 | BZip2/LZMA/LZ4/Snappy、libunwind/libdwarf 等为可选能力；不要把它们全部当作必装包 |

依赖规则可查[顶层 CMake](../../CMakeLists.txt)及准备后的
`deps/folly/CMake/folly-deps.cmake`。脚本关闭 LibUring、上游测试和 Python binding；
本实验使用 libevent 路径，不要求为关闭的测试/binding 安装 GTest、Cython。

## 2. 在线准备源码依赖

先取得工程，已有 checkout 可跳过：

```bash
git clone --branch dev/urma-two-host-perf-20261021 \
  git@gitcode.com:m0_55516326/fbthrift.git /home/bty/dev_fbthrift
cd /home/bty/dev_fbthrift
```

准备四份固定源码：

```bash
python3 tools/fbthrift-build/build.py \
  --work .build-fbthrift-lab/tcp-intro --prepare-only
```

成功后，`tcp-intro/deps/` 下有 `folly/`、`fizz/`、`wangle/`、`mvfst/` 和对应的
`<name>-<完整提交>.tar.gz`，`tcp-intro/build-manifest.json` 记录提交与归档哈希。
这一步不编译库或应用。已有归档或同级 Git 仓库包含所需提交时可复用，否则访问 GitHub。

**联网不只发生在 prepare。** 配置时，固定 Folly 可补取缺失的
Boost/FastFloat/fmt/gflags/glog/libevent；具体来源以其 manifests 为准。
fbthrift 也有 xxhash/libsodium 后备下载。OpenSSL/libsodium
的外部源码构建还可能在编译阶段下载；OpenSSL 后备构建需 Perl 和 make，
libsodium 后备构建需 make。预装可被 CMake 找到的开发包，可避免相应后备下载。

## 3. 离线机器如何取得依赖

在线机器完成第 2 步后，制作包含工程和四份固定归档的源码包：

```bash
python3 tools/fbthrift-build/bundle.py --work .build-fbthrift-lab/tcp-intro \
  --output /tmp/fbthrift-source.tar.gz
```

产物为源码包和同名 `.sha256` 文件；不包含系统开发包、编译器、URMA 驱动或运行库。
输出文件必须尚不存在。把两份文件及目标发行版/架构的离线开发依赖带到目标机。

在目标机的新目录解包后，从解包根目录操作：

```bash
mkdir -p /home/bty/fbthrift-offline
tar -xzf /path/to/fbthrift-source.tar.gz -C /home/bty/fbthrift-offline
cd /home/bty/fbthrift-offline
```

包内归档固定放在 `.build-fbthrift-lab/deps`，将它们导入本教程的工作目录：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro \
  --prepare-only --offline --dependency-cache .build-fbthrift-lab/deps
```

这一步只保证四份源码无需联网。**`--offline` 不禁止 CMake 后备下载，也不证明完整
离线构建已经准备好。** 第 1 步的工具与基础开发库仍须先安装，或放入 CMake 可发现的
依赖前缀。不能把另一台机器的 CMake 缓存直接搬来代替这些依赖。

例如，已将适合目标机的依赖安装到 `/opt/fbthrift-deps`，可执行下一步的离线配置：

```bash
CMAKE_PREFIX_PATH=/opt/fbthrift-deps \
  python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro \
  --lab --offline --configure-only
```

配置仍缺库时先补依赖；不要把尝试下载失败解释成 `--offline` 已完成完整环境准备。
源码包没有 `.git` 也可使用上述流程。[layout.py](layout.py) 还兼容历史 `ROOT/fbthrift` 布局。

## 4. 配置 TCP 应用构建

### 4.1 测试机只有 Clang 17 时

`required tool not found: clang++-19` 是旧版脚本把开发机编译器名称作为默认值导致的，
发生在 CMake 配置和源码编译之前，不是 FBThrift 已经编译失败。无需将 Clang 17 改名为
19，也无需因此重下第 2 步的四份源码。已有 `--prepare-only` 成果，且该工作目录尚无
其他编译器的 CMake 缓存时，可以直接执行：

```bash
command -v clang++-17 clang-17 cmake ninja
clang++-17 --version
clang-17 --version
mkdir -p .build-fbthrift-lab/tcp-intro
(
  set -o pipefail
  python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro \
    --compiler clang++-17 --c-compiler clang-17 --linker default \
    --lab --configure-only 2>&1 | tee .build-fbthrift-lab/tcp-intro/configure.log
)
```

括号内命令失败会返回非零状态，但不会退出当前终端。配置失败时先看第 10 步，
不要继续执行编译命令。`--linker default` 使用所选编译器的默认链接器，
不额外依赖 lld；它不代表指定了某一版系统 linker。

当前源码要求 C++20，而不是硬性要求 Clang 19：[顶层 CMake](../../CMakeLists.txt)
声明 `cxx_std_20`，固定 Folly 的 `folly/Portability.h` 保留了 Clang 19 以前的协程兼容
处理。[LLVM 17 发布说明](https://releases.llvm.org/17.0.1/tools/clang/docs/ReleaseNotes.html#c-20-feature-support)
说明其非 Windows 目标支持 C++20 协程。**这些依据支持尝试 Clang 17，但不证明本工程
全部目标已在 ARM64 + Clang 17 上通过。** 当前已有该环境的 Native 十目标构建、
软件测试及本机 TCP 检查通过的回传；真实 URMA 双机验证仍待执行。
还需要本机配套的 C++ 标准库；本工程历史 Clang 19 结果仅代表当时那套工具链。

更新后的脚本会在配置前实际编译、链接 C 程序及使用 coroutine、concepts、span、ranges
的 C++20 小程序，并将记录保存在工作目录的 `toolchain-check/`。它能提前发现基本语言、
头文件或链接问题；不替代整个 Folly/FBThrift 编译、运行及真实设备验证。

### 4.2 自动选择、环境变量和已有缓存

其他机器可以自动发现编译器；已按 4.1 或第 3 步完成配置则不用再执行：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro \
  --lab --configure-only
```

`--lab` 把 TransportLab 应用加入构建；未指定 `--target` 时，默认构建 server/client、
直方图测试和响应分配器测试四个目标。显式 `--target` 覆盖这组默认值。
此时未传 `--urma`，不查找 URMA SDK；未传 `--benchmarks` 且目标不含 `ProtocolBench`
时，脚本设置 `THRIFT_BENCHMARKS=OFF`，不要求 Google Benchmark。
成功后生成 `tcp-intro/build/CMakeCache.txt`、`build.ninja` 和 `compile_commands.json`，
尚未生成可执行应用。配置报缺少编译器或开发库时，应先解决该错误。

编译器选择规则如下：

1. 显式 `--compiler` / `--c-compiler` 优先于环境中的 `CXX` / `CC`。
2. 没有显式或环境覆盖、已有 CMake 缓存时，复用该目录记录的 C/C++ 编译器。
3. 新工作目录自动查找完整的编译器对，依次尝试 `clang++-19`、`clang++`、
   `clang++-18`、`clang++-17`、`g++`、`c++` 及对应 C 编译器。找到名称后仍要通过能力检查。
4. 显式选择失败时直接报错，不悄悄换成另一套编译器。指定的编译器与已有缓存不符时，
   使用新 `--work`；不要覆盖旧缓存或靠改名绕过检查。

建议同一批实验明确使用一套 C/C++ 工具链。环境变量仅影响传给新命令的选择，例如
`CXX=clang++-17 CC=clang-17 python3 tools/fbthrift-build/build.py ...`；切换终端后不必
恢复这些变量才能使用已经配置好的目录。`--prepare-only` 不需要编译器，也不运行能力检查。
一键入口 `run-server1.sh` 的 build 阶段使用同一套检查规则。

默认编译参数是 `-O2 -g1 -DNDEBUG -fno-omit-frame-pointer`；实际参数看
`compile_commands.json`。默认链接器策略为自动发现可用的 lld；本教程的 Clang 17 路径
在后续重新配置时显式保留 `--linker default`。自动策略遇到已有 CMake 缓存时，先复用
其 `CMAKE_EXE_LINKER_FLAGS`，不因为后来安装了 lld 就改变这次构建。

若要从已配置的 Clang 19 切到 17，可新建 `.build-fbthrift-lab/tcp-clang17`，
通过 `--dependency-cache .build-fbthrift-lab/tcp-intro/deps` 复用四份归档。
新目录还会重新配置基础依赖；不能复制旧 `build/` 来代替。

### 4.3 旧脚本在 Google Benchmark 处配置失败时

如果 Clang 17 已被识别，最后报错为
`thrift/lib/cpp2/test/CMakeLists.txt:48 (find_package)` 找不到
`benchmarkConfig.cmake` / `benchmark-config.cmake`，当前仍是 **CMake 配置未完成**，
尚未开始编译应用。此前的 `Performing Test ... - Failed` 往往是平台能力探测结果；
应以最后的 `CMake Error` 为本次阻塞原因，不能把每项探测失败都当成编译器不支持。

旧脚本无论 `--target` 选择什么都强制 `THRIFT_BENCHMARKS=ON`，因此配置了额外的
`ProtocolBench`，并在配置阶段要求 Google Benchmark。TransportLab、`thriftcpp2`、
Thrift 编译器和业务 IDL 都不依赖这个目标；关闭该开关仍保留完整的应用构建依赖。
Folly 自带的 `Benchmark.cpp` 属于 Folly 的基准支持库，也不要求 Google Benchmark。

**仅限本机本工作目录已留下本次 Clang 17 配置的 `build/CMakeCache.txt` 时**，
可以不更新脚本，直接复用缓存继续。以下两条命令从当前 fbthrift 源码根目录执行，
第二条只在重新配置成功后运行：

```bash
cmake -S . -B .build-fbthrift-lab/tcp-intro/build \
  -DTHRIFT_BENCHMARKS=OFF &&
cmake --build .build-fbthrift-lab/tcp-intro/build --parallel 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client
```

缓存保留已选的编译器、固定依赖路径及 `THRIFT_RPC=ON`、`THRIFT_TRANSPORT_LAB=ON`
等设置；不要用这组简写建立新工作目录，也不要紧接着重跑旧版 `build.py`，否则它会
再次把微基准打开。成功后两个应用位于 `tcp-intro/build/bin/`，可继续运行第 7 步的
TCP smoke test；这里没有构建那两个回归测试，也不会写入 `completed-build.json`。
后续需要完整测试和构建身份记录时，更新脚本后按第 7 步执行四目标构建。

### 4.4 最终链接出现大量 `io_uring_*` 未定义符号

若已经生成 `libfbthrift_transport_lab_idl.a`，随后在链接 client/server 时报
`io_uring_register_files_update`、`io_uring_queue_init_params` 等未定义引用，
先核对链接命令是否缺少 liburing。本次 ARM64/Clang 17 现场共有 51 条、20 种
`io_uring_*` 未定义引用；nullability/deprecated/RWX 提示不是这次退出的原因。

根因是两个开关不一致：旧构建脚本传入 `CMAKE_DISABLE_FIND_PACKAGE_LibUring=ON`，
去掉了链接依赖；固定 Folly 的 `folly/io/async/Liburing.h` 却只依据 Linux 与
`__has_include(<liburing.h>)` 开启实现。测试机有该系统头文件，便编译了对应代码。
开发机没有该头文件时，普通配置成功无法覆盖这个缺陷。单独给编译器添加
`-DFOLLY_HAS_LIBURING=0` 也不够，因为上游头会重新定义它。

工程修复位于[顶层 CMake](../../CMakeLists.txt)和
[FollyNoLiburing.h](../../thrift/cmake/FollyNoLiburing.h)：仅对源码构建的 Folly，
在禁用库查找时，通过 `folly_deps` 为所有 C++ 对象和消费者传播预包含配置头。
它先包含原始头，再把宏置为 0；原始头的 `#pragma once` 防止后续包含恢复为 1。
这样保留 libevent 路径，同时关闭编译分支和链接依赖；不修改下载源码或系统库。
预编译的 imported Folly 不受这项处理。此配置仅供构建树使用，显式要求安装输出会被
拒绝，避免安装后的自动检测头与已编译库不一致。

**测试机尚未同步工程修复时**，可在仓库根目录用下面的构建目录内临时配置继续。
只适用于已完成前几步、缓存与 pinned Folly 源码都在 `tcp-intro` 的情况；它保留原有
`CMAKE_CXX_FLAGS`，不删除编译产物或重新下载依赖。配置头使用绝对源码路径，因而
不会要求 Boost 等依赖额外设置 Folly include 路径。

```bash
(
  set -euo pipefail
  FB_WORK="$PWD/.build-fbthrift-lab/tcp-intro"
  test -f "$FB_WORK/build/CMakeCache.txt"
  test -f "$FB_WORK/deps/folly/folly/io/async/Liburing.h"
  cat > "$FB_WORK/no-liburing.h" <<EOF
#pragma once
#include "$FB_WORK/deps/folly/folly/io/async/Liburing.h"
#undef FOLLY_HAS_LIBURING
#define FOLLY_HAS_LIBURING 0
EOF
  FB_FLAGS=$(sed -n 's/^CMAKE_CXX_FLAGS:[^=]*=//p' "$FB_WORK/build/CMakeCache.txt")
  case "$FB_FLAGS" in
    *"$FB_WORK/no-liburing.h"*) ;;
    *) FB_FLAGS="$FB_FLAGS -include \"$FB_WORK/no-liburing.h\"" ;;
  esac
  cmake -S . -B "$FB_WORK/build" \
    -DTHRIFT_BENCHMARKS=OFF -DCMAKE_DISABLE_FIND_PACKAGE_LibUring=ON \
    "-DCMAKE_CXX_FLAGS:STRING=$FB_FLAGS" \
    2>&1 | tee "$FB_WORK/configure.no-uring.log"
  cmake --build "$FB_WORK/build" --parallel 2 \
    --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
    2>&1 | tee "$FB_WORK/build.no-uring.log"
)
```

改变编译特性后需要重编受影响对象，可能重新执行较多步骤；不能只重试最终链接。
这是关闭可选 io_uring 后端，不是关闭 TCP/URMA RPC。后续继续使用 `cmake --build`；
旧版 `build.py` 仍有前述强制启用微基准的问题。手工构建不刷新完成身份记录。
同步新版工程后，建议用新工作目录完成正式构建与验收，复用原目录 `deps/` 归档即可；
临时配置头留在原目录，不需要删系统头文件。

成功需看到两个可执行文件链接完成，再执行第 7 步的 TCP smoke test；仅静态库生成
不代表应用成功。失败时提供 `build.no-uring.log` 中首个错误、完整链接命令和上下文，
无需整包。新的回归测试会模拟系统存在 liburing 头，避免无该开发包的机器掩盖问题。

## 5. 编译 RPC 库和 Thrift 编译器

```bash
cmake --build .build-fbthrift-lab/tcp-intro/build --parallel 2 \
  --target thriftcpp2 thrift
```

CMake 会先编译所需依赖及 fbthrift 内部 IDL，再生成
`tcp-intro/build/lib/libthriftcpp2.a` 和 `tcp-intro/build/bin/thrift`。
`thriftcpp2` 包含 C++ RPC/服务器/Rocket 实现；`thrift` 把 `.thrift` 定义转换为代码。
它不是服务端程序，不需要另装 Apache Thrift 编译器。

这是耗时较长的一步。内存不足时把 `--parallel 2` 降为 `--parallel 1`；
编译所需内存与后续 RPC 运行时的内存预算不同。

## 6. 从业务 IDL 生成 C++ 类型和序列化代码

```bash
cmake --build .build-fbthrift-lab/tcp-intro/build --parallel 2 \
  --target fbthrift_transport_lab_idl
```

[TransportLab.thrift](../../thrift/benchmark/transport_lab/TransportLab.thrift) 定义
`Request`、`Response`、普通 binary 的 `SerializedRequest/SerializedResponse`，
以及 `noop`、`echo`、`serialize` 服务方法。[应用 CMake](../../thrift/benchmark/transport_lab/CMakeLists.txt)
通过 `thrift_generate(... LANGUAGE cpp2 SERVICES TransportLab)` 调用刚构建的编译器。

生成文件位于 `tcp-intro/build/thrift/benchmark/transport_lab/gen-cpp2/`：

| 生成文件 | 用途 |
| --- | --- |
| `TransportLab_types.h`、`TransportLab_types.cpp` | 请求/响应 C++ 类型 |
| `TransportLab_types.tcc`、`TransportLab_types_serialization.cpp`、`TransportLab_types_binary.cpp`、`TransportLab_types_compact.cpp` | 类型的读写与协议编解码实现 |
| `TransportLabAsyncClient.*`、`TransportLab_handlers.h`、`TransportLab_processmap_*.cpp` | 客户端调用、服务端接口及方法分派 |

本目标还将生成代码编译成 `build/lib/libfbthrift_transport_lab_idl.a`。
修改 IDL 后重新构建会重新生成，勿手改 `gen-cpp2`。

**Thrift 编译器生成代码，不生成压测数据文件。** 实际 payload 由
[客户端](../../thrift/benchmark/transport_lab/client.cpp)在运行时调用
[makePayload/makeStringPayload](../../thrift/benchmark/transport_lab/Common.h)，按
`--request_bytes` 创建；请求另携带 `response_bytes`、`work_iterations` 等值。
每次 RPC 再使用生成的代码编码/解码。`Buffer` 的 C++ 类型是 `folly::IOBuf`，
普通 `binary` 对应 `std::string`；两条路径的复制行为不同，见[应用说明](../../thrift/benchmark/transport_lab/README.md)。

## 7. 构建应用并验证 TCP RPC

如果刚按 4.3/4.4 用旧脚本缓存完成构建，先用下面命令确认两个应用目标都已完成。
它复用现有配置，也保留临时的 liburing 处理；已有产物最新时通常显示无须构建。
命令退出 0 才表示所列两个目标构建成功。末尾的 nullability/deprecated/RWX 警告
本身不表示构建失败，也不能只凭最后一个进度编号判断成功。

```bash
cmake --build .build-fbthrift-lab/tcp-intro/build --parallel 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client
```

随后可以直接运行下方的本机 TCP 功能测试。它只依赖这两个应用，不要求先构建
下面两个回归程序，也不读取 `completed-build.json`。**此路径不重跑旧版 build.py。**

同步更新后的脚本后，完整的应用和回归程序构建命令为：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro --lab --jobs 2 \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
    fbthrift_transport_lab_histogram_test fbthrift_response_factory_test
```

这一步编译 `server.cpp`、`client.cpp` 及两个回归测试，链接前面生成的库，
产物在 `tcp-intro/build/bin/`。脚本会再次配置，但已有目标可增量复用；成功后
`completed-build.json` 记录本次完整的四个目标。离线执行时另加 `--offline`。
上例显式保留第 4.1 步的 Clang 17，避免旧版脚本在再次配置时选回 Clang 19。
使用其他工具链时同步替换两项编译器参数；更新后的脚本在未传编译器选项且未设置
`CC/CXX` 时，也会沿用第 4 步的缓存。
第 5、6 步的 `cmake --build` 同样使用缓存，不重新选择工具链。

先运行两个不需要远端机器的回归程序：

```bash
.build-fbthrift-lab/tcp-intro/build/bin/fbthrift_transport_lab_histogram_test
.build-fbthrift-lab/tcp-intro/build/bin/fbthrift_response_factory_test
```

再运行本机 TCP 功能测试；脚本自动启动服务端、发请求、停止服务端并核对统计：

```bash
(
  set -euo pipefail
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  FB_SMOKE=$(mktemp -d "$PWD/.build-fbthrift-lab/tcp-intro/tcp-smoke-XXXXXXXX")
  printf 'RESULTS_PATH=%s\n' "$FB_SMOKE"
  python3 -B thrift/benchmark/transport_lab/smoke_test.py \
    --bin-dir .build-fbthrift-lab/tcp-intro/build/bin \
    --artifacts "$FB_SMOKE" 2>&1 | tee "$FB_SMOKE/console.log"
)
```

从仓库根目录运行上述命令；每次创建新结果目录，无需恢复其他终端的变量。
仅在子 shell 内去掉动态注入并启用 Python 断言，父 shell 环境不变。需要 Python 3.8
或更新版本，不使用 `python -O`，避免跳过脚本的验收断言。
成功时脚本退出 0，终端 `checks` 中 15 项均为 `passed`，并生成 `test-result.json`。
覆盖六类方法、不同 payload、开环/闭环、三轮重连、限流/超时/拒绝连接及记录容量边界。
其中超时、响应长度超限、拒绝连接是预期错误用例，以脚本校验结果判断通过，不能要求
所有日志都没有 error。它用于本机 TCP 功能回归，不证明双机或 URMA 通信，也不能把
开启校验/采样的短测当正式性能成绩。

产物在回显的 `RESULTS_PATH`：`console.log` 是执行与断言信息，`test-result.json`
是通过用例列表，`case-*.jsonl`/`case-*.stderr` 是普通场景客户端统计/错误日志，
`server.jsonl`/`server.stderr` 是服务端统计/日志，重连、超时等附加场景有对应前缀。
失败先保留 `console.log` 的最后一段及其指向场景的 `.stderr`，不必上传整个目录。
手工选择方法、负载与 payload 的步骤
见[应用说明](../../thrift/benchmark/transport_lab/README.md)。

可选：构建单进程编解码微基准，不发网络 RPC。先安装可被 CMake 找到的
Google Benchmark 开发包，再用更新后的脚本显式启用该目标：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --lab --benchmarks --configure-only
cmake --build .build-fbthrift-lab/tcp-intro/build --parallel 2 --target ProtocolBench
```

仅在配置成功后执行编译命令。产物为 `tcp-intro/build/bin/ProtocolBench`。
显式 `--target ProtocolBench` 也会自动启用微基准；`--benchmarks` 只启用配置，
不会把它加入 `--lab` 的默认构建目标。一键双机入口和 `build.py --lab` 默认均不构建它。
不传 `--lab` 也不传 `--target` 时，脚本保留默认目标 `thriftcpp2` 和 `ProtocolBench`，
因此该用法仍需要 Google Benchmark。

## 8. 增加 URMA 构建与软件回归

下面按前期 Redis 双机环境使用已采集的 SDK 路径 `/usr/include/ub/umdk/urma`，无需手工填写。另建工作目录并复用 TCP 步骤已准备的四份归档；如果接下来直接进行双机实验，跳到[双机操作指南](../../docs/fbthrift-analysis/16-two-host-workflow.md)，无需重复这份独立教学构建：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/native-intro \
  --dependency-cache .build-fbthrift-lab/tcp-intro/deps --offline \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --lab --urma --urma-include /usr/include/ub/umdk/urma --configure-only
```

上例延续第 4.1 步的 Clang 17；若 TCP 已用其他工具链通过，请同时把两项编译器参数
换成那一对。新 `native-intro` 目录不会继承 `tcp-intro` 的 CMake 缓存，仅复用源码归档。

`--urma` 增加传输 Core、NativeProvider、Folly AsyncTransport 和 Rocket 建链工厂。
构建阶段需要 SDK 头；NativeProvider 运行时才通过 `dlopen` 加载 `liburma.so`。
编译、FakeProvider 和 ABI shim 测试不要求设备，但真实 URMA RPC 需要匹配的两端
SDK/runtime/provider、内核驱动、设备/EID 和网络配置。

一次构建以下完整 **12 个目标**，与一键入口的目标集一致：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/native-intro \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --lab --urma --urma-include /usr/include/ub/umdk/urma --jobs 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
    fbthrift_transport_lab_histogram_test fbthrift_response_factory_test \
    urmalab_core_test urmalab_transport_test urmalab_polling_test \
    urmalab_native_load_test urmalab_process_pool_test urmalab_arena_test \
    fbthrift_urma_prepared_pool_test \
    fbthrift_urma_rocket_shutdown_test
```

应用之外的 10 个程序分别检查直方图、响应分配器、传输状态机、Folly 适配、轮询策略、
Native 加载、进程内存池、大页分配与回退、预备连接池，以及真实 Rocket 的注册内存 EOF/耗尽、请求调试留存和 TCP 半关闭。
直接运行它们，不依赖顶层 CTest 的测试发现：

```bash
for test in fbthrift_transport_lab_histogram_test fbthrift_response_factory_test \
  urmalab_core_test urmalab_transport_test urmalab_polling_test \
  urmalab_native_load_test urmalab_process_pool_test urmalab_arena_test \
  fbthrift_urma_prepared_pool_test fbthrift_urma_rocket_shutdown_test; do
  ".build-fbthrift-lab/native-intro/build/bin/$test" || exit 1
done
```

Native 无参分支检查缺失库等错误；另显式传入随目标构建的 shim，验证 SDK 调用参数：

```bash
.build-fbthrift-lab/native-intro/build/bin/urmalab_native_load_test \
  .build-fbthrift-lab/native-intro/build/lib/liburmalab_native_shim.so
```

shim 不执行设备 DMA。当前顶层 `ctest -N` 可能发现零测试，不以空测试集作为通过。
真正的 URMA 功能、性能及双机分发继续按[第 16 章](../../docs/fbthrift-analysis/16-two-host-workflow.md)执行。
一键入口使用默认 `.build-fbthrift-lab/build`，不会自动使用 `native-intro` 的二进制。

## 9. 保存哪些构建结果

每个工作目录均有 `deps/`、`build/bin/`、`build/lib/` 及以下记录：

| 文件 | 说明 |
| --- | --- |
| `build-manifest.json` | 当前源码身份、固定依赖归档、工具链、SDK 头；prepare/configure 也会写入 |
| `toolchain-check/` | `result.json` 记录所选编译器路径、版本和检查结果；`c.log`、`cxx20.log` 保存编译链接命令和输出。prepare-only 不生成；通过不代表完整目标已构建 |
| `completed-build.json` | 仅成功编译后写入，本次 `--target` 列表及所请求可执行文件哈希 |
| `build/compile_commands.json` | 各源文件实际编译参数 |
| `build/CMakeCache.txt` | 查找出的依赖路径与配置 |

**单目标 build.py 调用会覆盖清单中的目标列表，不会追加。** 正式交给一键入口前，
应由其 build 阶段构建默认目录中的完整 12 目标；不要在该目录最后只构建 `ProtocolBench`。
手工 `cmake --build` 不刷新身份记录，因此上面的分步教学使用独立目录。

脚本不执行系统安装。一键入口核验源码、SDK、目标和二进制哈希后复制到私有
`install/bin`；省略 build 阶段也不跳过核验。静态 RPC 库不等于静态可执行文件，
运行机仍须满足 `ldd` 中的 libc、C++ 标准库及其他动态库要求。
系统开发库未被四个 Git 提交锁定；保存实际包版本和两端预检记录。

## 10. 常见失败如何处理

| 现象 | 处理 |
| --- | --- |
| 部署后或功能测试前报 `Expecting value: line 1 column 1 (char 0)`，`peer-*.json` 以 SSH 提示开头 | 旧版远端执行函数合并了 stdout/stderr；修复后的证据与恢复说明见[双机故障说明](../../docs/fbthrift-analysis/16-two-host-troubleshooting.md#ssh-提示混入-json) |
| `Unowned project directory`，`git status` 仅有 `?? .vscode/` | 旧版目录检查将编辑器配置视作源码变化；无需删除个人配置。详见[双机故障说明](../../docs/fbthrift-analysis/16-two-host-troubleshooting.md#编辑器目录被误当成工程改动) |
| `required tool not found: clang++-19` | 旧版默认编译器在目标机不存在；只有 Clang 17 时按 4.1 显式选成对编译器。已有源码归档可复用 |
| 缺 C++20 头、能力检查编译/链接失败 | 检查 `toolchain-check/` 的首个错误；Clang 和它选择的 libstdc++/libc++ 是两部分。补配套开发包和运行库，不靠修改文件名、强制关闭协程解决 |
| 所选编译器与 CMake 缓存不一致 | 未打算切换时检查误设的 `CC/CXX` 或命令参数；确需切换时使用新工作目录，并通过 `--dependency-cache` 复用归档 |
| 缺 `benchmarkConfig.cmake` | 只构建 TransportLab 时，旧脚本用户按 4.3 复用现有缓存关闭 `THRIFT_BENCHMARKS`；更新脚本后的 `--lab` 默认不要求它。确需 `ProtocolBench` 时再提供 Google Benchmark 开发包或可发现的安装前缀 |
| 最终链接缺少 `io_uring_*` | 库查找被禁用，但头文件检测仍开启实现；按 4.4 同时关闭源码分支与依赖 |
| 多项 `Performing Test ... - Failed` | 通常属于能力探测；查看最终 `CMake Error` 是否导致配置中断，不据此单独判定应用编译失败 |
| 缺归档或 `existing source does not match` | 核对完整固定提交和归档名；为新提交准备新目录，不修改 revision 标记冒充匹配 |
| 配置/编译尝试联网 | 查看是哪项后备依赖；`--offline` 只约束四份源码下载，先补该依赖再离线重试 |
| 编译被杀或链接内存不足 | 检查系统 OOM 记录，降低 `--jobs` / `--parallel`；不是 RPC 池容量问题 |
| 找不到应用/URMA target | 配置保留 `--lab`；URMA 另需 `--urma`。安装 liburma 不会给 TCP-only 二进制增加 URMA 能力 |
| Native 缺符号或 ABI/身份核验失败 | 核对实际 SDK/runtime 和构建清单，修正路径或重建；不能用 shim 通过代替硬件检查 |

继续定位配置错误时，先提供本次完整执行命令、编译器版本和有限日志，无需上传源码包
或整个构建目录。以下只读取第 4.1 步已保存的日志，不再次配置：

```bash
git rev-parse HEAD
uname -m
clang++-17 --version
clang-17 --version
cmake --version
python3 --version
grep -n -m 5 -A 6 -E 'CMake Error|fatal error:|error:|FAILED:|undefined reference|not found|NOTFOUND' \
  .build-fbthrift-lab/tcp-intro/configure.log
tail -n 40 .build-fbthrift-lab/tcp-intro/configure.log
```

使用其他编译器/目录时替换对应命令；没有匹配行时 `grep` 返回 1 不表示构建新增失败。
如果输出指向 `toolchain-check/c.log` 或 `toolchain-check/cxx20.log`，再提供该文件的错误段
以及 `toolchain-check/result.json` 即可。首次缺编译器
不需要收集 UB 设备日志；配置成功后编译失败，则提供首个失败源文件、错误和实际编译
命令，不能用后续 Ninja 汇总的 `build stopped` 代替首错。

构建工具不会自动安装软件包、驱动或修改 Redis。`build.py --urma` 可发现包内参考头，
但双机入口只接受目标实际 SDK；源码包可编译不意味着运行库和设备兼容。
