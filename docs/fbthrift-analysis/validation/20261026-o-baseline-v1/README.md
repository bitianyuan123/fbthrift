# RPC v1 基线归档验证

[baseline_v1.py](../../../../tools/fbthrift-lab/baseline_v1.py)只读取仓库内的历史终端记录，
产出[fbthrift-urma-rpc-v1.json](../../baselines/fbthrift-urma-rpc-v1.json)。不连接测试机，
不启动负载、采样或解码，也不更新正在运行的工程。

```bash
cd /root/redis_dev/fbthrift
python3 tools/fbthrift-lab/baseline_v1.py --check
python3 -m unittest discover -s tools/fbthrift-lab/tests -p test_baseline_v1.py -v
```

不传参数等价于`--check`，只核对已保存文件；`--write`在全部证据通过校验后重新生成本地文件。
输出仅有一个JSON状态行，包含文件SHA256、16条件、48次运行和`new_target_runs=0`。

生成器固定1030原始记录、1040完整重印、两份L复算证据、K证据与N SDK证据的SHA256。
它先调用既有L分析器复算，确认1040与1030的45次已知记录完全一致，仅补齐原来漏印的3次；
再校验16条件×3次、端点制品身份、业务/线程/轮询/放置合同、测量层、窗口、返回状态、
错误计数和传输计数覆盖。每个条件保存完整参数、实际页型、三次run ID、逐次指标和中位/最小/最大值；
每次运行保存窗口边界、CPU窗口偏移和传输计数。TCP对照仅从这一批的相同业务负载匹配。

这里的通过条件是证据完整、合同一致和功能状态有效，没有设置QPS或收益门槛；
URMA慢于TCP的条件和尾延迟均保留。19项测试覆盖原件/归档篡改、漏项、重复、混入record、
应用采样、采集周期改变、轮询参数改变、身份不一致、业务错误、汇总矛盾和计数覆盖缺失。

该文件是已测制品的首版RPC参考，不是最新软件版本的验收：L运行二进制与K相同，
L的server checkout为26f85d7，不能仅凭checkout证明编译版本。M的84c制品不能自动继承这48次结果。
K的31项功能概览和shared timer对照作为独立附件；K与L的timer合同不同，不合并统计。
N SDK默认order的18次记录也独立列出，SEND64吞吐波动尚未解释；Core双机基准尚未交付。
这些缺口不改写已取得的RPC参考，也不被解释为已完成原语/Core全分层基线。

数值与范围属于观察结果，不是置信区间或生产性能保证。客户端CPU为近似业务资源窗；
传输计数含预热/排空；本文不把这些量相加成完整RTT，也不把池容量当作进程RSS。
