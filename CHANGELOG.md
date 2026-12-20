# cppgraph 变更记录

## 0.6.0

相对 v0.5.3，提取版本从 15 升至 23。

- 新增引用、声明、类型定义、类型层次、按需 AST 和 CodeDiff 变更影响查询。MCP 支持工作区根目录与按请求选择工程。
- 移除 `full` 模式和变量数据流查询。使用 `references` 查找引用位置。因目标推断准确率不足，移除 `callable_flow`，使用 `unresolved --category indirect` 检查间接调用点。注册记录不能证明实际调用。
- 压缩索引存储，批量读取变更符号。完整行范围见 `changed_line_ranges`，`changed_lines` 最多展示 256 行。MCP 输出预算不足时保留结构化 JSON 和不完整 TU 数量。
- 收紧工具链告警判定，修复诊断过滤后的隐藏计数。项目解析成功率允许存在工具链告警。

### 升级

安装后重启 MCP 客户端，用 `cppgraph version` 核对版本。旧提取版本无法直接查询，使用原构建配置执行 `cppgraph index` 重建。命名目标需重新指定 `--target`、`--compile-db` 及原筛选、编码和可信驱动参数。已有提取版本 23 的开发索引可以继续增量更新。
