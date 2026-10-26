# UrmaLab core/native SDK 0.1.0

Linux、C++20、CMake 3.24+。这是从 fbthrift 工程提取的传输组件，保留
`apache::thrift::urmalab` 命名空间以兼容现有代码；core/native 没有 Thrift、Folly 或 Redis 链接依赖。
当前交付是 C++ 接口原型，要求匹配编译器/标准库 ABI；不承诺跨版本二进制兼容、C ABI 或与 Redis 线上协议互通。

2026-10-26：`Config::callbackBatchWrites`当前默认false；显式true可开启。在一次已poll CQ前缀触发的同步完成/接收回调内，
`write`先排入有序队列，回调范围结束立即pump；独立write、递归progress和peer FIN前需要的flush仍即时推进。
不等待批满、不跨owner yield；首响应可能等待同批后续回调，使用false可做同制品对照。
`Counters::callbackBatchedWrites`记录被合并即时pump的写次数，不能代替实际WR/post。
1200 RPC对照未命中该范围，默认已恢复false；初次84c交付曾默认true。
初次增加字段时Config/Counters内存布局改变，安装库与C++消费者必须同时重新编译，0.1.0不提供跨提交ABI保证。

## 离线构建与安装

源包不下载依赖。core 只需 C++20 标准库、Linux 用户态接口和 Threads；native 构建另需目标 SDK 的 URMA 头文件。
SDK vendor 代码和 liburma 不包含在包内；native 运行时通过 `dlopen` 加载部署环境的 liburma。

```bash
cmake -S urmalab-source -B build -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DURMALAB_NATIVE=OFF -DURMALAB_FOLLY=OFF -DCMAKE_INSTALL_PREFIX=/opt/urmalab
cmake --build build --parallel 4
ctest --test-dir build --output-on-failure
cmake --install build
```

native 增加 `-DURMALAB_NATIVE=ON -DURMA_INCLUDE_DIR=/path/to/deployed-sdk/include`。
默认静态库；`-DBUILD_SHARED_LIBS=ON` 可构建共享库。构建过程的 tests 使用 fake/shim，不访问 UB 设备。
实际应用需单独校验 runtime/provider/设备/权限和 ABI；`SOURCE.json`、打包器生成的 `BUILD.json` 记录身份。

## 消费者只依赖安装目录

```cmake
find_package(UrmaLab 0.1.0 EXACT CONFIG REQUIRED COMPONENTS core native)
target_link_libraries(my_app PRIVATE UrmaLab::native) # 传递依赖 core、Threads 和 dl
```

core-only 应用只请求 `core` 并链接 `UrmaLab::core`。配置消费者时传 `CMAKE_PREFIX_PATH=/opt/urmalab`。
头文件采用 `#include <urmalab/Core.h>`，可参照 `examples/consumer`；该例验证池寿命和链接，不是网络 benchmark。
消费者不需要 SDK 头文件、原 fbthrift 源码目录或 Folly。

## 应用接入责任

1. 冷启动：配置 pool/domain，准备注册内存和 native context，预留连接和退休容量。
2. 控制面：异步交换两端 `Endpoint`，调用 `connect`；身份认证、地址解析和连接路由由应用提供。
3. 事件循环：一个 owner 驱动 `Core::progress`，映射 CQ/release/async fd、timer、yield；event 使用 poll-arm-poll。
4. 输出内存：从注册池借 lease，编码最终输出，`Core::write` 后不再修改源；拒绝路径也消费 lease。
5. 接收内存：在回调中移动/持有 RX lease；最后引用释放后才归还窗口，跨线程 release 按既有发布协议处理。
6. 关闭：区分业务 timeout、协议 quiescence、provider retire、最后引用析构；不确定 DMA 保持隔离，不能切 TCP 重放。

`Provider` 是设备接口；`Core` 是有序字节流及 SEND/WRITE_IMM/READ 协议；`PollingPolicy` 决定调度动作；
`ProcessMemoryPool`/`NativeProcessPool` 管理进程资源。进程池不等于共享 CQ，也不代表跨权限域隔离。
注册不使普通堆 buffer 自动零拷贝，应用仍须接入编码输出分配与 RX 最后引用。

当前源包不含 `UrmaAsyncTransport`、Rocket `TransportFactory`、Thrift IDL/编译器或 liburma vendor 二进制。
Folly/Thrift adapter 在原工程内验证，仍依赖 Thrift 的 BufferedTransport 与 IOBufFactoryProvider；不能把它当通用 Folly 库。
Redis 是 C 的 ConnectionType/ae 接口，后续接本 SDK 需要 C ABI wrapper 和协议迁移，不是直接链接现有 Redis 传输句柄。

## 产物与验收范围

- `include/urmalab/`：core/pool/policy 与可选 native 头。
- `lib*/liburmalab_core.{a,so}`、可选 `liburmalab_native.{a,so}`。
- `lib*/cmake/UrmaLab/`：可迁移安装目录的 CMake package/targets。
- `share/urmalab/`：本文、Apache-2.0 license、外部消费者例子。
- 源码归档、制品归档及 SHA256/构建配置；并非独立仓库发布或稳定 ABI 版本。

本地软件测试和安装目录迁移验收不能证明目标设备性能、错误完成、故障恢复和持续短连接资源稳定性。
