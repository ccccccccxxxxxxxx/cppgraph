# cppgraph 变更记录

## 未发布

- MCP `inputSchema` 适配 DeepSeek Harness PTC 的 JSON Schema 子集：移除其中的 `minimum`/`maximum`，把范围写进参数描述，使工具参数不再整体退化成 `unknown`。必填项、类型与 `enum` 保持不变。
- `callers`/`callees` 按调用点报告：显示全量 symbol 与 call-site 计数，每个 caller/callee 默认预览前 3 个调用点，超出时提示剩余数量和完整下钻命令；新增 `--site-limit`、`--caller`、`--callee`。修正 `edges_by_id` 主键缺少 `col` 导致同一行多次调用被合并；extraction 版本 24→25，旧索引需重建。
- 工具链诊断识别补充同名宏展开证据（例如 CMSIS `__DMB` → `__dmb`）；ARM/GCC 内建相关的 24 个伪项目错误恢复为 toolchain 告警，STM32F407_LED 恢复 26 success、0 partial。提取版本 24。
- MCP `cppgraph_change_impact` 声明 `outputSchema` 并返回 `structuredContent`（content[].text 保留同 JSON）；`cppgraph_status` MCP 默认 `detail=summary`，不再显示数据库路径与编译输入；`cppgraph_node` 的 caller/callee 预览明确标出未显示数量；references 帮助引导定义查询用 declarations。

## 0.6.0

相对 v0.5.3，提取版本从 15 升至 23。

- 新增引用、声明、类型定义、类型层次、按需 AST 和 CodeDiff 变更影响查询。MCP 支持工作区根目录与按请求选择工程。
- 移除 `full` 模式和变量数据流查询。使用 `references` 查找引用位置。因目标推断准确率不足，移除 `callable_flow`，使用 `unresolved --category indirect` 检查间接调用点。注册记录不能证明实际调用。
- 压缩索引存储，批量读取变更符号。完整行范围见 `changed_line_ranges`，`changed_lines` 最多展示 256 行。MCP 输出预算不足时保留结构化 JSON 和不完整 TU 数量。
- 收紧工具链告警判定，修复诊断过滤后的隐藏计数。项目解析成功率允许存在工具链告警。

### 升级

安装后重启 MCP 客户端，用 `cppgraph version` 核对版本。旧提取版本无法直接查询，使用原构建配置执行 `cppgraph index` 重建。命名目标需重新指定 `--target`、`--compile-db` 及原筛选、编码和可信驱动参数。已有提取版本 23 的开发索引可以继续增量更新。
