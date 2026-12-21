"""Chinese help for CLI options. Keys match the argparse help strings."""

OPTIONS_CN = {
    "Use a separate named build index (first index requires --compile-db)": "使用独立的目标索引，首次索引需指定 --compile-db",
    "Select compile commands by output or -o path glob": "按 output 或 -o 输出路径通配符筛选编译命令",
    "Probe a trusted absolute GCC executable for target and system includes": "通过可信 GCC 可执行文件的绝对路径探测目标和系统头目录",
    'show this help message and exit': '显示帮助并退出',
    "show program's version number and exit": '显示版本号并退出',
    'Source root; also the index scope (default: cwd)': '源码根目录，也是索引范围，默认为当前目录',
    'compile_commands.json or its directory. Provides files and compiler flags. It does NOT select which files survive --project and --exclude filters.': '指定 compile_commands.json 或其所在目录，提供源文件和编译参数。文件仍受 --project 和 --exclude 筛选',
    'Generate the compile DB from a Keil .uvprojx': '从 Keil .uvprojx 生成编译数据库',
    'Specific Keil .uvprojx (with --keil)': '配合 --keil 指定 Keil 工程文件',
    'Keil target name (with --keil)': '配合 --keil 选择构建目标',
    'Auto-discover compile_commands.json / .uvprojx': '自动查找 compile_commands.json 或 .uvprojx',
    'Rewrite an existing config': '覆盖已有配置',
    'Build the index after init': '初始化后立即建立索引',
    'Sample source for cppgraph check': '供 cppgraph check 检查的样例源文件',
    'Default exclude glob (repeatable)': '默认排除模式，可重复指定',
    'Maximum source size in MB': '源文件大小上限，单位 MB',
    'Graph only, or callable evidence (default for new indexes)': 'basic 基础图，standard 增加调用证据（新库默认）',
    'Symbol name, e.g. A::member or a local variable name': '符号名，例如 A::member 或局部变量名',
    'Inspect the Clang AST for a symbol, file, or source line': '查询符号、文件或源码行的 Clang AST',
    'Symbol name from the index (optional if --file is given)': '索引中的符号名（提供 --file 时可省略）',
    'Parse this translation unit or indexed header': '解析该翻译单元或已被索引的头文件',
    'Show the AST node at this line (with --file)': '显示该行的 AST 节点（配合 --file）',
    'Optional column for --line disambiguation': '可选的列号，用于区分同一行的多个节点',
    'Tree depth to show (default: %(default)s)': '显示的树深度，默认为 %(default)s',
    'Maximum AST nodes to show (default: %(default)s)': '最多显示的 AST 节点数，默认为 %(default)s',
    'Max reference sites to show (default: %(default)s)': '最多显示的引用位置数，默认为 %(default)s',
    'Show declaration/prototype and definition sites for a symbol': '列出符号的声明/原型与定义位置',
    'Symbol name, e.g. helper or A::member': '符号名，例如 helper 或 A::member',
    'Go to the definition of a symbol\'s declared type': '查找符号声明类型对应的类型定义',
    'Symbol or variable name, e.g. Holder::ptr': '符号或变量名，例如 Holder::ptr',
    'Show base types and derived types for a class or struct': '查看类或结构体的基类与派生类型层次',
    'Class or struct name, e.g. Derived': '类或结构体名，例如 Derived',
    'Hierarchy depth to show (default: %(default)s)': '显示的层次深度，默认为 %(default)s',
    'Maximum hierarchy nodes to show (default: %(default)s)': '最多显示的层次节点数，默认为 %(default)s',
    'Soft parser and writer memory budget (default: 8G)': '解析和写库进程的内存软预算，默认 8G',
    'Timeout per parser task (default: disabled)': '单个解析任务的超时秒数，默认不限时',
    'Number of parallel parser workers': '并行解析进程数',
    'Source encoding, e.g. gbk/gb18030 (default: UTF-8/UTF-16 BOM)': '源码编码，例如 gbk、gb18030。默认识别 UTF-8 和带 BOM 的 UTF-16',
    'Add source files/dirs not present in the main compile DB; repeatable. For per-set include/define/macro/exact DB use `cppgraph sources add`.': '补充主编译库以外的源文件或目录，可重复指定。单独设置包含目录、宏或编译库请用 cppgraph sources add',
    'Project directory (default: current directory)': '工程目录，默认为当前目录',
    'Project root directory': '工程根目录',
    'Skip the confirmation prompt': '跳过确认提示',
    'Append timestamped UTF-8 logs, file paths and diagnostics (default: PROJECT/.cppgraph/index.log). Relative paths use the current directory.': '追加带时间戳、文件路径和诊断的 UTF-8 日志。省略路径时写入工程的 .cppgraph/index.log，相对路径基于当前目录',
    'Print only the final summary. File logging stays enabled when requested.': '终端只显示摘要，仍可通过 --log 记录日志',
    'Parallel parsers (default: config or up to 8 CPUs)': '并行解析进程数，默认读取配置或按 CPU 数选择，最多 8 个',
    'Re-parse every translation unit': '忽略缓存和检查点，重新解析所有编译单元',
    'Skip larger source files (default: config or 2 MB)': '跳过更大的源文件，默认读取配置或使用 2 MB',
    'Source encoding, e.g. gbk or gb18030': '源码编码，例如 gbk 或 gb18030',
    'Source root (default: detected project)': '源码根目录，默认自动查找工程',
    'SQLite graph index, not the compile database': '指定 SQLite 图索引 graph.db，编译数据库请用 --compile-db',
    'Exclude matching files (repeatable, overrides configured patterns)': '排除匹配的文件，可重复指定。显式参数覆盖配置中的排除规则',
    'Source file to test parsing': '用于测试解析的源文件',
    'Python executable for client configuration': '客户端配置使用的 Python 可执行文件',
    'CodeDiff JSON report path, or - for stdin': 'CodeDiff JSON 报告路径，或使用 - 从 stdin 读取',
    'Project root directory (default: report root_new)': '工程根目录，默认使用报告中的 root_new',
    'Reverse call-graph hops (default: %(default)s)': '反向调用图跳数，默认 %(default)s',
    'Maximum candidates per level (default: %(default)s)': '每层最多返回的候选数，默认 %(default)s',
    'Maximum changed symbols to inspect (default: %(default)s)': '最多分析的变更符号数，默认 %(default)s',
    'Output format (default: %(default)s)': '输出格式，默认 %(default)s',
    'Write the report to FILE instead of stdout': '将报告写入 FILE，而不是输出到 stdout',
    'MCP client; omit for an interactive menu': 'MCP 客户端；省略时显示交互菜单',
    'Skip the interactive MCP client registration prompt': '跳过初始化后的 MCP 客户端注册提示',
    'SQLite index file (default: project configuration)': 'SQLite 索引路径，默认读取工程配置',
    'Optional pinned SQLite index; omit for project-neutral MCP configuration': '可选的固定 SQLite 索引；省略时使用与项目无关的 MCP 配置',
    'Output detail': '输出详细程度',
    'Character budget (minimum 256)': '输出字符上限，最少 256',
    '0 = all': '设为 0 显示全部',
    'Symbol or search text': '符号名称或搜索文本',
    'Maximum results (default: %(default)s)': '最多返回的结果数，默认为 %(default)s',
    'Symbol name, e.g. main, "struct Item" or "typedef Item"': '符号名，例如 main、"struct Item" 或 "typedef Item"',
    'Read a project file instead of a symbol': '按路径查看工程文件',
    'First source line (1-based)': '起始行号，从 1 开始',
    'Last source line, inclusive': '结束行号，包含该行',
    'Include related translation unit diagnostics': '附带相关编译单元的诊断信息',
    'Next record offset from a previous page': '上一页返回的下一条记录偏移量',
    'Filter events (readwrite counts for both)': '筛选访问事件，readwrite 同时计入读和写',
    'Filter by variable scope': '按变量作用域筛选',
    'Direction for a variable trace': '变量追踪方向',
    'Find globals or fields accessed in multiple functions': '查找被多个函数访问的全局变量或字段',
    'Group access events': '对访问事件分组',
    'Variable or field name': '变量名或字段名',
    'Disambiguate a local/parameter by owner function': '通过所属函数区分同名局部变量或参数',
    'Flow hops to follow upstream/downstream (0 = timeline only)': '向上游或下游追踪的层数，0 表示只显示时间线',
    'Max timeline/flow entries (0 = all)': '时间线或数据流条目上限，0 表示全部',
    'Symbol name, e.g. main or Motor::start': '符号名，例如 main 或 Motor::start',
    'Number of hops (default: %(default)s)': '追踪层数，默认为 %(default)s',
    'Filter by indexed relation. Virtual selects calls to virtual methods': '按关系筛选，virtual 表示对虚方法的调用',
    'Call sites shown per symbol (default 3, 0 = all)': '每个符号最多预览的调用点数，默认 3，0 表示全部',
    'Drill down to one caller: qualified name or id:<USR>': '下钻查看某一个调用者：限定名或 id:<USR>',
    'Drill down to one callee: qualified name or id:<USR>': '下钻查看某一个被调用者：限定名或 id:<USR>',
    'Add possible indirect targets separately at the root': '单独列出根节点可能的间接调用目标',
    'Follow callers or callees (default: %(default)s)': '向上追踪调用者或向下追踪被调用者，默认为 %(default)s',
    'Maximum total nodes (default: %(default)s)': '节点总数上限，默认为 %(default)s',
    'Children per node (default: %(default)s)': '每个节点展开的子节点上限，默认为 %(default)s',
    'Starting function (caller)': '起点函数（调用者）',
    'Destination function (callee)': '终点函数（被调用者）',
    'Maximum paths to return (default: %(default)s)': '返回的路径数上限，默认为 %(default)s',
    'Maximum call depth (default: %(default)s)': '调用深度上限，默认为 %(default)s',
    'Changed files (default: detect changes)': '变更文件，默认自动检测',
    'Only show affected test files': '只显示受影响的测试文件',
    'Filter by translation unit': '按编译单元筛选',
    'Filter by call-site file': '按调用点所在文件筛选',
    'Filter by call classification': '按调用类别筛选',
    'Filter calls by AST evidence': '按抽象语法树提供的证据筛选调用',
    'Merge identical evidence across TUs (default), none for raw TU rows, location for call sites': '默认跨编译单元合并相同证据，none 显示原始记录，location 按位置统计',
    'Restrict to calls from this function': '仅查看指定函数发起的调用',
    'Group repeated diagnostics by location and message by default': '默认按源码位置和消息合并重复诊断',
    'Compiler severity': '编译器诊断级别',
    'Diagnostic origin (default: project)': '诊断来源（默认 project）',
    'All translation units containing the function': '包含指定函数的所有编译单元',
    'Message substring': '诊断消息包含的文本',
    'Diagnostic file path or suffix': '诊断所在文件的路径或后缀',
    'Translation unit path or suffix': '编译单元路径或后缀',
    'SQLite index file': 'SQLite 索引文件',
    'Maximum records (0 = all)': '记录数上限，0 表示全部',
    'Maximum source files (default: %(default)s)': '源文件数量上限，默认为 %(default)s',
    'Approximate token budget (default: %(default)s)': '估算的 token 预算，默认为 %(default)s',
    'Exclude files matching this glob (repeatable)': '排除匹配的文件，可重复指定',
    'Source encoding, e.g. gb18030': '源码编码，例如 gb18030',
    'Seconds between checks (default: %(default)s)': '检查间隔秒数，默认为 %(default)s',
    'Path to the Keil project file': 'Keil 工程文件路径',
    'Keil target name (default: first target with sources)': 'Keil 目标名，默认使用第一个包含源文件的目标',
    'Output JSON (default: <project>/.cppgraph/compile_commands.json)': '输出 JSON 文件，默认写入工程的 .cppgraph/compile_commands.json',
    'Print JSON instead of writing a file': '将 JSON 打印到终端',
    'A source file to read and parse': '用于读取和解析的源文件',
    'Python executable to put in client configs': '写入客户端配置的 Python 可执行文件',
    'Index path used in the printed MCP/client configs': '打印 MCP 或客户端配置时使用的索引路径',
    'MCP client (default: %(default)s)': 'MCP 客户端，默认为 %(default)s',
    'Only print the configuration': '仅打印配置',
    'Configuration scope (default: %(default)s)': '配置生效范围，默认为 %(default)s',
    'Configure this project (default)': '配置当前工程（默认）',
    'Configure the current user': '配置当前用户',
    'Client to configure; omit for an interactive menu': '要配置的客户端，省略时显示交互菜单',
    'Source set name': '源文件集名称',
    'Source directory; recursive. Repeatable.': '递归添加源码目录，可重复指定',
    'Source glob (recursive ** supported). Repeatable.': '源文件匹配模式，支持 ** 递归匹配，可重复指定',
    'Include directory (-I) for this source set. Repeatable.': '该文件集的包含目录（-I），可重复指定',
    'Macro for this source set. Repeatable.': '该文件集的宏定义，可重复指定',
    'Macro file (text/JSON/simple #define). Repeatable.': '宏文件，支持文本、JSON 或简单的 #define，可重复指定',
    'Remove a macro definition (repeatable)': '取消宏定义，可重复指定',
    'Force-include header (-include). Repeatable.': '强制包含头文件（-include），可重复指定',
    'Exact external compile_commands.json; not generated from source.': '指定已有的外部 compile_commands.json',
    'Compiler for profile mode, e.g. arm-none-eabi-gcc': '手动配置编译参数时使用的编译器，例如 arm-none-eabi-gcc',
    'Target triple for profile mode': '目标平台三元组',
    'Language standard, e.g. gnu11 or c++17': '语言标准，例如 gnu11 或 c++17',
    'Additional compiler flag for profile mode. Repeatable.': '追加编译参数，可重复指定',
    "Use this real TU's flags as the template": '使用指定编译单元的真实参数作为模板',
    'Allow roots outside the project directory': '允许添加工程目录以外的源码根目录',
    'Fall back to synthetic flags if the external compile DB is missing': '找不到外部编译库时允许推导编译参数',
    'Source set name or index from cppgraph sources list': 'cppgraph sources list 中的名称或序号',
}

