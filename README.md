# ai-device

面向 AI agent 的设备访问与执行工具。客户端主动连接中心，agent 通过 MCP 执行命令、操作文件和查询结果。

请阅读 [0.5.1 升级说明](packages/device-runtime/README.md#051-升级说明)。从 0.5.0 之前的版本升级时，另请阅读 [0.5.0 操作 CLI 迁移说明](packages/device-runtime/README.md#050-升级说明)。

## 一个发行包，按角色安装

`packages/device-runtime` 是唯一的 Python 项目，发行名 `ai-device`，导入名 `device_runtime`。Python >=3.13。命令入口为 `device-runtime` 和 `device-mcp`。仅访问远端安装 `ai-device[mcp]`，本机直连使用 `ai-device[mcp,client]`。其他角色、旧库迁移和回退见 [安装与升级边界](packages/device-runtime/README.md#安装与升级边界)。

## 开发

```bash
uv sync --python 3.13 --locked --all-packages --all-extras --group dev
uv run --no-sync python -m pytest packages/device-runtime/tests/fs packages/device-runtime/tests/bash -q
uv build --package ai-device
uv run --no-sync python scripts/verify_artifacts.py
uv run --no-sync python scripts/verify_delivery.py
```

构建前请将旧 `dist` 另存。交付检查只接受一个 wheel 和一个同版源码包。`verify_artifacts.py` 从源码包重建 wheel，比对摘要并在仓库外验证安装版；`verify_delivery.py` 分别安装客户端、中心和 MCP 三种角色并使用临时中心、客户端及 MCP 验证，不连接真实设备。

## 文档

### 客户端安装升级

- [Linux 客户端安装升级指南](docs/guide/client-native-linux-guide.md)（Ubuntu/Debian amd64 DEB、RHEL 系 x86_64 RPM，systemd）
- [macOS 客户端安装升级指南](docs/guide/client-native-macos-guide.md)（Apple Silicon arm64，PKG/launchd）
- [旧路径退役与保留清单](docs/archive/client-native-legacy-inventory.md)
- [旧路径删除核对记录](docs/archive/client-native-legacy-deletion-review.md)
- [Linux 客户端开发记录与验收证据](docs/development/client-native-linux-development.md)
- [macOS 客户端开发记录](docs/development/client-native-macos-development.md)

### 其他

- [macOS Device 用户级部署、迁移与验收](docs/guide/macos-ai-workstation-setup-and-verification.md)
- [macOS 可选配套工具：tmux、Harness 与管理员配置](docs/guide/macos-optional-tools.md)（非 Device 必需依赖）

- [需求和验收](docs/requirements/ai-device-monorepo-migration.md)
- [实施状态与验证边界](docs/development/implementation-status.md)
- [阶段C验收矩阵](docs/development/stage-c-acceptance.md)
- [PyPI 发布范围与外部门禁](docs/development/release-preparation.md)
- [来源文件清单](docs/source-manifest.json)
- [第三方许可补充资料与再分发边界](docs/third-party-licenses/README.md)
- [Device 使用](packages/device-runtime/README.md)
- [Agent 操作技能](skills/device-operations/SKILL.md)

MIT。第三方依赖按各自许可使用；完整第三方声明与对外发布审查仍须在发布前收口。`test.yml` 在 push/PR 运行测试与构建，不包含上传步骤；PyPI 发布由 `release.yml` 手动触发并经过 `pypi-device` 环境审批，不会因 push 自动发布。详见 [发布范围与审批](docs/development/release-preparation.md)。

- [本机 Operator 稳定入口与发布清单（待部署）](docs/archive/operator-release.md)
