<p align="center"><img src="codex_resume/static/icon.svg" width="80" alt="上游 Codex Auto Resume 图标"></p>

# Codex Auto Resume · 个人定制源码展示

**仅作源码展示。** 这是 hikari-666 对 [progressrdx/codex-auto-resume](https://github.com/progressrdx/codex-auto-resume) 的个人定制记录，用于保存现有改动，方便以后人工对照上游。它不是面向他人的发行项目，不提供安装器、下载包或自动更新流程。

[English](README.md) · [定制源码](#保留的定制) · [Windows 脚本参考](examples/windows/README.md) · [MIT 许可](LICENSE)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/relay-dark.webp">
  <img src="docs/assets/relay-light.webp" alt="续航控制台分开显示五小时和每周额度，下方列出两个示例任务">
</picture>

**液态玻璃控制台** · [浅色预览](docs/assets/relay-light.webp) · [深色预览](docs/assets/relay-dark.webp) · 预览中的任务和额度均为模拟数据。

顶栏可切换主题、查看托管数量。五小时和每周额度分卡显示，各自标明剩余比例、重置时间与倒计时。玻璃效果只用本地 CSS 和内嵌 SVG。浏览器不支持背景模糊时使用实色面板。浏览器支持时，界面会跟随系统的减少动态效果、降低透明度和强制颜色设置。

> **兼容性更新（2026-12-07）**：App `26.1201.5006.0` 又从用户缓存目录运行 CLI `0.174.0-alpha.17`。现兼容包内引擎和经 App 进程核验的缓存引擎，保留管道与包身份校验；控制台也会定期重新发现更新后的引擎。此次已实测只读连接与运行中聊天检查，未另发测试消息。

> **当前兼容状态（2026-12-02）**：本机 Windows Codex App `26.1120.6357.0` 的旧 `codex-ipc` 通道仍不可用。本 fork 现通过 App 自带的 `codex-app-tools` 桥检查实时状态，并请求在原聊天发送续跑消息。用户已确认实际额度恢复场景中的自动投递，提供的截图显示原聊天已收到 `继续，并且不要重复已完成步骤`。此次确认范围为消息送达，未据此认定后续任务已完成或核定具体发送时延。Watcher 发送前仍须核对同一失败轮次的结构化额度错误及恢复后的真实额度。详见[本机兼容与优化记录](docs/local-customization-status.md)。

## 记录范围

保留原项目已有的源码、启动入口、测试和仍有用的功能；定制集中在 Windows 无闪窗运行、控制台入口和最近对话筛选。安装、更新、下载引导及宣传入口已从首页移除。

本仓库以 `e5cc1a8`（上游 v0.3.6）为基线。本机定制最初来自 v0.3.5，随后已保留定制升级至 v0.3.6，并增加包内引擎发现、缺通道时不弹出聊天、准确显示兼容状态等修复。这里保存可审阅源码和脱敏脚本，个人运行配置与状态库保留在电脑上；后续更新继续人工对照，不设计自动更新流程。

## 保留的定制

| 定制 | 已有行为 | 源码位置 |
| --- | --- | --- |
| Windows 子进程无控制台 | 版本查询、只读 App 查询、通知及 Web 命令入口使用 `CREATE_NO_WINDOW`，减少后台 PowerShell / 控制台闪窗 | `codex_resume/runtime.py`、`app.py`、`rpc.py`、`__main__.py`、`web.py` |
| 最近对话列表 | 默认按更新时间显示最近 10 个；可展开全部；搜索覆盖完整列表，并保留归档筛选 | `codex_resume/static/app.js`、`index.html` |
| 列表与实时检查提速 | 展示列表使用官方索引接口；新版 App 的单任务检查独立读取实时状态，避免等待列表连接 | `codex_resume/tasks.py`、`web.py` |
| 登录后启动控制台 | 现用 Windows 登录任务以无控制台脚本启动 Web 服务；不会自动选择聊天 | [Windows 脚本参考](examples/windows/README.md) |
| 桌面入口和自动连接 | 已有服务时验证凭据后直接打开页面；未运行时沿用原无窗口 PowerShell 启动流程 | `examples/windows/web-control.ps1`、`web-open.vbs` |
| 液态玻璃控制台 | 顶栏可选跟随系统、浅色或深色，选择只保存在当前浏览器。 | [布局](codex_resume/static/index.html) · [样式](codex_resume/static/style.css) |
| 加入托管反馈 | 后台进程取得任务锁并确认进程号后即可关闭开启窗口，额度核验在后台继续。 | `codex_resume/__main__.py`、`static/app.js` |
| 统一桌面图标 | 桌面入口沿用上游控制台图标样式 | [ICO 素材](docs/assets/relay.ico) |

Windows 示例来自现用脚本，只脱敏和调整了路径；用于对照，没有安装或修改计划任务的脚本。私有的任务配置、快捷方式文件和运行数据没有入库。详见 [脚本说明与运行边界](examples/windows/README.md)。

## 保留的上游功能与边界

- Web 控制台和 CLI 仍使用同一受保护入口；Python 运行逻辑只依赖标准库。
- 用户明确选择准确任务后，先检查状态，再按真实额度窗口等待自然恢复，并在原对话继续。
- 确认额度恢复后等待 15 秒并重新核验，再随机发送一条中文或英文短续跑消息；正常在线时在恢复后一分钟内发送，断开或核验失败时延后。
- 开始与等待额度期间不主动打开聊天。后台按真实窗口时长读取重置时间，默认五小时，只有周限剩余为 0 才按周限等待；真正续跑前仍重新核验两种窗口。
- 每次开启独立计算续跑预算，默认 1 次，重新开启清零，不计历史尝试。取消、进程锁和历史防重记录保留，发送结果不确定时停止，不自动重发。
- 保留任务与权限核验；等待审批、用户输入、正常结束、非额度错误或必要状态缺失时不自动继续。
- Web 服务仍只监听 `127.0.0.1`，每次启动生成随机凭据。没有加入账号切换、购买或重置额度、代替用户审批、批量接管聊天的功能。
- 保留 macOS 相关源码；本地 Windows 定制验证不代表已验证 macOS。上游的 [桌面兼容记录](docs/latest-compatibility-check.md) 和 [Windows 兼容记录](docs/windows-compatibility.md) 按历史资料保留，不能当作最新保证。

关闭网页不等于停止 watcher；登录自启控制台也不等于自动恢复所有监控。电脑需要保持登录、联网且处于工作状态；睡眠、休眠和断电期间不能保证额度恢复时立即续跑。

## 源码结构

| 位置 | 用途 |
| --- | --- |
| `codex_resume/` | 原项目运行逻辑和定制前端 |
| `resume`、`resume.cmd`、`resume.ps1` | 保留的原有启动入口 |
| `.agents/skills/codex-auto-resume/`、`AGENTS.md` | 原有操作边界与开发规则 |
| `examples/windows/` | 脱敏后的本机启动脚本参考，不是安装器 |
| `tests/`、`.github/workflows/ci.yml` | 隔离校验；不访问真实业务任务、不发布 Release |
| `docs/`、`CHANGELOG.md`、`RELEASE_PLAN.md` | 素材及保留的上游历史记录；不构成本 fork 的发版计划 |

## 离线校验

在源码目录进行开发检查时使用：

```text
python -m unittest discover -s tests -v
node --test tests/test_ui.cjs
node --check codex_resume/static/app.js
python scripts/verify_release.py
```

这些检查使用模拟 App、临时数据库和回环 HTTP，不向真实任务发送续跑消息。脚本语法校验和隔离测试不等于真实跨额度周期成功；本机部署的备份、服务重启和只读核验单独进行，不以修改监控、自启或 Codex 配置代替验证。

## 来源、素材与许可

- 原项目和原作者：[progressrdx/codex-auto-resume](https://github.com/progressrdx/codex-auto-resume)、progressrdx。保留原有提交历史和 [MIT LICENSE](LICENSE) 中的原作者版权声明。
- 本 fork 定制维护：hikari-666。本仓库定制部分沿用 MIT 许可。
- 控制台的分层玻璃和边缘高光改编自 [dpawlikowski/liquid-glass](https://github.com/dpawlikowski/liquid-glass)，保留其 [MIT 许可](docs/liquid-glass-LICENSE.txt)。SVG 折射只用于装饰玻璃球，无需外部脚本或运行时依赖包。
- 定制贡献包括：新版 Windows App 原聊天桥接、额度恢复后的 15 秒等待与随机续跑文案、每次开启独立计数的续跑预算（默认 1 次）、列表与实时检查提速，以及 Windows 后台运行和桌面入口优化。
- `codex_resume/static/icon.svg` 与 `docs/assets/dashboard.png` 来自上游；
- `docs/assets/relay.ico` 由上游 SVG 图标转换，用于记录桌面图标定制；来源和许可保持一致。
- 第三方说明：Codex、ChatGPT 及 Codex App 内置 CLI、工具桥属于 OpenAI 产品。本 fork 是个人维护的非官方适配工具；仓库仅包含本地适配代码，不附带 Codex App、内置 CLI 或官方工具桥实现。第三方产品的许可与使用条款独立于本仓库的 MIT 许可。
- 仓库不包含本机凭据、账号密码、聊天记录、真实任务 UUID、运行日志、状态数据库或个人配置。运行时随机凭据仍只留在受保护的本机环境。
