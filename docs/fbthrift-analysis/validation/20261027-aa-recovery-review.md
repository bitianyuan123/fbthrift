# AA嵌套校验修复与原实验续接独立审阅

2026-10-27。范围：`analyze_run()`要求展开、原派发预算实验的修复/续接工具、原件保留与重复执行限制。
本审阅不执行目标机负载，不新增候选，不改变已固定的性能选择门槛。

## 1. 原因与现场证据边界

`run.py`在运行完成后的特征校验使用`expand(plan['urma_requirements'], variables)`，会递归处理字典。
旧`analyze_run()`只格式化最外层字符串，新增的
`shared_timer_dispatch_limit_by_role.server/client`仍是`{server_shared_timer_dispatch_limit}`和
`{client_shared_timer_dispatch_limit}`模板，离线分析会将要求本身判为无效。
修复统一复用`run.expand`，仍检查实际预算，不能把预算错误、缺失或真实业务失败改成成功。

附件证明：31标准功能门禁通过；五臂字节验证已执行至0004，runner返回路径到达离线保存校验；
0003的EVB/16、0004的EVB/1在已打印尾部均completed；0001的离线分析被拒绝。
15control的原件和分析均0，状态blocked，后续两组app未启动。
这不是候选性能失败。源码根因可以确定，但**现场五项是否全部有效，必须由修复后的原件复算确认**，
不能仅凭本地复现或另两项completed升级。

## 2. 允许继续的范围

只允许补完同一个既定实验中尚未执行的15control＋2app；31标准功能与5字节原件永不重跑、永不修改。
旧分析和失败索引保留原字节；新离线结果独立生成，经原件、合同、特征和SHA验证全部有效后才可更新派生分析及索引。
任何真实数据错误、已有control执行痕迹或原件hash变化均应停止，保留AA，不覆盖/删除已存在结果。

## 3. 最终检查记录

最终版本未发现阻断恢复的代码问题。独立运行以下命令，20项通过（6项递归展开、14项原件恢复），没有启动RPC：

```bash
PYTHONPATH=tools/fbthrift-lab:tools/fbthrift-lab/tests \
  python3 -B -m unittest test_nested_requirements test_dispatch_recovery
```

核对结果：

- 新分析由真实`analyze.py`读取原run/JSONL生成，五项均须通过原件、合同、二进制SHA、参数及实际特征验证。除`status`和`urma_feature_validation`外，各run的分析字段必须与旧分析相同。
- 恢复前保存原索引、原分析的精确字节，记录原结果树及计划SHA；新分析、修复索引也单独存档。只有验证通过才替换派生文件。原31功能门禁和5字节结果不改写、不重跑。
- 私有复用入口只接受这个已验证恢复清单；15control的结果、日志、分析或返回码只要已有一项执行痕迹，就拒绝继续。部分执行/失败后再次调用不会重复采样。完成态只读核验、打印。
- 修复后的待执行control条目必须与存档完全相同；完成态仍约束计划及结果路径等静态字段。门禁、对照引用及其原件继续校验。
- 默认只复算，不启动负载；必须显式`--execute-pending`才执行原15control。两组app由既定外层流程衔接，本恢复工具不新增app实验。
- `--inspect-records`输出原run状态及旧/新分析的具体错误；省略时给出指定run的只读展开命令，无匹配或不可读返回2。它不以文件存在替代内容有效性。

审阅期间发现的三处实现问题已关闭：派生JSON写入时新增时间戳导致SHA不一致，改为精确字节原子替换；待执行control条目可被重定向，改为与存档全字段比对；测试样本内存模式与真实case不一致，修正测试输入并保留生产校验。对应负例已通过。恢复提交在两份派生文件替换中途被中断时会停止，保留两套存档供诊断，不自动重复负载。

现场五项尚未由本审阅直接读取，不能据此宣布现场恢复成功或候选性能改善。恢复失败应登记为分析/证据验证失败；仅在真实原件证明业务或特征错误时登记该错误，不能自动归因为预算1性能差。固定性能门槛、AA已知缺陷版本及其历史原件均未改变。

## 4. 审阅版本指纹

路径相对于仓库根目录；SHA256用于固定本次审阅文件，不把当前源码等同于目标机已部署制品。

|文件|SHA256|
|---|---|
|`tools/fbthrift-lab/analyze.py`|`7a6086f78c7178bfaac0687aad39128a432755464bd34562431580ce54f799c9`|
|`tools/fbthrift-lab/convergence_workflow.py`|`a102b05c54aa6dc3a9696f1657f74a0a6b65212deb81f4d90a2a7c98f62c020d`|
|`tools/fbthrift-lab/dispatch_recovery.py`|`a3dcc688e2c3bb30e19b071c388ff22c4dd0cb26d284a7585ec7f905b210e907`|
|`tools/fbthrift-lab/tests/test_nested_requirements.py`|`3e04b6988d61c15479e6a65de312f5e29a1fd2c48b4f83cc4f15095861850bd1`|
|`tools/fbthrift-lab/tests/test_dispatch_recovery.py`|`0736a2f735a9abeb61f27681084d3d3a96ab2ef56917228943fb12fba541dab0`|
|`tools/fbthrift-lab/recover-aa-final.sh`|`85055d94219b076351360bfba1e2db7bf55b5a26924763637517fd8a327313a9`|

外层launcher的13项动态mock及语法验证由另一审阅者完成；这里记录其指纹以明确衔接版本，不重复声称本审阅执行了目标机流程。