GUIDES_CN = {
    "modes": """索引模式
  basic      提取符号、包含关系、调用图、继承和基础诊断。
  standard   在 basic 基础上增加间接调用点和 C++ 调用证据。新建 CLI 索引默认使用此模式。

用 cppgraph status 查看当前模式。已有索引沿用上一次的模式。
切换模式会重建索引。如需保留多个模式，可用 --db 分别指定数据库。""",
    "performance": """大型工程的索引设置
  cppgraph index --mode standard --jobs 4 --memory-limit 8G --timeout 600 --log

--jobs 控制并行解析进程数。内存紧张时可先降到 2。
--memory-limit 为解析和写库进程设置内存软预算，默认 8G。K、M、G 按 1024 换算。
内存压力较大时会减少并发。原生解析的瞬时内存可能超过采样预算。
--timeout 限制单个解析任务的秒数，默认 0 表示不限时。
--log 默认追加到工程下的 .cppgraph/index.log，也可用 --log FILE 指定文件。
--quiet 只在终端显示摘要，可同时使用 --log。

只查调用图可用 basic，需要间接调用证据时用 standard。
中断恢复请查看 cppgraph help recovery --cn。""",
    "recovery": """增量更新和断点恢复
  cppgraph index --log
  cppgraph status
  cppgraph diagnostics --severity error

修改源码后重新运行 index。已跟踪头文件发生变化时，会重解析依赖它的编译单元。
索引中断后保留数据库旁的 graph.db.resume 目录，沿用原参数重新执行，去掉 --force。
程序会复用仍然有效的完整解析结果，重新写库并统一提交。期间仍可查询上次提交的索引。
失败的单元将在下次运行时重试。补齐生成头文件后若未检测到变化，可运行
cppgraph index --force，忽略检查点并重新解析全部单元。""",
    "troubleshooting": """排查索引问题
  cppgraph check          检查工程配置和索引状态
  cppgraph doctor         检查 Python、libclang 和源码读取环境
  cppgraph status         查看索引模式、覆盖率和待更新文件
  cppgraph diagnostics    查找编译错误和缺失的头文件

尚未建库时，先运行 cppgraph init --auto，再运行 cppgraph index。
partial 表示提取了部分结果，请检查编译库、包含路径和生成文件。
failed 表示解析失败，查询可能仍显示旧结果。遇到空结果时先查看诊断。
资源设置和恢复方法见 cppgraph help performance --cn、cppgraph help recovery --cn。""",
}

