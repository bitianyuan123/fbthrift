# 开发者使用与构建指南

适用范围：Linux、C++20、Rocket unary RPC；fbthrift运行时代码基点`d375dd87a3`，独立库基点
`ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec`。本分支整理文档和离线工具，不把库化版本的软件回归当作新硬件性能验收。
入口与限制见[文档总览](README.md)，参数见[配置参考](configuration.md)，测试及采样见[测试指南](testing.md)。

## 1. 构建产物和依赖

```text
TransportLab.thrift
  → 本工程thrift编译器 → gen-cpp2类型、编码器、AsyncClient、Processor
  → libfbthrift_transport_lab_idl + libthriftcpp2 + Folly/Fizz/Wangle/mvfst
  → fbthrift_transport_lab_server / fbthrift_transport_lab_client

启用URMA：上述应用 + fbthrift_urma_rpc薄绑定
  → 安装的UrmaLab::folly/native/core → dlopen部署环境liburma → provider/驱动/设备
```

| 依赖 | 用途和准备方式 |
|---|---|
| Linux、CMake≥3.24、Ninja、C++20编译器/标准库 | 编译器必须配对；示例用Clang 17，可改成实际支持C++20的工具链 |
| Python及`tarfile.data_filter` | 准备/打包脚本要求该安全解包接口，通常Python 3.12+或带安全回移版本 |
| Folly / Fizz / Wangle / mvfst | 分别用于基础异步运行时、TLS依赖、连接接入、QUIC依赖；有此链接依赖不表示本负载使用TLS或QUIC |
| Boost≥1.69、FastFloat、fmt、gflags、glog、libevent、OpenSSL≥1.1.1、ZLIB、Zstd、xxhash、libsodium | 安装开发包或提供可被CMake发现的前缀；Boost涉及context/filesystem/program_options/regex |
| Google Benchmark | 仅`ProtocolBench`微基准需要；TransportLab不需要 |
| URMA SDK头、liburma/provider、驱动和设备 | TCP构建不需要；URMA构建头须与部署SDK匹配，运行时另需匹配库/设备 |
| 独立urmalib安装包 | 必须包含C++ `UrmaLab::core/native/folly` 0.3.0；C ABI包不能代替Rocket的C++后端 |

固定源码版本从[依赖锁定目录](../../build/deps/github_hashes)读取：Folly `c517b06a4bfc`、Fizz `7924cf1d5ecd`、
Wangle `16e660e4c1df`、mvfst `473f490101e2`。完整哈希以文件为准。
[build.py](../../tools/fbthrift-build/build.py)关闭LibUring、上游大测试集和Python binding；不因此要求GTest/Cython。
Folly和应用必须使用兼容工具链、标准库及同一接口版本，不能仅因包名相同混用。

## 2. 在线与离线准备

以下命令均从fbthrift仓库根目录执行。构建输出保存在被Git忽略的`.build-fbthrift-lab/`。

```bash
python3 tools/fbthrift-build/build.py \
  --work .build-fbthrift-lab/tcp --prepare-only
```

此步骤只准备四份固定源码和归档；可复用本地同版本归档/同级Git对象，否则联网下载。
配置期间Folly及顶层CMake仍可能下载缺失的基础库，某些ExternalProject还可能在编译期下载。
**`--offline`只禁止准备脚本下载四份固定源码，不是对整个构建进程的网络隔离。**

```bash
# 在线准备机：输出须为尚不存在的文件。
python3 tools/fbthrift-build/bundle.py --work .build-fbthrift-lab/tcp \
  --output /tmp/fbthrift-source.tar.gz
# 离线机：先校验随包.sha256，再解压到新目录；进入解包根目录。
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp \
  --prepare-only --offline --dependency-cache .build-fbthrift-lab/deps
```

源码包不携带编译器、系统开发包、独立urmalib安装包、运行库或驱动。离线目标机还需预装表中依赖，
必要时设置`CMAKE_PREFIX_PATH=/opt/fbthrift-deps`。复制其他机器的CMakeCache不能替代依赖安装。
严格离线验收应在禁止出网的构建环境中执行，缺依赖时补齐后重试，不把一次下载失败当作离线能力证明。

## 3. TCP构建、IDL生成与本机验证

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp \
  --lab --jobs 2 --compiler clang++-17 --c-compiler clang-17 --linker default
