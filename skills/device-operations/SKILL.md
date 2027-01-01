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

## 执行与对账

- `run` 传原样 argv；`bash` 传 `command`，可单独传 `stdin`。按需指定 `cwd` 和简短中文 `purpose`，不要写凭据。远端 cwd 和文件路径须为目标设备绝对路径；省略 cwd 使用远端执行账号家目录，旧设备按需显式指定。
- 先核对 `result.location`、`result.data.state`、`exit_code` 和截断标记。受理成功不是完成。前台超时默认转后台，使用 `get(device_id, execution_id)` 核对执行终态，不能用 PID。远程后台 execution_id 为原操作 ID；等待超时不取消命令。
- 远端提交超时、断连、5xx、`unknown` 或 `failed` 可能有副作用。以原 ID 调 `get_operation` 对账，不换 ID 重放；原回执可能只是后台初始快照，最新状态用 `get`。查询本身不确定时保留回传的内部查询 ID。404 不证明未执行。

## 文件与图片

- 用 `read_text` 按需分段读取；完整命令输出按同设备的 `output_path` 读取。`write_file` 可能覆盖内容，`edit_file` 先核对唯一上下文，必要时 `dry_run`；预演与写入用不同 ID，完成后读回核实。
- `read_image` 读取 PNG、JPEG、WebP；尚未返回图片时按原操作 ID 获取回执。不要把设备路径当作中心或其他设备的路径。
- 精确参数及限额以当前 MCP Schema 为准。详见 [运行时指南](../../packages/device-runtime/README.md)。
