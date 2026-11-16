# fbthrift 的独立 URMA 库绑定

通用 C++ Core/native、Folly AsyncTransport、注册 IOBuf、CQ/EventBase 驱动和退役机制已迁到
[独立 urmalib 仓库](https://gitcode.com/m0_55516326/urmalib)。
本目录没有私有传输实现，只保留 `UrmaAsyncTransport.h` 的薄绑定、旧头路径兼容和应用侧测试。

```text
Thrift/Rocket + TransportFactory               [fbthrift]
  -> UrmaAsyncTransport                       [本目录：接口发现、rs 标识]
  -> UrmaLab::folly / FollyTransport           [独立库]
  -> UrmaLab::core / UrmaLab::native           [独立库；C++ ABI3/wire不变]
  -> deployed liburma                         [运行环境]
```

`BufferedTransport` 和 `IOBufFactoryProvider` 属于 Thrift 发现可选能力的接口；其转发代码保留在本仓。
Rocket framing、请求序列化、response factory 的作用域、RPC计数与服务/客户端工厂仍由 fbthrift 管理。
独立库只处理字节、注册内存及其寿命、传输事件，不理解 Thrift 消息。

标准构建使用已安装组件：

```bash
cmake -S . -B build -DTHRIFT_URMA=ON -DURMALIB_PREFIX=/path/to/sdk
```

SDK必须提供 `UrmaLab 0.3.0` 的 `core native folly` 三个组件。`THRIFT_URMA=OFF` 不要求安装SDK。
显式开发模式 `-DURMALIB_SOURCE_DIR=/path/to/urmalib` 可复用当前Folly构建直接编译独立库，
不复制实现；标准交付验收仍应从安装包重新构建。

本地测试覆盖安装库的完整Folly合同、两项Thrift能力发现、Rocket关闭/保留对象、response factory、
实际TCP实验程序等；软件测试不代表UB硬件性能已经验证。
[综合性能](../../../docs/urma/performance.md)的数据对应其明确标识的制品，不能直接作为新安装交付的硬件结果。
详见[打包入口](../../../tools/urma-package/README.md)和[独立库接口](SDK.md)。

架构、配置及使用统一见 [开发文档](../../../docs/urma/README.md)。
