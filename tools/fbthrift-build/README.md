# 构建与双机入口

完整操作说明见 [开发者指南](../../docs/urma/developer-guide.md)，运行参数见 [配置参考](../../docs/urma/configuration.md)，一键双机步骤见 [测试指南](../../docs/urma/testing.md)。本页只说明工具职责，避免维护另一套命令和默认值。

| 工具 | 输入 → 输出 |
|---|---|
| `build.py` | 仓库依赖 pins、工具链、安装的 UrmaLab → compiler、thriftcpp2、生成的 IDL、选定测试/benchmark 与构建身份 |
| `bundle.py` | 当前源码、已准备的依赖压缩包、可选 SDK 头 → 可校验的源码归档；不包含系统依赖和 URMA runtime |
| `run-server1.sh` | 显式双机地址/CPU/NUMA/设备/SDK 参数 → 预检、构建、部署、测试、分析 |
| `layout.py` | checkout 或解包目录 → 统一源码路径、输入清单、内容哈希 |
| `urmalib.py` | 安装库或显式源码开发目录 → 库身份与部署清单 |

```bash
python3 tools/fbthrift-build/build.py --help
python3 tools/fbthrift-build/bundle.py --help
bash tools/fbthrift-build/run-server1.sh --help
python3 -B -m unittest discover -s tools/fbthrift-build -p '*_test.py'
```

`--offline` 限制依赖准备阶段下载，不能单独保证 CMake 不下载其他缺失依赖；完整离线准备见开发者指南。安装库消费为正常路径，`URMALIB_SOURCE_DIR` 仅用于显式开发。

源码归档排除历史日志、旧分析目录、构建/安装产物与临时报告。新结果写到新输出目录；不要把一次测试的实际机器参数固化为通用使用步骤。
