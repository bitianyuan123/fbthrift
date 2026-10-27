# W轮传输本地验证原件

对应[审阅与合同](../20261027-w-transport-review.md)和[manifest](../20261027-w-transport.json)。
仅保存日志、命令、源文件哈希和可复跑探针；不包含编译产物或声称目标URMA性能收益。

- `core-commands-results.json`、`core-configs.json`记录生产源码的release和native sanitizer配置及命令；细节日志包括Core 68场景和其他测试的输出。
- `adapter-asan-ubsan-commands.json`为本机已有Folly依赖上的单独重编译；`adapter-asan-ubsan-test.log`为41场景结果。可复用`../20261026-u-dispatch-rx/replay-adapter.py --mode asan-ubsan --output /tmp/new-unique-output`。该脚本只编译Core/adapter/测试，不重建Folly。
- `probe-manifest.json`为指定基点与最终源码的RMW计数对照，记录完整命令、最终源哈希、预期返回码。包装函数只增加线程局部计数，仍执行原atomic exchange。
- `missing-direct-arm-result.json`与`intermediate-missing-direct-arm.patch`保留尚未修复直接`setReadCallback`交付入口时的确定失败。patch相对manifest的基点，只供审阅，不是最终补丁。

计数探针复跑（在仓库根执行，输出目录必须不存在）：

```bash
python3 docs/fbthrift-analysis/validation/20261027-w-transport/replay-release-arm-probe.py \
  --baseline-ref 52ec6c6e6e153bbe214f37b8dde309226955e544 \
  --output /tmp/urma-w-arm-probe-replay
```

需要`clang++-19`、C++20及本仓库，无需Folly或URMA设备。脚本分别运行旧基点release（预期退出2）、
当前release与当前ASan/UBSan（预期退出0）。先核对当前源哈希再声称复现本manifest。

Core/native GCC sanitizer为解决环境已有预加载库早于ASan的问题，将libasan放在LD_PRELOAD首位；
`ASAN_OPTIONS=detect_leaks=1:abort_on_error=1`，`UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1`。
adapter使用Clang sanitizer，`detect_leaks=0`用于既有不确定DMA保留场景，不将其解释为泄漏检查通过。
Folly和系统库未重新插桩。

跨线程测试为并发压力与确定入口反例，不能穷举弱内存执行；未使用TSan，也没有强制在每次producer
CAS完成但归还RMW尚未执行的瞬间暂停。该边界的正确性依赖owner计数仅在acquire收集后减少的合同，
不能用有限轮次测试替代内存模型证明。目标设备与性能验收仍需下一轮数据。
