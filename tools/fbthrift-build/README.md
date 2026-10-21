# 从依赖到 TransportLab 应用的构建步骤

本文从源码构建一个可运行的 fbthrift RPC 测试应用。先完成 TCP 构建和本机功能测试，
再按第 8 步增加 URMA。双机地址、CPU/NUMA 分配、负载矩阵和采集步骤见
[第 16 章](../../docs/fbthrift-analysis/16-two-host-workflow.md)，这里不重复一键套件说明。

以下命令从 fbthrift 仓库根目录执行。TCP 工作目录统一为
`.build-fbthrift-lab/tcp-intro`，URMA 使用 `.build-fbthrift-lab/native-intro`。
二者分开，避免同一 CMake 缓存反复切换编译器或传输选项。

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
| 编译工具 | CMake ≥ 3.24、Ninja、C/C++ 编译器与 C++20 标准库；默认 `clang++-19` / `clang-19`，可显式换编译器；部分库检测使用 `pkg-config` |
| Python | 具有 `tarfile.data_filter`，通常为 Python 3.12+ 或带安全回移的版本；准备依赖阶段不要求编译器已安装 |
| Folly/RPC 基础库 | Boost ≥ 1.69 的 context/filesystem/program_options/regex、FastFloat、fmt、gflags、glog、libevent、OpenSSL ≥ 1.1.1、ZLIB、Zstd、xxhash、libsodium；Linux 还使用线程库和 `libatomic` |
| Benchmark 库 | Google Benchmark 的 CMake package；脚本固定 `THRIFT_BENCHMARKS=ON`，即使本轮不构建 `ProtocolBench`，配置阶段也会查找它 |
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

在线流程执行下列命令；已按第 3 步完成配置则跳过：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro \
  --lab --configure-only
```

`--lab` 把 TransportLab 应用加入构建；此时未传 `--urma`，不查找 URMA SDK。
成功后生成 `tcp-intro/build/CMakeCache.txt`、`build.ninja` 和 `compile_commands.json`，
尚未生成可执行应用。配置报缺少编译器或开发库时，应先解决该错误。

默认使用 `-O2 -g1 -DNDEBUG -fno-omit-frame-pointer`；实际参数看
`compile_commands.json`。换工具链时通过 `--compiler` / `--c-compiler` 显式指定，
并使用新的工作目录。默认自动选择已有 lld；`--linker default` 使用默认链接器。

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

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro --lab --jobs 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
    fbthrift_transport_lab_histogram_test fbthrift_response_factory_test
```

这一步编译 `server.cpp`、`client.cpp` 及两个回归测试，链接前面生成的库，
产物在 `tcp-intro/build/bin/`。脚本会再次配置，但已有目标可增量复用；成功后
`completed-build.json` 记录本次完整的四个目标。离线执行时另加 `--offline`。

先运行两个不需要远端机器的回归程序：

```bash
.build-fbthrift-lab/tcp-intro/build/bin/fbthrift_transport_lab_histogram_test
.build-fbthrift-lab/tcp-intro/build/bin/fbthrift_response_factory_test
```

再运行本机 TCP 功能测试；脚本自动启动服务端、发请求、停止服务端并核对统计：

```bash
python3 thrift/benchmark/transport_lab/smoke_test.py \
  --bin-dir .build-fbthrift-lab/tcp-intro/build/bin \
  --artifacts .build-fbthrift-lab/tcp-intro/tcp-smoke
```

产物在 `tcp-smoke/`，包含各场景 JSONL、日志及校验结果。它用于功能回归，
不能把开启校验/采样的短测当正式性能成绩。手工选择方法、负载与 payload 的步骤
见[应用说明](../../thrift/benchmark/transport_lab/README.md)。

可选：构建单进程编解码微基准，不发网络 RPC：

```bash
cmake --build .build-fbthrift-lab/tcp-intro/build --parallel 2 --target ProtocolBench
```

产物为 `tcp-intro/build/bin/ProtocolBench`。一键双机入口默认不构建它；
`build.py` 不指定 `--target` 时却默认构建 `thriftcpp2` 和 `ProtocolBench`，请显式选择目标。

