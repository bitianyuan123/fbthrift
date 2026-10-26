# 1403 N.1 定点 record：采集完成，终端结果未打印

输入：[1403-007](../../../../tmp_log/20261026/1403-007)。输出：
[结构化证据](../../evidence/20261026-n-profile-status.json)。本目录只复算 N.1；SDK N.0 单独分析。

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-n-profile-status/analyze.py --check
python3 -B -m unittest discover -s docs/fbthrift-analysis/validation/20261026-n-profile-status -p 'test_*.py' -v
```

两个 TCP 64KiB/C4/K1 采样分别关闭、开启请求编码池，均报告 completed。
四端解码均 valid，每端约 1 秒；采样数依次为 server/client 905/604、890/636。
两次 server 各 13 个 TID、client 各 6 个 TID 的 self/children 覆盖校验通过。
这只证明保存的解码结果通过覆盖校验；符号与栈质量仍明确记录为 not_assessed。

终端的 baseline 读取器没有选择 profiling plan，返回 0 条运行和两项选择错误；
profile 读取器的 64KiB 页装不下第一个完整 run，也返回 0 条运行。采集与解码已完成，
应修复读取器并只读打印现存结果，不重跑负载或解码。需要返回业务窗口指标、CPU/缺页与池计数、
两端身份与合同、self/children 热点及选定线程。打印之前不能声称已经定位 TCP 系统态热点。

脚本保留源哈希、JSON 行号及逐行哈希、两次参数、采样/线程覆盖、解码步骤状态与时间、
传输字节和终端结束记录。整轮 wall time 未给出；各阶段时间之和不是整轮耗时。
测试同时检查失败解码、缺失线程覆盖、失败运行及损坏 JSON 不会被判为完整。
