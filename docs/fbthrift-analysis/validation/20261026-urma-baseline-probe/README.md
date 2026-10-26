# URMA baseline probe 本地验证

2026-10-26；只读探针测试，没有连接目标机、运行URMA负载、加载驱动或创建context。

- [manifest.json](manifest.json)：执行参数、退出码与源码SHA256。
- [unit-tests.txt](unit-tests.txt)：19项测试通过，覆盖仅允许顶层help/version、非零帮助退出、已识别/未定义/未知版本内容、信号与loader错误、未知/截断帮助、选项精确匹配、子进程时间与输出上限、二进制身份和sysfs缺失/省略。
- [local-inventory.json](local-inventory.json)：本机未安装urma_perftest，返回binary_unavailable、退出2；这是预期读取结果，不是硬件测试。

文档bash块仅通过bash -n，不执行其中的双端性能命令。探针的advertised表示工具帮助声明；真实设备/SDK是否接受候选配置，仍需目标探针核对后的资源创建和测试确认。版本undefined表示已识别工具未提供版本，仍无版本身份；recognized字符串也不证明与参考源码相同。
