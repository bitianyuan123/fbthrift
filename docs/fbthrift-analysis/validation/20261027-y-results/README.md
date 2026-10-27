# 1055-003 同制品 dispatch 对照与 C256 诊断复算

输入 `tmp_log/20261027/1055-003`：593 行、254465 字节。仅读取终端原件、X轮证据及固定 Git 源码；不访问测试机、不运行负载、不修改旧结果。输出 `evidence/20261027-y-results.json`。

从仓库根目录执行：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-y-results/analyze.py --check
python3 -B docs/fbthrift-analysis/validation/20261027-y-results/test_analysis.py
```

26项测试覆盖制品连续性、阶段/分页、四臂交错顺序、固定资源、CPU/EVB变化边界、六段同请求分区、采样和record分母。负例拒绝错标method、将children列伪装成self、修改self样本总数。`manifest.json`记录输入/辅助脚本/产物指纹，不包含主报告或指南。

## 已完成与身份

- C256 app 2对、C256 record 2对、C64 dispatch字节验证4对、control12对，共20对。三阶段均capture completed/reporting complete；未重新执行31标准功能。
- control业务12条和CPU页均闭合；record两页游标1→null；app三个补印部分闭合。app仅打印前4线程，主动省略36条，不代表全线程表。
- benchmark双端SHA与X相同：server `68037ade…`、client `40dfffbb…`，原构建源码为`a8cb9677`。本轮captured server checkout clean `9f041b9ec`；工具checkout更新不代表重新构建benchmark。client源码checkout未打印。
- 两条ELF保存记录的SHA与测量制品一致；文件仍留在测试机，本地未读取原始ELF。
- C64四臂只改变`serialize_cpu/serialize_evb`及标签；64B、K4、池预算、绑核、线程和轮询配置不变。所有URMA实际每连接14MiB HugeTLB arena；copy/pool miss/credit stall/协议和写入错误均为0。

## C64 三重复 control

| 方法 | 传输 | QPS中位 | RTT均值 µs | P99桶上界 µs | client CPU/RPC µs |
|---|---|---:|---:|---:|---:|
|CPU|TCP|167991.33|349.815|442.367|2.04524|
|CPU|URMA|181388.33|308.859|401.407|3.16013|
|EVB|TCP|334111.13|176.507|299.007|2.23703|
|EVB|URMA|252460.20|212.319|307.199|2.72385|

CPU→EVB：TCP吞吐+98.89%、RTT−49.54%；URMA吞吐+39.18%、RTT−31.26%、client CPU/RPC−13.81%。EVB下URMA比TCP吞吐低24.44%、RTT高20.29%、client CPU/RPC高21.76%。三次配对吞吐差−24.44/−24.87/−24.54%，范围分离；该差距稳定。

本轮CPU方法与X同制品同资源结果重复范围重叠。CPU→EVB是dispatch整体净效应，包含worker交接、IO竞争和批量变化，不能将所有改善归为纯队列等待。EVB app/record尚未采集；C256 CPU方法栈不能直接解释C64 EVB差距。

URMA CPU→EVB的client生命周期timer settime计数1236642→859568，但poll6219195→6659614；WR/post1.5546→1.4998。工作量与窗口不同，不能把原始计数下降直接视为每RPC下降。server RSS中位TCP108.80→25.75MiB、URMA385.59→301.43MiB；两者资源池未变，需与公共worker路径分配/保留机制结合解释。

## C256 app 和 record

同请求六段（TCP/URMA，µs）：2.9565/2.9298、1.0761/1.2841、275.1998/345.9306、0.7010/0.6811、177.2540/186.5352、10.0646/61.7048；总和467.2520/599.0655，样本3765/3456，采样无丢弃。executor等待0.879/0.738µs，明显小于回复交接和写阶段。六段是服务端本地墙钟时间，不与客户端RTT做减法；提交后段也不是纯网络/DMA时间。

record四端共29841样本：TCP server/client11744/3351，URMA10555/4191。self/children表和线程库存校验通过，reported lost samples均0；有限top行之外的全self按DSO/字面组汇总仍完整。libc/vDSO地址尚未全部解析，四端未解析self约21.82%–29.23%；不能将匿名vDSO地址自动命名clock。

URMA client self：timerfd字面5.46%、urmalab8.58%、kernel21.78%（TCP8.69%）、SDK DSO2.40%。server公共RequestContext字面约11.63%、ThrottledLifoSem7.37%、CPUThreadPool3.25%；字面组可能重叠，children为inclusive，均不能直接相加。样本权重不是同窗CPU/RPC或设备耗时，SDK DSO self也不等于完整SDK路径成本。

性能基线仍未验收。当前已完成EVB吞吐/时延对照；剩余优先缺口是EVB路径的定点app/record、可比较的双端同窗CPU、写提交/完成边界，以及已有大内存元数据预算问题。无需重复当前完整的20对日志。