## 8. 增加 URMA 构建与软件回归

另建工作目录并复用 TCP 步骤已准备的四份归档；SDK 路径换成实际安装目录：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/native-intro \
  --dependency-cache .build-fbthrift-lab/tcp-intro/deps --offline \
  --lab --urma --urma-include /path/to/deployed/urma/include --configure-only
```

`--urma` 增加传输 Core、NativeProvider、Folly AsyncTransport 和 Rocket 建链工厂。
构建阶段需要 SDK 头；NativeProvider 运行时才通过 `dlopen` 加载 `liburma.so`。
编译、FakeProvider 和 ABI shim 测试不要求设备，但真实 URMA RPC 需要匹配的两端
SDK/runtime/provider、内核驱动、设备/EID 和网络配置。

一次构建以下完整 **10 个目标**，与一键入口的目标集一致：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/native-intro \
  --lab --urma --urma-include /path/to/deployed/urma/include --jobs 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
    fbthrift_transport_lab_histogram_test fbthrift_response_factory_test \
    urmalab_core_test urmalab_transport_test urmalab_polling_test \
    urmalab_native_load_test urmalab_process_pool_test fbthrift_urma_prepared_pool_test
```

应用之外的 8 个程序分别检查直方图、响应分配器、传输状态机、Folly 适配、轮询策略、
Native 加载、进程内存池和预备连接池。直接运行它们，不依赖顶层 CTest 的测试发现：

```bash
for test in fbthrift_transport_lab_histogram_test fbthrift_response_factory_test \
  urmalab_core_test urmalab_transport_test urmalab_polling_test \
  urmalab_native_load_test urmalab_process_pool_test fbthrift_urma_prepared_pool_test; do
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
| `completed-build.json` | 仅成功编译后写入，本次 `--target` 列表及所请求可执行文件哈希 |
| `build/compile_commands.json` | 各源文件实际编译参数 |
| `build/CMakeCache.txt` | 查找出的依赖路径与配置 |

**单目标 build.py 调用会覆盖清单中的目标列表，不会追加。** 正式交给一键入口前，
应由其 build 阶段构建默认目录中的完整 10 目标；不要在该目录最后只构建 `ProtocolBench`。
手工 `cmake --build` 不刷新身份记录，因此上面的分步教学使用独立目录。

脚本不执行系统安装。一键入口核验源码、SDK、目标和二进制哈希后复制到私有
`install/bin`；省略 build 阶段也不跳过核验。静态 RPC 库不等于静态可执行文件，
运行机仍须满足 `ldd` 中的 libc、C++ 标准库及其他动态库要求。
系统开发库未被四个 Git 提交锁定；保存实际包版本和两端预检记录。

## 10. 常见失败如何处理

| 现象 | 处理 |
| --- | --- |
| 缺编译器或 C++20 头/符号 | 同时检查编译器和标准库；显式选工具链，更换时使用新工作目录 |
| 缺 `benchmarkConfig.cmake` | 提供 Google Benchmark 开发包或可发现的安装前缀；它是当前配置依赖，不能因为没选 `ProtocolBench` 而省略 |
| 缺归档或 `existing source does not match` | 核对完整固定提交和归档名；为新提交准备新目录，不修改 revision 标记冒充匹配 |
| 配置/编译尝试联网 | 查看是哪项后备依赖；`--offline` 只约束四份源码下载，先补该依赖再离线重试 |
| 编译被杀或链接内存不足 | 检查系统 OOM 记录，降低 `--jobs` / `--parallel`；不是 RPC 池容量问题 |
| 找不到应用/URMA target | 配置保留 `--lab`；URMA 另需 `--urma`。安装 liburma 不会给 TCP-only 二进制增加 URMA 能力 |
| Native 缺符号或 ABI/身份核验失败 | 核对实际 SDK/runtime 和构建清单，修正路径或重建；不能用 shim 通过代替硬件检查 |

构建工具不会自动安装软件包、驱动或修改 Redis。`build.py --urma` 可发现包内参考头，
但双机入口只接受目标实际 SDK；源码包可编译不意味着运行库和设备兼容。
