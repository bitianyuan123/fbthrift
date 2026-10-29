# 独立库接口

通用实现和安装接口已迁入独立仓库 [urmalib](https://gitcode.com/m0_55516326/urmalib)。
请阅读独立库 `SDK.md`；本目录只保留 Thrift/Rocket 接口绑定及兼容头，不包含私有运行时。

生产构建通过 `-DURMALIB_PREFIX=/path/to/install` 使用安装的 `UrmaLab::core/native/folly`。
显式开发模式可设置 `-DURMALIB_SOURCE_DIR=/path/to/urmalib`，复用同一 Folly 构建依赖；此模式不复制实现。
`UrmaAsyncTransport.h` 仅桥接 `BufferedTransport`、`IOBufFactoryProvider` 与 Rocket 的 `rs` 标识。
