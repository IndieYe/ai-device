---
name: device-operations
description: 通过 Device MCP 查询设备、执行本机及远程命令、处理后台回执、读写文件和查看图片。本机操作无需配对，远端操作需要配对；加载指引不授予操作权限。
---

# Device MCP 操作

只用 MCP 操作设备，不回退到 Shell 包装的操作命令。先核实宿主工具及参数，服务名为 device 时通常以 `device__` 为前缀。工具缺失先检查加载和连接；不要自行读取凭据、切换服务或升级真实环境。

## 目标与授权

- 本机显式指定 `device_id="local"`，指 MCP 进程所在机器；省略 `operation_id`，不经中心，无回执去重。本机工具参数 `path` 和 `cwd` 中的相对路径以 MCP 进程工作目录为准；命令内部的相对路径以命令实际工作目录为准。
- 远端先用 `list_devices` 分页核对准确 ID、在线状态和 capabilities。`runtime_version` 是当前连接版本；`get_version` 查询 MCP 和中心。源码指纹不是安装包哈希。版本不替代能力、授权或真实主机核验。
- 目标不明确先确认，远端失败绝不转本机。真实服务、部署、删除和外部副作用仍须独立授权。
- 远端每次新提交命令或文件操作时，使用新的唯一 `operation_id`，包括翻页、刷新文件和写后读回。同一 ID 已有记录时，规范化后的请求相同则返回原记录，不同才冲突。结果不明时用原 ID 对账，不要当作新请求重发。

核对 `capabilities` 时看协议动作名，不要直接搜索 MCP 工具名：

| MCP 工具 | 远端能力 |
| --- | --- |
| `run`、`bash` | `bash.execute` |
| `get` | `bash.get` |
| `read_text` | `fs.read_file` |
| `write_file` | `fs.write_file` |
| `edit_file` | `fs.edit_file` |
| `read_image` | `fs.read_image` |

## 执行与对账

- `run` 原样传递 `argv`，不展开 Shell 变量，也不解析管道或重定向。需要这些语法时用 `bash` 的 `command`。脚本会先经 `bash -n` 检查语法，运行中出错不会自动回滚。两者均可单独传 `stdin`。`purpose` 用简短中文，不写凭据。
- 远端工具参数 `path` 和 `cwd` 须用目标设备的 POSIX 绝对路径。只有中心与客户端均支持时，省略 `cwd` 才默认使用执行账号家目录；兼容性不明或提示 `device_requires_explicit_cwd` 时显式指定绝对目录。
- `run`、`bash` 在执行端等待超时后默认转后台；显式 `timeout_behavior=kill` 时会尝试终止命令，终止可能失败。宿主或网络等待超时不代表命令已停止。
- 先核对 `device_id` 和外层 `state`。远端回执仍在途（`dispatching`、`sent`、`running`）且无 `result` 时，用该回执的 `operation_id` 调 `get_operation`。若是远端 `get` 的回执，`query-…` 只用于核对本次查询，不是命令执行 ID。
- 有结果后核对 `result.location`。即使外层 `state=succeeded` 或 `result.data.success=true`，若 `result.data.code=BACKGROUND` 或 `result.data.state=running`，仍须用 `get(device_id, execution_id)` 刷新状态。用原命令的执行 ID（远端为原命令的操作 ID），不用 PID。`get` 只等待和查询，不取消命令。根据内层状态和 `exit_code` 判断命令结果，并检查 `truncated`。
- 远端提交超时、断连、5xx、`unknown` 或 `failed` 可能有副作用。以原 ID 调 `get_operation` 对账，不换 ID 重放；原回执可能只是后台初始快照，最新状态用 `get`。404 不证明未执行。
- 仅预览被截断时，可在同一设备用 `read_text` 分段读取仍可用的 `output_path`。若报 `OUTPUT_LIMIT_EXCEEDED`，运行时会清空输出文件并尝试终止仍在运行的命令。不要依赖该文件恢复输出；先核实副作用，不直接重跑。

## 文件与图片

- `read_text` 的 `offset` 从 0 开始，单位随 `type` 为字符或行。按行读取遇到 `truncated=true` 时，`lines_read` 可能包含未完整返回的行；从原位置缩小范围重读，单行过长则改用字符模式并重新计算偏移。按字符读取时按实际返回字符数推进，不按请求长度跳页。`truncated=false` 只表示本段未截断，是否读完还要核对总行数或总字符数。
- `read_image` 读取 PNG、JPEG、WebP。路径属于目标设备，不是中心或其他设备的路径。
- 本机文件操作直接检查返回结果，不支持 `get_operation`。远端读写、编辑和读图会先短暂等待；回执仍在途时，用 `get_operation(device_id, operation_id)` 查询原操作，不重复提交。读图成功时查看 MCP 图片内容。
- `write_file` 可能覆盖内容。`edit_file` 按顺序执行，每步的 `oldText` 要在上一步结果中唯一匹配。新版遇到多处匹配会拒绝整批写入，旧客户端可能只改第一处。补足上下文，必要时先 `dry_run`；远端预演与写入用不同 ID，写后读回核实。
- MCP Schema 只是入口校验。本机与远端分别限制字段和序列化整包大小，字符数不等于字节数。例如 `edit_file` 本机最多 1024 项，远端最多 64 项，远端整包还须在 512 KiB 以内。
