---
name: device-operations
description: 通过 Device MCP 查询设备、执行本机及远程命令、处理后台回执、读写文件和查看图片。适用于已配对设备；加载指引不授予操作权限。
---

# Device MCP 操作

只用 MCP 操作设备，不回退到 Shell 包装的操作命令。先核实宿主工具及参数，服务名为 device 时通常以 `device__` 为前缀。工具缺失先检查加载和连接；不要自行读取凭据、切换服务或升级真实环境。

## 目标与授权

- 本机显式指定 `device_id="local"`，指 MCP 进程所在机器；省略 `operation_id`，不经中心，无回执去重。相对路径以 MCP 进程目录为准，优先给出绝对路径。
- 远端先用 `list_devices` 分页核对准确 ID、在线状态和 capabilities。`runtime_version` 是当前连接版本；`get_version` 查询 MCP 和中心。源码指纹不是安装包哈希。版本不替代能力、授权或真实主机核验。
- 远程提交使用稳定唯一 `operation_id`。目标不明确先确认，失败绝不转本机。真实服务、部署、删除和外部副作用仍须独立授权。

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

- `run` 传原样 argv，`bash` 传 `command`；均可单独传 `stdin`。`purpose` 用简短中文，不写凭据。远端路径用目标设备的绝对路径。只有中心与客户端均支持时，省略 `cwd` 才默认使用执行账号家目录；兼容性不明或提示 `device_requires_explicit_cwd` 时显式指定绝对目录。
- 受理不等于完成。核对 `result.location`、`result.data.state`、`exit_code` 和截断标记。`run`、`bash` 前台超时默认转后台；显式 `timeout_behavior=kill` 则超时终止命令。`get(device_id, execution_id)` 只等待和查询，不取消命令；用返回的执行 ID（远端为原操作 ID），不用 PID。
- 远端提交超时、断连、5xx、`unknown` 或 `failed` 可能有副作用。以原 ID 调 `get_operation` 对账，不换 ID 重放；原回执可能只是后台初始快照，最新状态用 `get`。查询本身不确定时保留回传的内部查询 ID。404 不证明未执行。
- 返回预览截断时，用同一设备的 `read_text` 分段读取 `output_path`。若报 `OUTPUT_LIMIT_EXCEEDED`，执行会因落盘输出超限而终止，文件只有已保存部分；先核实副作用，不直接重跑。

## 文件与图片

- `read_text` 分段读取文本，`read_image` 读取 PNG、JPEG、WebP。路径属于目标设备，不是中心或其他设备的路径。
- 本机文件操作直接检查返回结果，不支持 `get_operation`。远端读写、编辑和读图会先短暂等待；回执仍在途时，用 `get_operation(device_id, operation_id)` 查询原操作，不重复提交。读图成功时查看 MCP 图片内容。
- `write_file` 可能覆盖内容。`edit_file` 按顺序执行，每步的 `oldText` 要在上一步结果中唯一匹配。新版遇到多处匹配会拒绝整批写入，旧客户端可能只改第一处。补足上下文，必要时先 `dry_run`；远端预演与写入用不同 ID，写后读回核实。
- MCP Schema 只是入口校验。本机与远端分别限制字段和序列化整包大小，字符数不等于字节数。例如 `edit_file` 本机最多 1024 项，远端最多 64 项，远端整包还须在 512 KiB 以内。详见 [运行时指南](../../packages/device-runtime/README.md)。
