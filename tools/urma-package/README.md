# 独立 core/native 交付

当前包0.3.0、C++ ABI代号3。安装库名带`_v3`，共享库SONAME后缀`.so.3`；
导出目标仍为`UrmaLab::core/native`。不提供旧无版本库名，消费者必须用本版本头重编。
Core对象布局改变，旧0.2.0不能只替换库。打包检查旧`0.1.0 EXACT`与`0.2.0 EXACT`请求均被拒绝；共享构建另用`readelf`核验SONAME与消费者NEEDED依赖。

[边界与接口](../../thrift/transport/urmalab/SDK.md)。从仓库根执行，输出必须是仓库外的新目录：

```bash
# 源码快照，无网络/构建/目标机访问。
python3 tools/urma-package/package.py --output /tmp/urmalab-source-export
# core 编译、状态机测试、安装、迁移安装目录、外部消费者验证、打包。
python3 tools/urma-package/package.py --output /tmp/urmalab-core-package --build
# native 增加SDK头；ABI shim测试仍不访问设备。
python3 tools/urma-package/package.py --output /tmp/urmalab-native-package --build \
  --urma-include /path/to/deployed-sdk/include --cxx clang++-17 --jobs 4
```

`--shared` 构建共享库；默认静态库。操作前台串行，任一步失败停止并保留日志及 failed manifest；不会部署或运行实际RPC。
产物为 `urmalab-source.tar.gz`、构建时的 `urmalab-sdk.tar.gz`、`manifest.json` 和检查日志。
配置默认本机编译，x86制品不能交给ARM机器运行；在目标架构的构建环境用匹配SDK头和工具链构建。
无需下载Folly、构建Thrift编译器或生成IDL。SDK头只在native构建时使用，消费者不需要SDK头；运行时liburma仍由设备环境提供。
当前没有稳定C ABI和自动应用适配；应用必须提供事件循环、控制面/认证、连接、缓冲区寿命和回压。
