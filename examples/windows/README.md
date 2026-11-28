# Windows 本机定制源码参考

这些文件记录已在个人电脑上使用的启动方式。此目录仅作源码展示，不是安装器；不会注册计划任务、创建快捷方式或迁移现用配置。

- `web-control.ps1`：保留现用的 `-Serve` / `-Open` 行为。仅将个人绝对仓库路径改成从本目录向上两级定位仓库；Windows PowerShell 5.1 需要 UTF-8 BOM，文件已保留 BOM。
- `web-serve.vbs`：以无控制台方式运行 `web-control.ps1 -Serve`。现用登录任务通过 Windows 自带 `wscript.exe` 调用这一类包装脚本。
- `web-open.vbs`：以无控制台方式运行 `web-control.ps1 -Open`。现用桌面快捷方式通过同样的方式打开控制台并自动连接。
- [控制台图标](../../docs/assets/relay.ico)：从上游 `codex_resume/static/icon.svg` 转换而来，供桌面图标效果对照；不包含个人截图。

脚本仍通过仓库原有 `resume.cmd web` 启动本机服务，不直接调用私有 Python 模块。`-Open` 只读取当前服务日志中的随机凭据，先向本机只读接口验证，再通过 URL 片段交给页面；不会把凭据写进源码。此日志沿用现用状态目录的访问权限，依赖该目录已限制访问。

此参考保留现用的固定名称与地址：计划任务 `Codex-Auto-Resume-Web`、状态目录 `%USERPROFILE%\.codex-auto-resume`、服务 `http://127.0.0.1:8765/`。脚本依赖已存在的任务和受保护目录；仓库不附带任务导出 XML、个人目录、连接凭据或日志。不要将本目录直接覆盖到现用状态目录；其中的相对仓库路径是为仓库内阅读和对照调整的。

现用配置的行为记录：

| 项目 | 行为 |
| --- | --- |
| 登录触发 | 当前 Windows 用户登录后启动 Web 控制台 |
| 窗口 | `wscript.exe` 的无控制台宿主隐藏 PowerShell 子进程 |
| 桌面入口 | 读取本次有效凭据、验证后打开浏览器并连接 |
| 服务运行条件 | 允许电池供电，运行时限为无限，重复启动忽略 |
| 监控范围 | 启动控制台不会自动选择或托管聊天 |

本机曾确认登录任务启动、桌面入口打开时没有 PowerShell 闪窗，页面显示已连接。本次仓库整理仅做离线检查，没有重装或重启本机服务，也未验证重新整理后的示例在另一台电脑上的运行。

The scripts are sanitized references to an existing local setup. They are not installers. They depend on a pre-existing scheduled task and a restricted runtime directory, and do not enroll conversations. Only personal absolute paths were replaced with repository-relative paths or Windows environment paths. The icon is derived from the upstream MIT-licensed SVG. No deployment or live service check is performed by repository cleanup.
