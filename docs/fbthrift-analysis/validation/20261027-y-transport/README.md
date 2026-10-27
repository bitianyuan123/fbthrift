# 总Part/lease存储与关闭回归验证

正式源码：[Core](../../../../thrift/transport/urmalab/Core.cpp)、
[adapter](../../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。
本目录由父目录`20261027-y-transport.json`列出源文件、命令和证据哈希。

- `core-release-test.log`：5项CTest，另见72场景输出。
- `core-native-asan-ubsan-test.log`：7项CTest，包含Native shim；无真实URMA设备。
- `adapter-asan-ubsan-test.log`：43场景，插桩当前Core/adapter/FakeProvider；静态Folly未插桩，LSAN关闭。
- `StorageBudgetProbe.cpp`及`storage-commands.json`：实际构造C++分配请求；新实现exit0，旧实现因预算上限预期exit1。
  `storage-{current,baseline}.jsonl`保留128/512两种maxWrites结果。旧输入为`baseline-identity.json`中的提交。
  重新编译旧版时必须使用该提交全部urmalab头文件，不能混入新Core布局。
- `baseline-mixed-ring-reproduction.cpp`：新混合压力对旧实现的原始反例，保留临时阶段打印。
  `baseline-mixed-ring-drain-{failure,origin}.log`分别为旧失败和只添加fail行打印后的定位。
- `BulkCloseReproduction.cpp`：独立最小反例；新旧输出为`{current,baseline}-minimal-close.log`。
  该诊断程序始终返回0，正确性按打印状态判断：3=Closed、4=Failed、2=Draining。
  正式CoreTest已有带断言的正常及非法控制消息回归。

源码冻结时的测试通过不等于目标机性能已改善。需要新制品单独验证RSS/HugeTLB与同负载CPU/RTT，
不能把1055-003旧制品的结果算作新总池结果。
