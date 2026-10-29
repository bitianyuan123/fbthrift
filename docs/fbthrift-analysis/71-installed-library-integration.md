# Redis 与 fbthrift 消费独立 URMA 库

当前通用机制已迁入独立仓库，Folly驱动与预备资源也已下沉；现状与构建请读[72独立机制](72-independent-mechanisms.md)。本章保留此前C运行时接入的设计与证据。

当前工程已将Redis的通用C传输移入独立源码/安装包，并让Redis服务端、hiredis和工具链接安装库。fbthrift可以选择安装后的原Core/native，保留原AsyncTransport、IOBuf、EventBase和RPC算法。

这是新的库化工程验证，不重开已完成的带已知缺陷性能版本。新制品的真实设备行为和性能仍需测试，旧AA选择和缺陷记录不变。

## 1. 开发视图和职责

![应用绑定与安装库](diagrams/installed-library-integration.svg)

[流程图源码](diagrams/installed-library-integration.mmd)

C库内部的`compat/redis_runtime`保存原wire1–6、credit、SEND/WRITE/READ、对象池、RX worker、完成退役与PROF；它不解析命令或链接Redis。旧C++Core保持UBL1v3和原进程池。两套协议实现仍各有资源所有者，不假称已经共用context、任意allocator注册或跨后端对象池。

| 视图 | 库化后的情况 |
| --- | --- |
| 逻辑 | C消费者表达字节/source/target；C++消费者表达Core操作/Lease；应用仍解释业务结果 |
| 开发 | 源码归档同时含C/C++SDK；公开头和CMake/pkg-config表达依赖，provider内部头不向C应用安装 |
| 进程 | 原Redis owner/RX worker和原fbthrift EventBase模型均保留；没有新增库化转发线程 |
| 物理 | 部署增加独立SDK安装前缀；liburma/provider不替换；每连接仍只有原选定数据协议 |
| 场景 | 建链、流收发、注册源、最终目标、关闭：按各自原wire和寿命处理，安装层不增加交互 |

C的跨连接对象source和最终READ target可以供新RPC适配使用；现有fbthrift没有被改成C复制路径。C的新能力不代表原Core已获得任意外部对象接口。API及能力表以[随包SDK.md](../../thrift/transport/urmalab/SDK.md)为准，原32/68/70章保留目标设计和推导，不再用其“未实现公共C ABI”描述当前状态。

## 2. fbthrift具体修改

| 文件/位置 | 修改与原因 | 成本和验收 |
| --- | --- | --- |
| `urmalab/CMakeLists.txt` | `URMALAB_EXTERNAL_CORE_PREFIX`导入安装包；core/native设为全局可见目标供RPC兄弟目录使用 | 选择安装包时不再编译第二份Core/native；要求0.3.0 EXACT和匹配工具链 |
| `UrmaAsyncTransport.h/.cpp`、`TransportFactory.h` | 使用`<urmalab/...>`公开头路径 | 只改变依赖；生命周期、派发和数据路径不改 |
| benchmark `TransportConfig.h`、`ResponseFactoryTest.cpp` | 从安装包使用池接口 | benchmark与产品选择同一库，不混入仓库中的另一份头 |
| Core/AsyncTransport测试 | 使用公开头；内部syscall包装测试仅在独立SDK构建执行 | 安装库回归真实绑定；白盒机制测试仍覆盖原算法 |
| 顶层CMake | URMA测试可独立注册到根CTest | 无需开启全部上游GTest才能执行传输/Rocket回归 |

主流程保持：

```cpp
// 真实函数职责的简化描述；库化未插入新的copy或调度点。
urma_rpc::connect(evb, address, options); // 客户端
// 服务端预先注册 urma_rpc::makeRoutingHandler(server, options)。
UrmaAsyncTransport::writeChain(...);  // 原IOBuf所有权与write callback
Core::write(...);                    // 原注册lease、批次、信用和完成
// 原EventBase处理通知/轮询 -> 原ReadCallback -> Rocket/serializer。
```

该段为职责伪代码，方法签名以源码为准；`Core.cpp`、`NativeProvider.cpp`、`ProcessMemoryPool.cpp`的收发算法在本次没有改变。C消费者的对象引用和最终目标另有独立测试，不拿纯流回显代替生命周期验证。

## 3. 从安装包构建完整fbthrift

先用[打包入口](../../tools/urma-package/README.md)在本机得到native C++安装前缀。完整fbthrift沿用已有依赖和构建目录：

```bash
cmake -S . -B /path/to/fbthrift-build \
  -DTHRIFT_URMA=ON -DTHRIFT_TRANSPORT_LAB=ON \
  -DURMALAB_EXTERNAL_CORE_PREFIX=/path/to/urmalab-sdk \
  -DURMALIB_TRANSPORT=OFF -DURMALAB_TESTS=ON -DBUILD_TESTING=ON
cmake --build /path/to/fbthrift-build --parallel 2 --target \
  urmalab_transport_test fbthrift_urma_prepared_pool_test \
  fbthrift_urma_rocket_shutdown_test fbthrift_response_factory_test \
  fbthrift_transport_lab_server fbthrift_transport_lab_client
ctest --test-dir /path/to/fbthrift-build --output-on-failure --no-tests=error \
  -R '^(urmalab_transport_test|fbthrift_urma_prepared_pool_test|fbthrift_urma_rocket_shutdown_test|fbthrift_response_factory)$'
```

`URMALIB_TRANSPORT=OFF`仅防止完整RPC工程重复构建不使用的C运行时；不会删除安装包内的C接口。原不传external prefix的源码内Core/native构建仍支持。现有Folly/Thrift依赖要求不变；不会因SDK独立而自动生成应用绑定。

## 4. 验证证据和限制

本地验证结果固定在[库化验证记录](validation/urmalib-integration.json)。覆盖导出源、独立安装与迁移目录、C/C++消费者、native ABI shim、实际AsyncTransport、Rocket回复寿命、serializer和真实TCP进程集成；未连接真实UB环境。硬件性能不从这些软件测试推断。

软件回归必须确认：关闭不提前释放仍被Rocket持有的输入；prepared池生命周期正确；IOBuf输出仍走原注册路径；native缺失时明确报错而不切换mock。已有硬件缺陷与未测范围继续见[当前交付状态](CURRENT_STATE.md)，本次不宣称这些问题消失。

Redis真实环境执行同级仓库的一键脚本，对照旧版重建与新安装库制品，分开跑正式性能/PROF/stat/record，并输出版本、后端、wire与源码哈希。单机和双机验收分开；源码位置或安装路径不同不能替代功能和性能判断。
