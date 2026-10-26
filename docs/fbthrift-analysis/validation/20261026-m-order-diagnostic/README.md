# 1250 SDK order诊断复算

输入为[1250-006](../../../../tmp_log/20261026/1250-006)，产物为
[证据JSON](../../evidence/20261026-m-order-diagnostic.json)。脚本仅解析已有终端，不访问测试机。

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-m-order-diagnostic/analyze.py --check
python3 -B -m unittest discover -s docs/fbthrift-analysis/validation/20261026-m-order-diagnostic -p 'test_*.py'
```

两端默认order的RC/CTP SEND64、inline128完成10000次；client工具表的平均值1.89µs、
P99为2.03µs、最大值9.77µs。只增加`--order_type 3`（每对独立控制端口）后，双端bind退出255。
第三步inline0和显式队列配置未运行。不能把成功点当成三次重复基线、RPC RTT或默认order等于OL的证明。

两端journal均包含`ret=-1, errno=1, cmd=49, kdrv_err=0`及UDMA `bind_jetty_ex`错误。
本地参考源码中49是`URMA_CMD_BIND_JETTY_EX`；`kdrv_err`是errno是否等于专用值的布尔检查，
0不表示内核成功。EPERM不能直接解释为用户权限不足，目标SDK源码身份、内核具体拒绝分支仍未知。
journal限制为本次PID和时间窗口内最后40条候选记录，保留记录不等于完整内核轨迹。

下一份SDK基线应显式标记`tool-default`合同：原18项仅去掉`--order_type 3`，保留inline0、
原队列与提交配置。第一对本身验证此前未测的default+inline0组合，失败即停止其余17项；
不能静默混入原explicit-OL结果。RPC的`NativeProvider`继续明确使用OL；独立RPC验收已记录于
1200运行时证据，本次1250复算不要求重跑RPC，也不额外认证1200的执行结果。

`manifest.json`记录输入、复算脚本及证据哈希和本地测试命令。回归检查order隔离、制品身份、
样本数、ioctl错误和未执行条件，缺失或改变证据不会继续输出原结论。
