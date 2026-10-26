# P轮 SEND gather 本地验证

`--urma_send_gather_parts=1`保留原行为；显式2–12合并同一已就绪写操作的连续注册Part，
不增加轮次等待、payload复制或消息往返。默认不增加逐Flight大映射数组；开启时映射冷分配。
Native验证JFS设备上限及Jetty实际值，接收仍为单SGE。

[manifest](manifest.json)记录源文件哈希、用例范围与日志哈希。
Release Core五个目标、Debug Native七个目标、ASAN/UBSAN Native七个目标通过；
Core包含62场景，Folly adapter包含29场景。

- [Release](release-ctest.txt)
- [Native Debug](native-debug-ctest.txt)
- [Native ASAN/UBSAN](native-sanitize-ctest.txt)
- [AsyncTransport](async-transport-test.txt)

fake验证8个7字节Part从8WR变为1WR、单Part即时提交；这不是设备吞吐或RPC性能结论。
还覆盖多Part生命周期、部分提交不确定性、重试、关闭、FIN、反序完成与重入；
shim验证13SGE参数及能力降级拒绝。目标同制品功能、机制命中、QPS/CPU/尾延迟仍待操作员回传。

Native sanitizer执行时显式将libasan放在预加载首位，系统原有预加载库仍保留。
没有测试目标机或改变其运行任务。

## 独立包0.2.0与ABI代号2

[打包清单](sdk-package-manifest.json)来自新目录的离线native shared构建。
源码哈希逐一对照当前仓库，包内七个测试、安装目录迁移后的core/native consumer、
stream consumer及源码嵌入消费者均通过。另从导出包取Core测试源码，作为独立CMake工程，
仅链接迁移后的`UrmaLab::core`共享库；62场景包括SG生命周期全部通过。

- [外部62场景输出](sdk-installed-core-scenarios.txt)
- [外部工程](sdk-installed-core-CMakeLists.txt)
- [旧0.1.0 EXACT请求被拒绝](sdk-legacy-rejected.txt)
- [Core SONAME](sdk-core-elf-dynamic.txt)
- [Native SONAME及core依赖](sdk-native-elf-dynamic.txt)
- [消费者NEEDED依赖](sdk-consumer-elf-dynamic.txt)

`Config`、`WorkRequest`、`Counters`新布局采用包0.2.0，安装库名`*_v2`，SONAME`.so.2`。
包没有旧无版本别名，避免旧消费者静默载入新布局；安装导出目标名字仍为`UrmaLab::core/native`。
`URMALAB_INSTALL=OFF`的源码嵌入也已构建测试，内部库仍名`libfbthrift_urmalab_core.a`，
不改变fbthrift内部链接目标。本轮重验shared包；没有重复static包构建或目标ARM设备验证。
