# 独立 URMA 库的打包入口

实现位于独立仓库 [urmalib](https://gitcode.com/m0_55516326/urmalib)，本目录只转发到该库的 `tools/package.py`，不再打包 fbthrift 私有运行时。
默认库路径是 fbthrift 的同级 `urmalib`；也可用 `--source /path/to/urmalib` 明确指定。

```bash
python3 tools/urma-package/package.py --source ../urmalib --output /tmp/urma-source
python3 tools/urma-package/package.py --source ../urmalib --output /tmp/urma-mock \
  --build --jobs 1
python3 tools/urma-package/package.py --source ../urmalib --output /tmp/urma-native \
  --build --shared --jobs 1 --urma-include /path/to/urma/include \
  --urma-bond-include /path/to/bond/include
```

C运行时导出 `UrmaLib::transport`（0.2.0/ABI1）；C++ core/native 导出
`UrmaLab::core/native`（0.3.0/ABI3）。两种既有wire协议保持独立。
添加 `--folly-prefix /path/to/installed-folly` 可构建和安装 `UrmaLab::folly`；
Folly版本须具有本库使用的 `IOBufFactory`、PMR IOBuf与AsyncTransport接口，并与应用工具链一致。
独立库没有Thrift、Rocket或RESP业务依赖。fbthrift保留两项Thrift接口发现绑定及Rocket协议标识。

fbthrift安装库接入：`-DTHRIFT_URMA=ON -DURMALIB_PREFIX=/path/to/sdk`。
显式开发构建：`-DURMALIB_SOURCE_DIR=/path/to/urmalib`；它从独立库直接构建，不复制实现。
若复用fbthrift的源Folly依赖，开发构建可安装独立SDK子目录，再用PREFIX模式完成安装消费者验证。
共享模式由库的 `URMALAB_SHARED` 控制，不必改变整个fbthrift/Folly的构建类型。

`--output`要求新目录；输出记录源码hash、Git提交（未提交初始仓为null）、编译器、测试和迁移安装目录的消费者结果。
所有测试为本地软件测试，native使用ABI shim，不代表UB设备或硬件性能验证。

完整应用构建见 [开发者指南](../../docs/urma/developer-guide.md)，组件边界与未覆盖能力见 [传输设计](../../docs/urma/transport-design.md)。输出目录位于仓库外，不提交打包验证记录。