COMMANDS = {
    "init": "初始化工程并写入 .cppgraph/config.json",
    "keil": "从 Keil .uvprojx 生成 compile_commands.json",
    "index": "建立或增量更新索引",
    "status": "查看模式、覆盖率、解析质量和待更新文件",
    "diagnostics": "按文件、函数或编译单元查看编译诊断",
    "check": "检查运行环境、工程配置和索引状态",
    "files": "列出已索引的文件",
    "watch": "定期检测变更并更新索引",
    "uninit": "删除工程的 .cppgraph 目录及其中的配置和索引",
    "sources": "管理主编译库未覆盖的补充源文件集",
    "sources add": "添加补充源文件集",
    "sources list": "列出补充源文件集",
    "sources remove": "从配置移除补充源文件集",
    "search": "按名称搜索符号",
    "show": "查看符号详情或带行号和依赖关系的源文件",
    "context": "按 token 预算提取相关源码和调用关系",
    "implementations": "查找派生类型和重写方法",
    "callers": "查找谁调用了该符号",
    "callees": "查找该符号调用了谁",
    "tree": "以树形显示上游或下游调用关系",
    "path": "查找两个符号之间的最短调用路径",
    "references": "查找符号被引用的位置（类似 IDE 的查找所有引用）",
    "ast": "查询符号、文件或源码行的 Clang AST 子树",
    "declarations": "列出符号的声明/原型与定义位置",
    "type-definition": "按符号的声明类型查找类型定义",
    "type-hierarchy": "查看类或结构体的基类与派生类型层次",
    "impact": "评估修改符号的影响范围",
    "affected": "查找文件变更影响的测试及依赖项",
    "change-impact": "根据 CodeDiff JSON 的变更行映射到 cppgraph 符号并列出影响候选",
    "cycles": "检查循环包含关系，发现循环时退出码为 1",
    "unresolved": "按类别检查未解析调用和间接调用点",
    "mcp": "管理用户级 MCP 客户端注册",
    "mcp reload": "重新注册用户级 MCP 配置",
    "mcp uninstall": "移除 cppgraph 的 MCP 注册",
    "doctor": "检查 Python、libclang 和源码解密环境并打印客户端配置",
    "version": "显示当前安装的版本",
}

