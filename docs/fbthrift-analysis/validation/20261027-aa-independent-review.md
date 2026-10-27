# AA最后候选判定与报告独立审阅

2026-10-27。审阅范围：`closeout_decision.py`、相应测试、`stage_evidence.py`实际输出协议、
保存原件校验链、报告61及固定AA快照。没有执行目标机负载，没有修改生产代码或报告正文。

## 1. 报告数字、版本与基线范围

独立从AA JSON核对报告61的四条件三重复中位、URMA/TCP相对差、RSS、业务窗缺页，以及共享timer批次计数：

- CPU方法QPS+8.308582%、RTT−11.526684%、client CPU/RPC+57.550844%；EVB为−22.809861%、+17.758679%、+19.389007%。
- 四个可比URMA端点的采样峰值RSS中位下降约256MiB；注册arena仍14MiB/连接，未缩减容量。
- EVB server每批owner数分别2.461807、2.354411、2.420753；首owner后的额外派发926631、877604、912922。
  报告将其用作候选能命中的证据，没有直接换算CPU或微秒。
- AA二进制SHA、旧Y/Z制品、采集时checkout分别叙述；旧Z时延未冒充AA重新采集。
- `frozen_with_known_defects`与严格性能验收未通过分别记录；固定AA可交付，不覆盖旧证据。
  C1、大包、连接扩展、SDK波动没有伪装成当前候选全矩阵通过。

未发现需要改正文的数值或范围错误。

## 2. 最后候选决策链

`verify_control()`经`validated_reference()`核对计划、实际run.json、分析总体、有效合同和两端SHA；
标准31功能原件hash保持，候选特有字节验证覆盖与control一致。五臂三重复、CPU/EVB、传输、
C64/K4/64B、client16/server16或1，以及实际内存一致性均被核验。

`window_values()`的QPS分母为client业务窗success/elapsed，CPU为同一近似业务窗user＋system除success；
时延来自cohort统计，报告没有把它当server同窗CPU或严格相同吞吐成本。
配对按repeat index构造，不按排序后的指标值重新配对。

判定与61章一致：中位QPS≥+5%、平均RTT≤−5%、client CPU≤+3%、P99≤+5%；
三对QPS均增加、RTT均减少；两对及以上max达到2倍时拒绝。门槛并非统计显著性检验。
control不通过不能由app提升结论，缺app也不能推荐候选；任何候选结论均保留严格验收未通过。

## 3. 独立发现与处理

初版`verify_app()`使用的`server_local_stages`、`process_split`和`write_split`路径符合实际analyzer协议，
六项选择也确为非重叠同请求阶段。但最初只检查`valid`标签和count，未自行核对阶段算术；
测试fixture给两个子段及父段都写1000ns，子段和2000ns与父段1000ns不符仍可推荐候选。

已通知实现代理在冻结前补齐：fixture改用真实`server_stage_sample`输入经过`stage_evidence.server_summary()`，
核对分段coverage、sum/count/mean、两子段合父以及六段合`read_end_to_write_end`；增加篡改负例。
本项是保存证据一致性缺口，不改变候选、目标采集范围或预先固定的性能门槛。

修正已复核：`six_server_stages()`核验实际coverage/raw/count、每段sum/count/mean、两个子段合父、父段与base一致，
以及六段合`read_end_to_write_end`。fixture改为真实timestamp records经过`analyze.application_profiles()`，
新增标签valid但数值/覆盖不一致的负例；合法零时长分段仍可通过。

独立执行25项closeout测试全部通过。此外，直接把历史Z真实终端复算中的两个server_local对象送入新校验函数：
TCP5529样本、六段和46.31378929281968µs；URMA4187样本、六段和79.47594482923334µs，
与历史各段值逐项相等。此检查验证真实已保存analyzer协议兼容，不只验证新fixture。

中文stderr现在明确区分“规则未通过”与“证据不完整”；后者只给安全只读`--inspect`命令。
工具没有替换部署、回滚二进制或执行采集的副作用。

**最终审阅结论：发现的分段算术缺口已修复，未留阻断项。** 本结论只针对保存证据决策及报告一致性，
不证明新派发候选已在目标硬件获益。

执行记录：

```bash
PYTHONPATH=tools/fbthrift-lab python3 -B -m unittest discover \
  -s tools/fbthrift-lab/tests -p test_closeout_decision.py
# Ran25tests; OK
```

复核时文件指纹：

| 文件 | SHA256 |
|---|---|

| `tools/fbthrift-lab/closeout_decision.py` | `ebe0f8e3c947f2c4dffca2ecaa22cf468ea2bb5aa04c5a0d3065a0ba8fdbe6cf` |
| `tools/fbthrift-lab/tests/test_closeout_decision.py` | `b607d85fa549922ee052ceca442a461140d91f5c05335c5933f74e85aa6e2098` |
| `tools/fbthrift-lab/stage_evidence.py` | `ea0fd6024982c8083f92bb07290c9e071ed45fae97773ec5a4b3568d1fdb4aa7` |
| `docs/fbthrift-analysis/61-20261027-aa-baseline-closeout.md` | `6fb5f29cfe249ed4864444f6b0db7ba2b960baae6e99792377986fd61b9057f6` |
| `docs/fbthrift-analysis/evidence/20261027-aa-results.json` | `55ce42517d43183a5bb4b9d9cb004e197fc21c548c71b898c92c1cb91efa1a90` |
| `docs/fbthrift-analysis/baselines/fbthrift-urma-rpc-v1-known-defects.json` | `b67935f6abe377f6c97321d4dc2608936efd8148f6a2f3eace76dce578d0dc29` |
