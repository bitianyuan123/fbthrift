# AB：最后一次派发预算实验与AA定版证据

输入：[1325-007](../../../../tmp_log/20261027/1325-007)，373行，184372字节，SHA256
`6789acc16d6130b10adf69cf2c23f023837c2917df4815716f90b5b21ec1945c`。
产物：[20261027-ab-closeout-results.json](../../evidence/20261027-ab-closeout-results.json)。
本目录仅复算已经返回的终端内容；不连接测试机、不启动负载、不变更AA快照。

## 结果与范围

5项既有字节测试经修复的分析器复算有效，未重跑；随后15 control＋2 app完成。control metrics第一页的3项省略由第二页补齐。
control的5臂均为三重复，64B、总在途64、4连接、closed_loop；每端1个IO线程，server配置3个CPU线程，方法分别为CPU/EVB。
warmup 2秒、measure 15秒、drain上限5秒。app单独运行每臂一次，采样概率约1/1000，不能当作第四个control重复。

|control三重复中位|QPS|mean RTT µs|P99桶上界 µs|client CPU µs/RPC|
|---|---:|---:|---:|---:|
|TCP CPU|166909.33|352.271|438.271|2.063371|
|URMA CPU，server预算16|181728.13|309.790|397.311|3.134659|
|TCP EVB|341688.07|173.728|274.431|2.286116|
|URMA EVB，server预算16|269982.33|199.340|311.295|2.669155|
|URMA EVB，server预算1|314264.80|177.134|380.927|2.633855|

TCP EVB repeat0为227042.8 QPS，保留在原三重复内；没有按结果删除异常点。
client预算均为16；URMA使用adaptive/timer、8µs active spin、每turn 1次poll、10µs固定idle timer、共享timer和gather8。
实际每连接HugeTLB映射14MiB，四个连接的summary均完整；进程RSS不能替代HugeTLB内存账。

server预算16→1：QPS +16.402%，mean RTT −11.140%，client CPU/RPC −1.323%，P99 **+22.368%**。
三个配对QPS均提高、mean均降低，P99均恶化22.37%–25.33%。按既定规则，只有`median_p99`失败；最终结果是
`freeze_AA_known_defects`，严格性能目标仍未通过。保持AA已知缺陷版本，预算1不采用，本版不再要求新候选或采集。
新制品与冻结AA的SHA分别记录，不能将新预算16结果改写成AA原始数据；判定也不等于部署回滚已经发生。

## 同样本阶段与系统证据

app server有效有序样本为4369/5195。下列六段在各自server样本内不重叠，可以相加；与client样本和control RTT没有跨机逐请求关联。

|server本地阶段 mean µs|预算16|预算1|
|---|---:|---:|
|read_end → process_begin|1.166|1.181|
|process_begin → reply_ready|0.517|0.519|
|reply_ready → process_end|0.052|0.054|
|process_end → write_begin|0.599|0.595|
|write_begin → write_submitted|56.544|37.947|
|write_submitted → write_end|19.713|29.989|
|read_end → write_end合计|78.591|70.286|

写提交前等待缩短，但提交到完成区间增加。后者包含传输提交、排队、完成及回调安排，不能命名为纯设备或网络时间。
app client样本为3818/4516；独立processor为4368/5194，executor只有1条样本、3个任务，不能拼接成RPC线程交接因果链。
app候选max为6.63396ms，对照0.40205ms；保留事实，不并入control门槛计算。源码修复、机制命中和性能选择是不同结论。

|control系统/机制三重复中位|EVB预算16|EVB预算1|
|---|---:|---:|
|client近似业务窗平均核|0.722983|0.829404|
|client user µs/RPC|2.201919|2.326968|
|client system µs/RPC|0.467236|0.316630|
|client近似业务窗自愿上下文切换|588606|294678|
|client近似业务窗非自愿上下文切换|10|16|
|client近似业务窗minor/major faults|2/0|2/0|
|client sampled RSS MiB|27.3828|27.3281|
|server sampled RSS MiB|43.9727|43.9023|
|client生命周期timer settime|711526|389057|
|server生命周期timer settime|597755|298838|
|server生命周期到期续跑批次|50454|409993|
|server每非空派发的owner数|2.3493|1.0000|

预算1三次server `dispatches == first_owner_dispatches`，client仍观测16；机制确已启用。用户态成本上升抵消部分系统态收益。
吞吐提高后client总CPU负载增加，不能用每RPC成本下降声称总CPU降低。两端adapter复制、pool miss、credit stall及协议/提交异常计数均为0，
每端注册调用4次是生命周期计数；不是对整个RPC零拷贝或全部时间范围无注册的证明。
server只有生命周期CPU、RSS和缺页，没有同client业务窗CPU/RPC；JSON保留null、部分CPU边界和时间偏移。
本轮没有新record/PMU/BPF/线程调度/设备计数，不能将历史热点按本轮CPU换算，也不能归因TCP EVB低值或app长尾到具体内核/设备原因。

## 可复算与校验

在仓库根目录执行：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-ab-results/analyze.py --check
python3 -B docs/fbthrift-analysis/validation/20261027-ab-results/test_analysis.py
```

`analyze.py`只使用Python标准库，按每段`columns`解释数组。每个scope重建`c/r`映射，以`run_id`和臂名连接metrics、CPU及app；
control和app虽然均打印`section=cpu`，仍由各自上下文分开。它独立复算中位数、配对变化、七条固定规则、六段分割，再核对终端最终判定。
实际五臂、两端SHA、合同、内存、预算计数、control/app采样设置、所有已打印页及原件数均检查。
表中各列独立取中位，user/system中位不能相加重建total中位；客户端CPU只按原资源窗归一。

30项测试包含真实日志复算、分页/原件缺项、混淆condition编号、误混app、二进制身份错误、篡改门槛/判定/计数、
实际预算和注册映射不符、app整型sum/count/mean及覆盖错误等反例。`--check`按字节验证保存的JSON，`manifest.json`绑定源码、日志、产物与AA快照哈希。

|源行|证据|
|---|---|
|7–9|5字节原件复算与复用，未重跑|
|31–69|15control metrics，4＋1条件分页|
|71–228|15control CPU/资源与完整性标记|
|234–257|2app新采集、metrics/同服阶段与结束记录|
|259–337|app独立observer人口、阶段及覆盖|
|339–364|app CPU独立段与补充打印结束|
|369|同制品身份、固定门槛、配对结果、失败项和冻结结论|

逐run、逐资源行、逐阶段的行号保留在JSON。终端记录核验不等于本机已取得目标机全部原始JSONL；原始文件路径作为来源索引保存。
