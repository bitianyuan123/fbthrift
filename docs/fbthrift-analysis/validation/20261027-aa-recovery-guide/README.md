# AA.R恢复指南验证

读取[19.AA.R](../../19-performance-diagnostics-workflow.md#aa-analysis-recovery)当前正文，提取包含
`PY_AAR_FINISH`的实际展开脚本，未复制重写其业务判断。[verify.py](verify.py)验证结果为
[13项通过](tests.log)；[result.json](result.json)记录正文、AA.R节、Bash和两段Python的SHA256。

- 两个Bash块通过`bash -n`；两段Python通过AST解析和编译。
- [recover-aa-final.sh](../../../../tools/fbthrift-lab/recover-aa-final.sh)除首部shebang/说明注释外，与指南展开块逐字相等。
- 固定目标根为`/home/bty/fbthrift_diag/urma-aa-final-A45TJUZ4`，不含构建/部署/重跑31或创建新5字节阶段的命令。
- 实际Bash整体在替换外部命令的条件下执行：恢复返回2时退出2，未进入app；返回0才进入后续Python一次。
- 实际`PY_AAR_FINISH`在模拟模块和临时目录中执行：新app仅两指定arm；已完成app只读打印；部分执行、失败、身份不符均拒绝。
- app采集/打印或补充打印返回2时，不调用最终判定；control核验失败时，不启动app；判定返回2保留退出码。
- 流程测试期间已存在的模拟原件字节不变。

复算：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-aa-recovery-guide/verify.py
```

这些是指南语法和分支验证。SSH、git更新、Python工作流入口、采集和判定均在动态流程测试中替换为模拟接口；
没有执行目标负载、重建或部署。恢复工具的真实原件验证与分析器集成测试另行记录，不由本测试冒充。
