# Windows 本机定制源码参考

这些文件记录已在个人电脑上使用的启动方式。此目录仅作源码展示，不是安装器；不会注册计划任务、创建快捷方式或迁移现用配置。

- `web-control.ps1`：保留现用的 `-Serve` / `-Open` 入口，并增加重复启动保护与明确的连接错误。个人绝对仓库路径改成从本目录向上两级定位仓库；Windows PowerShell 5.1 需要 UTF-8 BOM，文件已保留 BOM。
- `web-serve.vbs`：以无控制台方式运行 `web-control.ps1 -Serve`。现用登录任务通过 Windows 自带 `wscript.exe` 调用这一类包装脚本。
- `web-open.vbs`：已有服务时直接验证当前凭据并打开浏览器，省去 PowerShell 启动；验证失败或服务未运行时，无控制台运行原有 `web-control.ps1 -Open` 流程。
- [控制台图标](../../docs/assets/relay.ico)：从上游 `codex_resume/static/icon.svg` 转换而来，供桌面图标效果对照；不包含个人截图。

脚本仍通过仓库原有 `resume.cmd web` 启动本机服务，不直接调用私有 Python 模块。`-Open` 只读取当前服务日志中的随机凭据，先向本机只读接口验证，再通过 URL 片段交给页面；不会把凭据写进源码。此日志沿用现用状态目录的访问权限，依赖该目录已限制访问。

重复启动保护：`-Serve` 在打开日志之前获取当前用户 SID 命名的互斥锁，并持有到 Web 服务退出。第二个启动器不会截断日志；若端口已有服务，会先用现有凭据验证本机只读接口，验证成功就沿用。HTTP 200 还必须包含合法的监控记录 JSON 数组（允许空数组），每条记录必须具有准确 UUID、布尔或 0/1 的启用状态以及字符串状态；无关页面不会被当成控制台。未知服务占用、凭据缺失或认证失败会明确报错，保留原日志。`-Open` 对已经存在的服务直接报告此类错误；由它刚启动的新服务仍保留最多 90 秒的等待窗口，容忍端口开始监听与凭据写入日志之间的短暂间隔。

快速入口使用 Windows 自带 WinHTTP，只向回环地址的 `/api/health` 发送当前凭据，并要求返回准确的服务标记。接口沿用 Host、来源和凭据验证，不读取账本或引擎。请求禁止重定向和自动 Windows 登录，仅对此请求直连，不修改系统代理。凭据缺失、过期、接口不支持或请求失败都会回到原 PowerShell 流程；成功路径不改写日志。VBS 使用 FileSystemObject 共享读取运行中的日志，只解析新增的 ASCII `Resume-Token:` 行，避开中文编码差异及 ADODB 的文件共享限制；旧日志仍可通过 PowerShell 打开。

此参考保留现用的固定名称与地址：计划任务 `Codex-Auto-Resume-Web`、状态目录 `%USERPROFILE%\.codex-auto-resume`、服务 `http://127.0.0.1:8765/`。脚本依赖已存在的任务和受保护目录；仓库不附带任务导出 XML、个人目录、连接凭据或日志。不要将本目录直接覆盖到现用状态目录；PowerShell 脚本的相对仓库路径是为仓库内阅读和对照调整的。

PowerShell 回退流程的端口检测使用 .NET 的 `GetActiveTcpListeners()`，不再加载较慢的 CIM 查询模块；服务已运行时只查一次端口，随后仍验证当前凭据与监控记录格式。前一次端口优化曾将本机热启动从约 4.5 秒降到 0.87–0.96 秒；本次快速入口进一步跳过 PowerShell。未运行服务的等待窗口仍为 90 秒，浏览器冷启动耗时另计。

本次同环境对照：旧入口 1941ms，快速入口三次为 639ms、616ms、756ms，退出码均为 0。测量服务及浏览器已运行时，从调用 `wscript.exe` 到入口完成浏览器交接的耗时，不代表页面内容全部加载完成。

VBS 快速入口使用异步请求，每 10ms 检查一次完成状态，最多检查 30 次；仍未完成便中止请求并回到 PowerShell。这样服务未运行时不会先等底层连接重试数秒。`WaitForResponse` 的小数秒会被舍入，因此使用零秒检查和短暂休眠；时间会受系统调度影响。

服务未运行时，PowerShell 使用 Windows Task Scheduler COM 接口启动同一个 `Codex-Auto-Resume-Web` 任务，不再为此加载 `ScheduledTasks` CIM 模块。只改变调用方式，不重新注册任务；服务仍使用原互斥锁和 `resume.cmd web`。就绪检查每 100ms 进行一次，读取本次凭据并验证监控记录后才打开浏览器，最多等待 90 秒。不会预先打开空白页、更改浏览器启动参数或关闭用户正在使用的浏览器。

服务进程冷启动对照：浏览器保持运行，原入口完成浏览器交接耗时 7614ms，新版两次为 6213ms、5573ms，退出码均为 0；对应的服务鉴权就绪时间为 6958ms、5607ms、4813ms。未强关现用 Edge，未测量服务与浏览器均未运行的完整耗时，也未声称达到理论最短时间。

现用配置的行为记录：

| 项目 | 行为 |
| --- | --- |
| 登录触发 | 当前 Windows 用户登录后启动 Web 控制台 |
| 窗口 | `wscript.exe` 的无控制台宿主隐藏 PowerShell 子进程 |
| 桌面入口 | 读取本次有效凭据、验证后打开浏览器并连接 |
| 服务运行条件 | 允许电池供电，运行时限为无限，重复启动忽略 |
| 监控范围 | 启动控制台不会自动选择或托管聊天 |

本机曾确认登录任务启动、桌面入口打开时没有 PowerShell 闪窗，页面显示已连接。`tests/test_windows_console.py` 保留原 PowerShell 流程的隔离回归，并用真实 Windows Script Host 和临时 HTTP 服务验证快速入口；浏览器及 PowerShell 启动均被测试替身拦截。只使用临时目录和虚构凭据，不修改本机设置。隔离测试不代表在另一台电脑完成安装验证。

The scripts are sanitized references to an existing local setup, not installers. They depend on a pre-existing scheduled task and a restricted runtime directory, and do not enroll conversations. A per-user mutex and authenticated listener check prevent duplicate launches from overwriting a live credential log. Opening an existing service reports missing or rejected credentials immediately, while a newly started service keeps its startup wait window. Regression checks use only fake commands and temporary files. The icon is derived from the upstream MIT-licensed SVG.
