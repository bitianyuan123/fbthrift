# Owner turn / 连续 RX 本地验证

目标制品1130之后的开发修改；软件验证不证明ARM/UB的RPC收益。

复现空poll微基准：

```bash
python3 docs/fbthrift-analysis/validation/20261023-progress-batch/compare.py \
  --baseline 94b8502b46 --output /tmp/progress-batch.json
```

同一个benchmark.cpp通过C++20 requires检测旧/新Core是否有ProgressBatch，旧版连续调用progress，新版按显式scope分组。
另设双方均不建外层scope的独立progress对照。代码、源文件SHA256、旧完整commit、编译命令和每次原始结果均在[raw.json](raw.json)。
GCC14.2、C++20、-O2、-g1、-DNDEBUG、-fno-omit-frame-pointer、-pthread、无LTO；Linux x86_64 CPU0。
每条件4,000,000次progress，预热10,000轮；AB/BA/AB共三对。provider始终返回空CQ，每次调用计数和零完成值校验防止无效执行。
主指标是线程CPU纳秒/调用，同时保存wall纳秒；本机没有隔离其他构建进程、固定CPU频率或模拟真实SDK poll成本。

| 调用方式 / polls每轮 | 旧CPU ns | 新CPU ns | 变化 |
|---|---:|---:|---:|
| 独立progress / 1 | 18.328 | 24.499 | +33.7% |
| 显式外层scope / 1 | 18.512 | 24.920 | +34.6% |
| 显式外层scope / 8 | 18.273 | 17.596 | -3.7% |
| 显式外层scope / 32 | 18.180 | 16.352 | -10.1% |
| 显式外层scope / 64 | 18.091 | 21.166 | +17.0% |

独立API和单poll显式scope增加约6ns；8次/轮改善不足1ns。64次条件后版三轮16.270/21.166/24.572ns波动明显，未删去慢轮。
这些数字是可复现方法的一次本机记录，不应解释成固定收益，也不能用它把目标默认预算8改成32/64。
机制上是owner通知RMW从每progress两次变为每外层轮次两次；生产者Lease::reset的发布/通知原子保持。
目标须复测C1、idle恢复、event、K4及2MiB，并同时核对QPS/尾时延/CPU和每轮实际poll数。

RX合链的局部功能证据：48片按16/16/16三个回调交付；逆序CQ的33片仍保序、每回调不超过16节点；
SEND/WRITE/READ均保持0适配器payload copy，链跨线程释放恢复RX槽。单片立即交付，5片+FIN先交数据再EOF。
这减少读取回调次数，不能推出Lease/元数据/序列化成本也减少16倍。

验证清单见[20261023-owner-rx-optimization.json](../20261023-owner-rx-optimization.json)。
[mutations.json](mutations.json)记录三种错误变体均被新测试击中：删除末次drain、嵌套scope提前arm、取消RX16节点上限。
变体只构建在本地临时目录，从未写入生产源码。初次adapter LSan发现新bulk测试直接closeNow触发预期DMA隔离；
测试清理随后改为双方STOP/QUIESCED完成，没有关闭泄漏检查、没有放宽生产退役条件。最终20场景Release与ASan/UBSan均通过。
Folly库本身未全量sanitizer插桩；未访问测试设备、未修改正在执行的目标采集。