ctest --test-dir .build-fbthrift-lab/tcp/build --output-on-failure
```

`--lab`默认构建server/client及测量、采样、响应分配器、TCP缓冲池测试。离线时加`--offline`。
如果先检查配置，可加`--configure-only`；它不会生成可执行文件。`--prepare-only`不要求编译器已安装。
不同编译器、TCP-only和URMA模式用不同工作目录，避免复用不相容缓存。

手工观察分层构建：

```bash
cmake --build .build-fbthrift-lab/tcp/build --parallel 2 --target thriftcpp2 thrift
cmake --build .build-fbthrift-lab/tcp/build --parallel 2 --target fbthrift_transport_lab_idl
cmake --build .build-fbthrift-lab/tcp/build --parallel 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client
```

| 产物 | 位置/含义 |
|---|---|
| `thrift` | `build/bin/thrift`，生成代码的编译器，不是服务端 |
| 生成类型与服务代码 | `build/thrift/benchmark/transport_lab/gen-cpp2/`；不要手工修改 |
| RPC/业务库 | `build/lib/libthriftcpp2.a`、`libfbthrift_transport_lab_idl.a` |
| 应用与测试 | `build/bin/` |
| 构建身份 | 工作目录中的build-manifest/completed-build，记录源码、依赖、SDK头/库和二进制哈希；不是待提交资料 |

IDL生成规则见[CMakeLists.txt](../../thrift/benchmark/transport_lab/CMakeLists.txt)，业务定义见
[TransportLab.thrift](../../thrift/benchmark/transport_lab/TransportLab.thrift)。编译器不生成压测数据文件；
payload由[Common.h](../../thrift/benchmark/transport_lab/Common.h)按长度和序列在运行时产生。
`serialize_*`使用普通binary/string；`echo_*`使用IOBuf字段，两者的编码/共享路径不同。

```bash
FB_SMOKE=$(mktemp -d /tmp/fbthrift-smoke.XXXXXXXX)
python3 -B thrift/benchmark/transport_lab/smoke_test.py \
  --bin-dir .build-fbthrift-lab/tcp/build/bin --artifacts "$FB_SMOKE"
```

smoke脚本负责启动、停止自己创建的进程并检查统计；不用`python -O`禁用断言。
测试输出保留在本地临时目录，不加入分支。

## 4. URMA安装库消费

标准方式：先准备独立库安装目录，再构建应用。安装目录须具有`include/urmalab/`、
版本化core/native/folly库及`UrmaLabConfig.cmake`。

```bash
export URMALIB_PREFIX=/opt/urmalib
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/urma \
  --lab --urma --urmalib-prefix "$URMALIB_PREFIX" \
  --urma-include /usr/include/ub/umdk/urma \
  --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 2
ctest --test-dir .build-fbthrift-lab/urma/build --output-on-failure
```

SDK头路径为示例，须换成部署SDK实际目录。`--lab --urma`默认包括安装的`urma_folly_consumer`、
薄绑定、Prepared池和Rocket关闭测试；完整映射见[测试指南](testing.md)。软件测试以fake/shim验证，不访问UB设备。
应用CMake使用`find_package(UrmaLab 0.3.0 EXACT ... core native folly)`，见[绑定CMake](../../thrift/transport/urmalab/CMakeLists.txt)。

没有独立Folly安装包时，可先用明确的源码开发模式复用应用Folly，再安装SDK：

```bash
# ../urmalib须是独立库源码；建议固定到文首核验版本。
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/sdk-bootstrap \
  --lab --urma --urmalib-prefix '' --urmalib-source ../urmalib \
  --urma-include /usr/include/ub/umdk/urma \
  --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 2 \
  --target fbthrift_urmalab_core fbthrift_urmalab_native urmalab_folly
cmake --install .build-fbthrift-lab/sdk-bootstrap/build/thrift/transport/urmalab/sdk \
  --prefix /opt/urmalib
```

安装前确保前缀可写；完成后用上一个PREFIX方式在新的应用工作目录验证。源码开发模式直接构建外部库，不复制库实现。
Core/native可为共享库；Folly若静态链接，Folly适配组件也应保持静态，防止适配器和应用重复合入全局注册对象。
不得用关闭gflags检查掩盖重复初始化。运行环境通过`ldd`/`readelf -d`确认实际加载路径；不能只核对编译期前缀。

## 5. C/S快速运行

先用同一个URMA-enabled二进制执行TCP，避免比较时混入不同应用构建。
以下地址是文档示例，替换为两端可达的本机地址；端口用于TCP数据或URMA建链。

服务端前台终端：

```bash
FB_BIN="$PWD/.build-fbthrift-lab/urma/build/bin"
"$FB_BIN/fbthrift_transport_lab_server" --transport=tcp \
  --host=192.0.2.10 --port=19390 --io_threads=2 --cpu_threads=2 \
  --max_request_bytes=1048576 --max_response_bytes=1048576 \
  --enable_observer=false --sample_every=0 --profile_every=0 --scheduler_sample_every=0 \
  --duration_ms=120000 --output=/tmp/fbthrift-server.jsonl
```

客户端前台终端：

```bash
FB_BIN="$PWD/.build-fbthrift-lab/urma/build/bin"
"$FB_BIN/fbthrift_transport_lab_client" --transport=tcp \
  --host=192.0.2.10 --port=19390 --io_threads=2 --connections=4 --inflight=64 \
  --method=serialize_cpu --request_bytes=64 --response_bytes=64 \
  --work_iterations=0 --load_model=closed_loop --warmup_ms=2000 --duration_ms=15000 \
  --timeout_ms=5000 --sample_every=0 --verify_payload=1 --output=/tmp/fbthrift-client.jsonl
