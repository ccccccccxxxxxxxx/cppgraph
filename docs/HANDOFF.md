# 新会话从这里开始

**交接基线为 cppgraph 0.5.0，提取器版本 12。** 最近一次功能任务已完成，未安排自动继续的开发任务。先看用户当前请求，再决定需要阅读的文件。

## 恢复现场

在仓库根目录执行以下只读检查，遵循 [AGENTS.md](../AGENTS.md) 中的 CodeGraph 规则。

```powershell
git status -sb
git diff --stat
git diff --cached --stat
git ls-files --others --exclude-standard
git log -1 --oneline
python -m cppgraph version
python -m cppgraph help index --cn
```

若 Windows 的 `python` 只是应用执行别名且无法启动，参考 [解释器检查](DEVELOPMENT.md)。

0.5.0 的源码、测试和交接文档一同提交在 `feat/dataflow` 分支，前一提交 `37af892` 对应 0.2.1。用 `git log -1 --oneline -- docs/HANDOFF.md` 检查交接记录的最近更新。切换模型时继续打开同一工作区。换机前用 `git status -sb` 核对本地分支与上游的差异，另查未跟踪文件，不要假定远程已同步。

## 当前能力与最近验证

- 工程范围为 C/C++，Python 3.11+，libclang、SQLite、CLI 和 stdio MCP。主要目标是可靠地向 AI 提供定位、调用、依赖、数据流及改动影响证据。禁止为外部评测工程设置特殊规则。
- 新 CLI 索引默认 standard，变量数据流用 full。基础图、可调用对象证据和完整数据流分层。已实现流式解析、断点恢复、进度、日志、双语帮助与命名目标。旧的 `--dataflow` 只是历史草案。
- 0.5.0 增加目标隔离、显式 GCC 探测、原生虚方法重写关系、GCC 模板体解析与调用证据分页优化。老库下次 index 会因提取器版本变化触发重建。测试旧库请先备份，避免覆盖比较基线。
- 上次功能回归为 **166 passed，44.79 秒**。独立环境离线安装 Windows x64 单文件 wheel 后验证了中文帮助、命名目标、3 个 TU 的解析和虚方法调用者。安装包位于本机 `dist/cppgraph-0.5.0-py3-none-win_amd64.whl`，dist 被 Git 忽略。该制品早于本次文档整理。
- 本轮性能数据覆盖旧 OpenCV 数据库副本的查询与汇总，未全量重建 0.5.0 的 OpenCV 或 fmt。小样例的调用准确率不能外推。首次汇总与删除 TU 曾变慢，详情见 [基准](BENCHMARKS.md)。

## 按任务选入口

| 想做什么 | 先读 | 接着核对 |
|---|---|---|
| 理解模块和写库顺序 | [架构](ARCHITECTURE.md) | [索引调度](../cppgraph/indexer.py)、[存储](../cppgraph/store.py) |
| 查为什么这样设计 | [设计决策](DECISIONS.md) | 文中的测试及替代方案边界 |
| 修改代码、测试或打包 | [开发指南](DEVELOPMENT.md) | [项目元数据](../pyproject.toml) |
| 复测性能或调用准确性 | [基准](BENCHMARKS.md) | [多目标验证](BUILD-TARGETS.md)、[查询验证](QUERY-RELIABILITY.md) |
| 讨论接下来做什么 | [路线图](ROADMAP.md) | 每项的复现条件与验收标准 |
| 使用工具或排障 | [安装教程](TUTORIAL.md)、[命令手册](USAGE.md) | `python -m cppgraph help <命令> --cn` |

## 下次更新此页

替换已经过时的快照，长期原则留在 AGENTS.md，性能明细放到基准或独立报告。需要跨会话继续任务时，可以直接填写下面几行。

```text
目标与用户约束
当前分支、HEAD、版本、未提交及未跟踪内容
已完成的改动与涉及模块
已执行的命令、结果、跳过项和制品位置
未解决的问题、复现步骤与限制
下一步可执行动作及验收条件
```
