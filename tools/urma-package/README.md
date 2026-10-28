# 独立 URMA 源码与安装包

同一源码包现在提供两个接口：

| 接口 | 目标与版本 | 应用 |
| --- | --- | --- |
| C stream/对象/事件运行时 | `UrmaLib::transport`，0.1.0 / ABI1，`urmalib.pc` | Redis/hiredis；普通C/C++ RPC或数据库消费者 |
| 原C++ core/native | `UrmaLab::core/native`，0.3.0 / ABI3 | 现有fbthrift AsyncTransport；原wire与算法不改 |

两种协议后端独立，当前不共享context/内存池，不相互线协议兼容。源包不含Redis业务代码、Folly或Thrift绑定。
完整API、寿命、当前能力与限制随[SDK.md](../../thrift/transport/urmalab/SDK.md)交付。

从本仓根目录执行，输出是仓库外的新目录：

```bash
# 只导出源码：无构建、无网络、无设备访问。
python3 tools/urma-package/package.py --output /tmp/urmalib-source-export
# mock C运行时 + 原C++ Core：软件测试、安装、迁移目录、外部消费者。
python3 tools/urma-package/package.py --output /tmp/urmalib-mock-export --build --jobs 2
# native C/C++：匹配部署SDK头；本地测试使用ABI shim，不访问设备。
python3 tools/urma-package/package.py --output /tmp/urmalib-native-export --build --shared \
  --urma-include /path/to/deployed/urma/include \
  --urma-bond-include /path/to/deployed/bond/include --jobs 2
```

`--transport-provider off`保留只导出/构建原C++ SDK的用法；默认auto根据有无`--urma-include`选择native或mock。
`--cxx`指定本机C++20编译器。Redis链接的是C库，不链接C++标准库；完整包构建含原C++SDK，因此需要C++20编译器。
默认静态库，`--shared`验证独立SONAME及消费者NEEDED。native/mock C库名分别是
`liburmalib_transport_native_v1` / `liburmalib_transport_mock_v1`；C++仍为`liburmalab_core_v3/native_v3`。
不提供旧C++ABI别名，旧0.1/0.2 EXACT请求在打包测试中必须被拒绝。

产物为`urmalab-source.tar.gz`、构建时的`urmalab-sdk.tar.gz`、`manifest.json`和检查日志。
测试先从导出源构建，再安装并迁移安装目录，分别构建C、C++和stream消费者；共享模式核验动态依赖。
源码包含C公共头、私有runtime、故障fixture、BSD许可证和来源SHA。应用不需要链接未安装的源码或vendor头。
SDK匹配检查、错误和未执行范围都会保留；打包成功不等于设备功能或性能验收。

在目标架构上用匹配的开发包构建；x86产物不能给ARM执行。本工具不部署、不改系统liburma、不发RPC/Redis负载。
Redis的完整软件/硬件入口见同级Redis仓库`tools/urma/run_urmalib.sh`；
fbthrift外部库接入见[实现与回归](../../docs/fbthrift-analysis/71-installed-library-integration.md)。
