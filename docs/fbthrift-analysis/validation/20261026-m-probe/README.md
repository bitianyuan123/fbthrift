# M轮帮助读取结果与原语执行条件复核

输入为`tmp_log/20261026/1106-004`，43行、24470字节。这里只读取已回传终端和本地源码；没有访问目标或执行SDK负载。

## 已经得到的答案

两端固定`send_lat --help`均完整返回选项帮助，六个原语命令及43章实际使用的19项选项全部advertised。`bond_mode`、`bond_level`、`bw_unit`未advertised，但原18次计划的argv并不包含这些开关；无需补加，也不需要再循环查询help。

两端`send_lat --version`明确输出`unrecognized option '--version'`后打印usage。这是版本查询开关不支持，版本身份保持unknown；不是SDK或设备不支持。旧分类器扫描整段帮助中的error单词，把`err_timeout`说明误归成error；本轮改为只识别Usage之前的诊断，显式unsupported不再阻断完整inventory。真正的loader错误、信号终止、未知失败仍拒绝。新`baseline_cli_features(saved_help)`独立判断六条件CLI，不把帮助声明当成通信通过。

已保存1106结果足以进入首次双端SEND64B基线运行，无需为了新分类重新probe。每次执行前仍核对二进制hash、空闲环境、CPU/NUMA、numactl与端口；第一对运行同时验证实际资源创建与通信，失败保存两端原文并停止后续序列。此处没有已经运行18次的成绩。

## bonding源码与历史依据

参考UMDK当前版本为`adcf6e5c624a633aeff9df423c3458c822a55e28`。`perftest_parameters.c:396–398`给bond参数默认值，`perftest_resources.c:235–249`对bonding设备调用`urma_user_ctl`；不显式传bond开关不代表程序完全不配置context。

新增`--bond_mode/--bond_level`的提交为`573b1c413218f7543f7f34cae769b5b36858d395`。它的父版本`3a844f14a20297120ebbbdafc90199e2d3f49184`已经在同一资源初始化位置设置bonding：mode取`cfg->aggr_mode`，level取`single_path ? PORT : IODIE`。因此缺少较新CLI名称不能推出bonding路径不可用；不擅自把新flag替换成旧`--aggr_mode`等未核对参数。

Redis的`docs/urma/history/documentation-perftest-archive.md`保留旧环境无新bond开关的`send_lat -d bonding_dev_0 -s 2 -I 128 -n 10000 -p 1 --ctp`成功记录，后续context探针沿用相同入口。它支持继续使用原installed工具、设备和CTP路径；旧日志没有当前二进制hash，不证明当前工具同版或当前运行成功。

本轮sysfs上限与候选消息/深度匹配；原语仍保持RC/CTP、EID0、单Jetty、inline0及OL。SEND64B低于参考CTP4096限制；READ/WRITE64KiB和2MiB使用各自256MiB上限，不受SEND65536限制。实际bond模式、物理路径、动态库内容与计时算法版本仍未知。保持目标原始统计表头和数值，不硬套较新源码的BW单位换算或D10分段口径。

## 可复算产物

[analyze.py](analyze.py)从两条probe JSON重建资格判断、具体argv、原始行号及未知项；[test_analysis.py](test_analysis.py)覆盖真实输入与缺选项、loader错误、hash变化、重复端点、sysfs不足/冲突等反例。产物位于[20261026-m-probe.json](../../evidence/20261026-m-probe.json)。

在fbthrift根目录执行以下命令只做本地复算与测试：

```bash
python3 docs/fbthrift-analysis/validation/20261026-m-probe/analyze.py \
  --output docs/fbthrift-analysis/evidence/20261026-m-probe.json
python3 -m unittest discover \
  -s docs/fbthrift-analysis/validation/20261026-m-probe -p 'test_analysis.py' -v
python3 -m unittest discover \
  -s tools/fbthrift-lab/tests -p 'test_urma_baseline_probe.py' -v
```

18次候选argv保存在证据的`baseline.cases/common_endpoint_argv/client_extra_argv`，供有期限、拥有PID、保留stdout/stderr的双端runner使用；本目录没有启动负载的入口。实际运行身份和结果必须另外保存，不把本次eligible状态当作性能成绩。
