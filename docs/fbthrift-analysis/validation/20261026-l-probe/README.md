# L轮perftest探针兼容修正验证

2026-10-26；没有访问目标机或执行URMA负载。版本、设备能力来自已回传的终端；fallback尚未在目标执行。

- [manifest.json](manifest.json)：25项测试结果、源码SHA256、四种允许的只读argv。
- [unit-tests.txt](unit-tests.txt)：命令列表与选项帮助分离、固定fallback、错误/信号/超时边界及原有身份/sysfs测试。
- [recorded-output-regression.json](recorded-output-regression.json)：1030-002两端顶层输出重新分类为`command_list`，全部选项保持`unknown`。旧探针未保存help原文；用version中的命令拒绝文本替换选项名后，所得全文SHA256与日志中help哈希逐字节一致。
- [source-audit.json](source-audit.json)：本地UMDK源码版本、文件SHA256和关键控制流原文。

## 固定fallback为什么不会进入参考源码的负载路径

UMDK `adcf6e5c624a633aeff9df423c3458c822a55e28` 的`perftest_parse_args`首先以`+hV`解析顶层开关。`send_lat --help`或`send_lat --version`会在`send_lat`处结束第一段解析，之后从`optind=2`解析命令选项。本版第二段`long_options`没有help/version，默认分支打印usage并返回-1。`main`收到非零直接进入`clean_cfg`，在`establish_connection`和`create_ctx`之前退出。因此这里明确允许的两个命令形状不会在参考源码建立连接或注册内存。

目标工具的顶层行为已经与本版不同，不能凭本地源码声称目标同版。为兼容旧的命令在前解析方式，探针仅在完整输出明确显示`Input command invalid with argv[1]: --help/--version`及命令列表时，分别追加一次固定`send_lat --help`或`send_lat --version`。没有可配置负载子命令、设备参数或不带帮助选项的调用。正常最多两个帮助进程，兼容分支最多四个；每个仍有5秒/64KiB限制。

`Options:`节及真实选项定义缺失时，命令列表不能证明任何选项不受支持。子命令version若仍输出帮助，版本保持未知、inventory不伪通过；`readout_summary`分别给出选项帮助是否取得和版本身份是否取得，`device_communication=not_tested`。帮助兼容性不等于设备可用性。

## 给43章的修订依据

1030-002两端perftest同SHA256，sysfs均报告JFS SGE13、remote SGE31、JFR SGE4；现有perftest同一个`--sge_num`同时用于TX/RX/remote并检查这三项，因此SG候选应为1/2/4，不能运行8再把拒绝当性能结果。这里的共同上限4不等于TX gather只能4；后续若将TX多源和RX连续缓冲分开，仍需按独立合同验证JFS的13上限。

固定2KiB SG SEND仍使用`-l16 -r16 -Q16`，同时改变两端TX/RX描述符，不能独立归因TX。sysfs的`max_msg_size=65536`不是CTP SEND许可：参考源码和生产NativeProvider另限制CTP SEND≤4096。当前64B基线和2KiB SG未触及该限制。READ/WRITE的sysfs上限分别为268435456B，64KiB/2MiB候选不应误套SEND的65536B上限。队列深度候选在已打印sysfs范围内，真实context/SDK接受情况仍未验证。

本目录仅提供复审依据；下一步先补探针输出及指定RPC缺项，不启动SDK负载。
