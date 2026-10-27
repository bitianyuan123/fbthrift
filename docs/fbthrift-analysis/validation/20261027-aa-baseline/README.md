# AA已知缺陷基线快照校验

冻结产物：[fbthrift-urma-rpc-v1-known-defects.json](../../baselines/fbthrift-urma-rpc-v1-known-defects.json)。
来源：[AA证据](../../evidence/20261027-aa-results.json)，SHA256固定为
`55ce42517d43183a5bb4b9d9cb004e197fc21c548c71b898c92c1cb91efa1a90`。

用户允许在明确剩余缺陷的情况下建立第一版基线。本快照冻结AA已测制品和C64/K4/SEND64的CPU/EVB三重复对照，
状态为`frozen_with_known_defects`，`strict_performance_accepted=false`。
它不表示原来“没有显著URMA附加瓶颈”的标准已经达到。

内容包括两端可执行文件SHA、31功能原件身份、4新增字节验证、12control、完整资源合同、性能表、
生命周期RSS、已知吞吐/CPU差距及未覆盖范围。Z阶段数据只链接到旧SHA证据，不伪装成AA重新测得的时延。
server checkout只是采集时工作树信息，不称为可执行文件的已核实构建提交。

从仓库根目录只读校验：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-aa-baseline/check.py --check
python3 -B docs/fbthrift-analysis/validation/20261027-aa-baseline/test_check.py
```

12项测试涵盖源checksum、制品SHA、指标、范围、旧阶段误升级、缺陷删除和严格验收误升级。
校验通过只表示快照与固定证据一致，不会发起目标负载，也不会改变性能验收状态。

最后一个可选候选是server共享timer的owner派发预算16→1、client仍16。候选的目标验证和数值门槛由本轮操作指南固定；
快照不预设收益，只允许一次有限的保留/回退决定。失败或无结论时保留AA；成功时建立另一个版本的快照，
不得改写AA中的SHA、测量值、缺陷及来源。当前默认版本指针可独立维护。
