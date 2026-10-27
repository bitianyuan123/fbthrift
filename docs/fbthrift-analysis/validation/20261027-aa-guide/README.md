# 19.AA 一键指南验证

运行：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-aa-guide/verify.py
```

15项测试通过；[测试日志](tests.log)、[结构化结果](result.json)。
测试从当前19.AA提取实际Bash和三个Python heredoc，不使用手写副本替代正文。

覆盖：

- Bash语法、Python AST和内嵌备份代码AST；
- 本地临时文件执行实际备份代码，检查SHA、可执行权限、已备份后安装版本变化、
  错误SHA及中断复制不覆盖；
- 外层备份通过mock检查两端角色、路径及SSH shell引用，不连接SSH；
- 完成阶段只打印；缺失阶段按dispatch-limit→app顺序执行；
- 中断/失败/身份不匹配、打印缺页或功能门禁异常不启动下一阶段；
- 构建日志检查发生在重定向之前，既有functional目录不再次构建。

工作流模拟只替代功能门禁、runner、补印与最终判定接口；不伪造真实目标性能。
实际5字节＋15control计划及2app选择由`test_dispatch_limit`验证，标准31项门禁沿用工程校验。
本目录没有执行构建、SSH或目标RPC。

静态审阅未发现阻断问题。报告61的批次命中计数及“生命周期计数而非CPU时间”边界
与源码/1235一致；旧Z阶段数据没有伪装为AA新制品时延拆解。