TITLES = {
    "Project and index": "工程与索引", "Supplemental sources": "补充源文件",
    "Code navigation": "代码导航", "Calls and references": "调用与引用",
    "Change analysis": "变更分析", "MCP and tools": "MCP 与工具",
    "positional arguments": "位置参数", "options": "选项", "optional arguments": "选项",
    "Progress and logs": "进度与日志", "Indexing": "索引设置", "Project and files": "工程与文件",
}

EVIDENCE_CN = "间接调用证据需要 standard 模式。仅报告调用点，不推断函数指针目标。"
REFERENCES_CN = "列出已索引的语义引用位置（含 file:line 和上下文）。这不是变量数据流分析。只需要声明或定义位置时，请用 cppgraph_declarations 或 cppgraph_node。"
NOTES_CN = {
    "show": "重载可用带引号的限定签名或候选项中的 id:<USR> 精确选择。",
    "index": "扫描、解析和写库分别计数，等待较长时每 10 秒提示一次进度。\n\n" + GUIDES_CN["modes"],
    "init": "--compile-db 指定编译参数来源，--project 决定索引范围。索引设置在使用 --index 时生效。",
    "references": REFERENCES_CN,
    "ast": "按需用 libclang 重新解析一个编译单元，输出有深度和节点上限的 Clang AST 树。只读，会使用编译数据库中的参数。",
    "declarations": "从已索引的 node variants（含头文件）列出声明/原型与定义位置。",
    "type_definition": "用 libclang 解析声明类型；指针/引用/数组取指向的元素类型，再返回类型定义位置。",
    "type_hierarchy": "沿 inherits 边向上列基类、向下列派生类型。虚方法与重写请用 implementations。",
    "callers": EVIDENCE_CN, "callees": EVIDENCE_CN, "unresolved": EVIDENCE_CN,
    "sources": "参数优先级依次为主编译库、文件集编译库、手动配置、模板、最近的主编译单元。",
    "sources add": "头文件目录用 --include 指定，头文件通过包含它的编译单元解析。",
    "watch": "默认沿用已有索引模式。资源设置见 cppgraph help performance --cn。",
    "status": "MCP 默认 detail=summary；需要路径和编译输入时传 detail=normal 或 full。遇到空结果时，请先确认当前模式、完整解析率和编译诊断。多个构建目标使用独立数据库，或给 MCP 查询传 projectPath。",
    "mcp": '用 mcp reload 重新注册用户级 MCP，用 mcp uninstall 移除。客户端配置项目无关，项目由 workspace root / roots/list 或 projectPath 解析。',
    "diagnostics": "默认只显示项目诊断；工具链头文件或编译器内建导致的诊断归为 toolchain，用 --origin toolchain 展开，--origin all 显示全部。detail=full 且 group_by=none 时还显示 libclang 的 ranges、notes、fix-it、category、option；fix-it 不会自动应用。",
}


