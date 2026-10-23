# G轮分析与本地工程验证

[清单](validation.json)记录本地验证、源文件SHA256、三个证据文件的重新生成比对及指南检查。
输入是仓库中的`tmp_log/20261023/1500-015`；本轮没有连接目标机、部署或执行目标负载。

从仓库根目录生成证据到新位置，不覆盖原打印：

```bash
python3 -B docs/fbthrift-analysis/validation/20261023-g-followup/reproduce_retirement.py --output /tmp/g-retirement-review.json
python3 -B docs/fbthrift-analysis/validation/20261023-g-followup/reproduce_timer.py --output /tmp/g-timer-review.json
python3 -B docs/fbthrift-analysis/validation/20261023-g-record/analyze.py --output /tmp/g-record-review.json
```

三份生成结果与已提交evidence按JSON结构逐字段相同。原日志哈希与行号保留在证据中；timer分析只读取G.3，record分析对齐F.2与G.2，避免混用制品、负载和采样窗。

| 验证 | 结果与范围 |
|---|---|
| 退役工具及终态验收 | 22项通过，含缺终态、超时、残留资源、错误、身份/时间不一致与只读打印 |
| idle cap与报告 | 75项通过，见[源文件及命令](../20261023-idle-cap.json)；本次核对最终文件哈希一致 |
| record对齐 | 4项通过，含权重/符号变异拒绝；见[说明](../20261023-g-record/README.md) |
| C++退役等待 | 17场景优化构建及ASAN/UBSAN通过；完整URMA客户端/服务端增量构建通过，见[清单](client-retirement.json) |
| MetadataPool修改 | Release及ASAN/UBSAN各20个适配器场景通过；复用依赖库，intentional quarantine不做泄漏否决，见[清单](metadata-empty-reset.json) |
| 默认TCP | 两轮18439请求成功、没有新增等待记录；此项发生在metadata空reset修改前，不代表组合版本TCP重测 |
| 指南与报告 | 38个bash块、6个Python heredoc语法通过；1005本地链接、41图及浏览器检查通过 |

最终组合构建输出保存为[build日志](final-combined-build.log)，终态合同测试输出见[测试日志](final-contract-tests.log)。
子清单中的`/tmp/…`是当时本地构建路径；可持久核对的源哈希、命令、结果已写入本目录。

新client末尾观察、资源判定和10µs idle cap候选尚无目标结果。既有G轮设备数据使用`a759218cbf`；不以本地测试推导URMA吞吐收益或新增终态验收成功。