```

观察server listening/ready后启动client；server达到120秒或收到Ctrl-C/SIGTERM退出，输出最终汇总。
客户端先建4条连接，再预热2秒、测量15秒，最后排空；进程总寿命还含建链/排空/退役。
`verify_payload=1`适用于字节正确性，正式性能对照应双端一致关闭额外逐字节校验并另做功能检查。
服务端示例显式关闭Observer及应用打点；仅设置`sample_every=0`仍会保留默认Observer健康计数。

改为URMA时，两端分别将`--transport=tcp`改为`--transport=urma`、端口改为19391，并各自增加：

```bash
--urma_device=YOUR_LOCAL_DEVICE --urma_eid_index=0 \
--urma_tp_type=0 --urma_bonding=none --urma_library=/path/to/liburma.so \
--urma_transfer_mode=send --urma_strict_zero_copy=1 \
--iobuf_mode=serialize_copy --urma_slot_bytes=131072 \
--urma_poll_mode=adaptive --urma_idle_fallback=timer
```

这是追加参数片段，不是独立命令。device、EID index、runtime路径是各端本地设置；TP与bonding须符合设备环境，
不能照搬示例RTP值。两端传输mode、slot/layout等协商项必须兼容。先从小包单连接验证，再增加C/K；
默认配置不是已测性能最优配置，参见[参数约束及推荐实验点](configuration.md)。
SEND/WRITE/READ替换仅改变传输模式，Rocket及IDL语义不变；C++后端不与独立C后端自动互通。

## 6. 业务代码如何接入

```cpp
// 设计流程；完整错误/取消处理以TransportFactory及示例应用为准。
auto options = prepare_options_on_control_thread(); // setupExecutor、retirement、可选processPool
server.addRoutingHandler(urma_rpc::makeRoutingHandler(server, options));
server.serve();

// 客户端：S1建链完成后接入S2编码工厂；在连接所属EventBase执行。
// 省略命名空间，TransportLabAsyncClient是本工程IDL生成的客户端。
auto clientFuture = urma_rpc::connect(evb, server_address, options).thenValue(
    [] (folly::AsyncTransport::UniquePtr transport) {
      auto* urma = dynamic_cast<urmalab::UrmaAsyncTransport*>(transport.get());
      if (!urma) throw std::runtime_error("unexpected transport type");
      GeneratedAsyncClient::Options clientOptions;
      clientOptions.setIOBufFactory(urma->makeIOBufFactory());
      auto channel = RocketClientChannel::newChannel(std::move(transport));
      return std::make_unique<TransportLabAsyncClient>(
          std::move(channel), std::move(clientOptions));
    });
// 保存Future返回的client，直到在途请求排空；不能只创建channel后丢弃它。
```

实际API见[TransportFactory.h](../../thrift/transport/urma_rpc/TransportFactory.h)、
[服务端](../../thrift/benchmark/transport_lab/server.cpp)、[客户端建链与工厂接线](../../thrift/benchmark/transport_lab/client.cpp#L294)。
`setIOBufFactory`是显式接入点；仅替换transport会留下普通堆编码输出，严格模式可能拒绝。S编号见[修改场景图](change-analysis.md)。
应用保留setup executor和退役服务，直到全部EventBase、连接和外部IOBuf引用完成退役；不要在IO线程join控制线程。
业务IDL通常无需改变；普通string编码仍写字节，反序列化仍可能分配对象。外部IOBuf不能因被包装就自动获得注册属性。
严格模式支持范围及所修改的响应/metadata分配点见[修改分析](change-analysis.md)。

## 7. 故障与维护

| 现象 | 检查顺序 |
|---|---|
| 缺CMake包/编译器 | 先查开发包、实际工具链和首个配置错误；不要从最后一行Ninja失败猜原因 |
| 配置试图联网 | 找出未安装的后备依赖；`--offline`不阻止CMake自己的网络访问 |
| 启动时报重复gflag | 检查Folly是否静态合入两个ELF，核对UrmaLab::folly构建类型 |
| URMA建链失败 | 两端SDK/runtime、device/EID、TP/bonding、控制TCP连通性、布局与模式、资源预算 |
| 严格零拷贝拒绝 | 查看具体输入/metadata/异常路径是否未走注册工厂；不要静默关闭strict掩盖缺口 |
| 池耗尽 | 分别检查TX、RX窗口、写描述符、Prepared、退役隔离容量，不按每请求临时注册补救 |
| record解码慢 | 保留原perf.data与匹配ELF，先用summary/no-inline有界解码；无需重跑RPC |

只提交源码、测试、当前文档和综合性能数据。新采集保存在仓库外或忽略目录；禁止把新日志重新加入本分支。
候选上游提交仍需拆分公共接口/仪表/实验工具并核对上游接口政策；本分支不代表已通过上游或新硬件验收。