def render_cn(parser, topic):
    """Translate a fresh parser for one help request, without changing process locale."""
    import argparse
    from . import __version__
    from .help_topics import GROUPS

    if topic == "overview":
        return "\n".join([
            f"cppgraph {__version__}  |  C/C++ 代码导航",
            "用法：cppgraph <命令> [选项] [位置参数]",
            "", "快速开始",
            "  cppgraph init --auto          自动查找编译库并配置工程",
            "  cppgraph index -j 4 --log     建立或更新索引，记录日志",
            "  cppgraph status               查看索引模式和解析质量",
            "  cppgraph help index --cn      查看指定命令的中文帮助",
            "", GUIDES_CN["modes"],
            *(line for group, names in GROUPS.items()
              for line in ["", TITLES[group], *(f"  {n:17} {COMMANDS[n]}" for n in names.split())]),
            "", "常用示例",
            "  cppgraph path main send_data",
            "  cppgraph index --mode standard",
            "  cppgraph references A::member",
            "  cppgraph help sources add --cn",
            "", "专题帮助",
            "  cppgraph help performance --cn       并发、内存、超时和日志",
            "  cppgraph help recovery --cn          增量更新和断点恢复",
            "  cppgraph help troubleshooting --cn   排查解析问题",
        ])

    parser.description = COMMANDS[topic]
    if topic in NOTES_CN:
        parser.description += "\n" + NOTES_CN[topic]
    for group in parser._action_groups:
        group.title = TITLES.get(group.title, group.title)
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for item in action._get_subactions():
                item.help = COMMANDS[topic + " " + item.dest]
        elif action.help and action.help != argparse.SUPPRESS:
            action.help = OPTIONS_CN.get(action.help, action.help)
    examples = (parser.epilog or "").partition("Examples:")[2]
    parser.epilog = "示例：" + examples if examples else None
    if topic == "index":
        parser.epilog += "\n资源设置见 cppgraph help performance --cn，断点恢复见 cppgraph help recovery --cn。"
    text = parser.format_help().replace("usage: ", "用法：", 1)
    return text.replace("[options]", "[选项]").replace("<action>", "<操作>").rstrip()
