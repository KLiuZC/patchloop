# 结构化工具与输出落盘

`agent run`、`agent repair`、`agent repair-swebench` 和 `agent eval --mode agent` 支持 `--tool-mode bash|structured`。默认 `bash` 沿用原提示词、工具和截断规则，可直接用于既有 dev100 对照。实验组用独立的 `--run-id` 和 `--tool-mode structured`，其余评测参数保持一致。评测将模式写入 `run_config.json` 和 `summary.json`。Python 调用方可传入 `tool_mode="structured"`。

## 工具协议

结构化模式同时提供 `bash`。文件路径可用工作目录相对路径，也可用工作目录内的绝对路径。Docker 使用容器内路径和容器内的 Python。工具在执行环境内检查路径及其符号链接目标，Git 元数据与运行产物目录保留给运行时。

| 工具 | 参数 | 行为 |
| --- | --- | --- |
| `view_file` | `path`，可选 `start_line`、`end_line` | 一基、闭区间、带行号。默认从第 1 行取 100 行，单次最多 200 行，文件最多 2 MiB。 |
| `search_code` | `query`，可选 `regex`、`path`、`glob`、`max_matches` | 默认逐行做区分大小写的字面搜索，`regex: true` 使用 Python 正则。输出路径、行号和匹配附近片段。默认 50 条，最多 200 条。`*.py` 匹配文件名，含斜杠的 glob 匹配工作目录相对路径，`**` 可跨目录。 |
| `find_symbol` | `symbol`，可选 `path`、`glob`、`max_matches` | 使用 Python AST 查找 `.py`、`.pyi` 中的定义，支持简单名和限定名（如 `Parser.parse`），返回定义位置和签名。 |
| `edit_file` | `path`、`old_str`、`new_str` | 精确查找原文，恰好一处匹配才替换。Python 文件先编译候选内容，再原子替换。零匹配、多匹配或语法错误时原文件保留。 |
| `read_output` | `output_id`、`start_line`、`end_line`，可选 `start_column` | 读取当前运行中的输出，行号一基且含两端。单次最多请求 200 行，返回窗口达到字符上限时给出下一行或列。超长单行可用一基字符偏移 `start_column` 继续。 |

文件搜索跳过二进制、超过 2 MiB 的文件和递归扫描中遇到的符号链接。`workspace_tools.lexical_matches` 接收已限定范围的候选文件，逐条产出路径、行号和片段。后续混合检索可在这一层接入新检索器，沿用工具协议、输出限制和运行轨迹。

## 输出与轨迹

超过 4,000 字符的工具结果以 UTF-8 落盘到轨迹旁的 `outputs-<运行标识>/`。模型收到开头、结尾、输出 ID 和行数。pytest 等测试输出为结尾分配更多空间，并尽量保留中间的失败信息。每次回读作为新的工具响应追加，已有消息维持原顺序和内容。

`turn.tools` 记录原始参数、模型看到的输出和工具结果。`output_offloaded` 包含输出 ID、相对路径、行数和字节数，`output_read` 记录请求范围、返回量或失败原因。现有时间线继续使用命令开始和结束事件显示各工具的摘要。

## 离线指标

运行 `agent tool-metrics traj/<run-id>.jsonl --target-file src/module.py`，可重复指定目标文件。也可调用 `patchloop.tool_metrics.summarize_tool_metrics`。

- `edit_failure_rate` 以 `edit_file` 调用数为分母，按失败码报告零匹配、多匹配、语法回滚及其他错误。没有结构化编辑时为 `null`。
- `first_edit_turn` 记录首次编辑尝试，`first_successful_edit_turn` 记录首次成功改变文件，`first_target_view_turn` 记录首次成功查看任一指定文件。轮次以模型调用计数，从 1 开始。
- `outside_workspace_attempts` 按工具调用计数。同一条命令内即使涉及多个越界路径，或同时触发策略记录，也只计一次。
- 落盘汇总输出份数、行数和 UTF-8 字节数。回读汇总请求数、失败数、读至行末的行数及返回内容的 UTF-8 字节数。重复回读计入每次使用量。

纯 `bash` 和旧轨迹中的首轮时间与越界次数用静态分析估算，覆盖常见的直接读写、搜索、重定向与含字面路径的 Python 脚本。动态生成的路径、子进程行为和 shell 命令内的部分成功可能无法判定。
