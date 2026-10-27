# AB最终版本交付校验

[final.json](../../baselines/fbthrift-urma-rpc-v1-final.json)完成本版选型：保留不可变的
[AA带已知缺陷快照](../../baselines/fbthrift-urma-rpc-v1-known-defects.json)，`release_status=complete`，
`strict_performance_accepted=false`，剩余候选和必须采集均为0。旧AA快照没有改写；其中原有
`finite_optional_promotion.status`只表示当时状态，当前结论由独立的final文件记录。

最终日志[1325-007](../../../../tmp_log/20261027/1325-007)第369行包含完整判定。
server预算1的QPS中位数提高16.40%、各次平均RTT的中位数降低11.14%、client CPU/RPC中位数降低1.32%；
P99桶上界从311.295µs升至380.927µs，增加22.37%，超过预定5%上限。
因此候选拒绝；app的写等待改善不能替代control护栏，不新增实验。

选中AA的server SHA为`353e4575…`、client SHA为`05486757…`；两端备份路径和完整SHA引用
[前次原始终端](../20261027-aa-recovery/terminal.txt)第60、64行，31功能新制品身份在第66行。
最终实验实际使用的server `a81ac922…`、client `47bfa860…`仍作为“最后观察到的安装制品”单独保留。
本次没有执行回滚，也没有证明当前源码等于AA二进制的构建源码；交付选择不等于部署操作。

可选的本地只读核验：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-ab-delivery/check.py --check
```

[check.py](check.py)独立重算15条control的固定决策，与日志中另一组分页metrics逐条交叉核对；
核对双端预算与计数命中、两个app摘要、完整结束标记、两端SHA、备份事件、原快照及其证据链哈希。
`--check`与默认行为相同，不写原件，不访问SSH或设备，不运行目标负载。终端之外的远端
run.json、ELF、当前备份文件无法在本地重新读取；这里校验的是已打印的观察及仓库证据，不冒充新的目标检查。

[10项回归](test_check.py)通过，覆盖真实最终记录、原件字节不变、严格验收/回滚/剩余工作伪声明、
误选新制品、决策或行号篡改、P99护栏与机制反例、分页metric不一致、源哈希变化及缺文件退出2。

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-ab-delivery/test_check.py -q
```

该测试是交付清单和本地证据检查，不新增本版交付前置，也不证明已知性能缺陷已经消失。
