# dsh-session-insights

[English](README.md) | [Русский](README.ru-RU.md) | [介绍文章](https://blog.csdn.net/LvGreat/article/details/164067146) | [更新日志](CHANGELOG.zh-CN.md)

[![CI](https://github.com/GreenLv/dsh-session-insights/actions/workflows/ci.yml/badge.svg)](https://github.com/GreenLv/dsh-session-insights/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/GreenLv/dsh-session-insights)](https://github.com/GreenLv/dsh-session-insights/releases/latest)
[![License: MITNC-1.0 and MIT](https://img.shields.io/badge/license-MITNC--1.0%20%2B%20MIT-blue.svg)](LICENSE)

在 DeepSeek Harness（DSH）里运行 `/session-insights`，生成一份可离线查看的会话报告。先看时间花在哪些项目上，再回到具体会话，检查工具失败和反复重试的原因。

![报告总览，展示每日活跃时间、工具调用失败次数和受影响的会话数](https://raw.githubusercontent.com/GreenLv/dsh-session-insights/main/assets/screenshots/dashboard-overview-zh.png)

这份示例包含 122 个合成会话。其中有 **18 次工具调用失败**，涉及 **12 个会话**，同一个会话可能出错多次。

## 安装并生成第一份报告

0.12.0 插件支持 DSH `0.4.0-rc.1` 及更高版本。本版验收目标为 0.4.0-rc.1，后续版本的接口与依赖需单独验证。仍在使用 DSH 0.3.0-rc.5 的用户可先保留 DSI 0.11.1，等宿主升级后再更新插件。插件使用宿主提供的 Cordis 运行时（`~4.3.0`），要求 Node.js `^24.22.3 || >=26.13.1`，不支持 Node 25。安装插件无需 Python。

如果还有使用模型的语义分析正在进行，请先用原版插件或命令行工具完成，或在升级后重新开始。

0.4.0-rc.1 完整宿主的依赖仍有已知漏洞。使用前请阅读[安全说明](SECURITY.md#known-upstream-dependency-gap)。

DSI 0.12.0 可以分析含有工作区环境切换记录（`environment/change`）的 V4 会话。切换环境不会增加任务数或工具调用次数，报告也不展示环境标识。

同一个工作区可以包含多个目录。报告仍按会话中记录的工作目录分组，选择一个目录不会自动包含同一工作区的其他目录。

使用 DSH Web 时，在终端执行：

```bash
dsh plugin --profile web add dsh-session-insights@0.12.0
dsh web
```

进入 DSH 后，在消息输入框运行：

```text
/session-insights --days 30 --locale zh-CN --deterministic
```

把命令返回的 `report.html` 路径放进本地浏览器打开即可。插件会在 `$DSH_HOME/insights/runs/` 下新建一个目录，保存网页报告和便于程序处理的 `report.json`。这条命令在本地整理会话记录，无需调用模型。

**官方桌面版。** 在应用的插件管理界面安装同一个包。macOS 也可以用应用自带的命令行工具：

```bash
"/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh" plugin --profile desktop add dsh-session-insights@0.12.0
```

Windows 上如果重装时因文件占用报 `EPERM`，先退出桌面应用和它启动的宿主进程再试。安装后在消息框运行 `/session-insights --days 30 --locale zh-CN --deterministic`，用浏览器打开报告。

## 报告里有什么

在「总览」中点「查看相关会话」，就能找到发生过工具调用失败的会话。选定项目和搜索词后再点这个按钮，原有条件会保留。

![选择 Atlas 项目并搜索 API 后，4 个会话出现过工具调用失败](https://raw.githubusercontent.com/GreenLv/dsh-session-insights/main/assets/screenshots/dashboard-sessions-zh.png)

这 12 个会话中，有 **4 个**同时符合项目 `Atlas` 和搜索词 `API`。展开任意一行即可查看细节。

**分享前**，先核对导出按钮旁的会话数和隐私模式。JSON 明细和 Markdown 摘要覆盖所有匹配页。原始 HTML 仍包含其他会话。导出部分会话时，不会附上针对整份报告的模型结论。

- 在「工具与权限」里点击数字可定位相关会话。工具名称只提供行为线索，无法确认插件归属或实际影响。
- 对比前后两个时段的日均会话数、活跃小时和工具调用次数。Token 用量来自会话记录，账单以服务商的数据为准。
- 按项目和工作流程查看投入，顺着报告中的证据找到失败、重试或没有收尾的会话。
- 查看常用工具、技能和插件，以及自己通常在什么时间使用 DSH。启用模型分析后，报告还可以结合会话给出改进建议和可复制的提示词。

网页内嵌了数据和样式，断网也能打开。配套 JSON 遵循[报告格式](docs/schema/report-v1.schema.json)。判断任务是否完成时，请结合报告列出的证据。

## 控制会话内容的使用范围

去掉 `--deterministic`，当前 DSH 智能体就会用模型分批分析会话片段。命令提示已排队后，等智能体给出最终报告路径。

模型会收到选中的会话片段，数据处理和费用由 DSH 中配置的模型服务商决定。脱敏会过滤常见的敏感内容，但片段仍可能含有敏感信息。

| `--privacy` | 报告保留的内容 |
| --- | --- |
| `redacted`（默认） | 过滤身份、路径和疑似密钥后的会话片段 |
| `metrics` | 只保留汇总数字，跳过模型分析 |
| `local` | 过滤疑似密钥后，保留选中的会话片段和本地路径。要把分析留在本机，请同时使用 `--deterministic`。 |

模型分析默认沿用报告的隐私设置，也可用 `--analysis-privacy` 单独指定。两个隐私选项中只要有一个设为 `metrics`，就会跳过模型分析。插件读写和发送的数据见[安全说明](SECURITY.md)。

## 筛选会话、续跑和清理

```text
/session-insights [--days N] [--project PATH] [--locale zh-CN|en|ru]
  [--max-sessions N] [--max-input-mib N]
  [--privacy MODE] [--analysis-privacy MODE] [--analysis-depth conversation|evidence]
  [--report-timezone ZONE] [--deterministic] [--resume] [--workdir RUN] [--no-open]
```

- `--project` 使用绝对路径，例如 `/path/to/project` 或 Windows 上的 `C:/path/to/project`。路径包含空格时用双引号括起来。筛选范围包括指定目录及其所有子目录。
- 报告的日期和时段默认按宿主时区统计。可用 `--report-timezone Asia/Shanghai` 或 `--report-timezone UTC+08:00` 指定时区。
- 用发起任务的版本运行 `--resume --workdir RUN` 继续模型分析。天数、项目、语言、时区、分析深度和隐私设置须与该次运行相同。匹配到多个运行时，按提示指定目录。模型输出修正一次后仍不合格时，流程可保留一份标记为回退结果的本地报告。
- 对于命令直接生成的报告，`--no-open` 让命令只返回文件路径。需要查看时自行打开 HTML。

报告和证据会保存在各自的运行目录。先输入 `/session-insights --cleanup RUN` 预览，再加 `--confirm` 删除这一次运行和它的报告。清理只接受插件标记过的目录。如果由智能体调用清理工具，宿主必须向你请求批准。

### 如何分析较大的会话集

原生插件默认最多读取 2,000 个会话，入选快照按 UTF-8 JSON 累计最多 64 MiB。磁盘占用不等于输入大小。超限时可先缩短时间范围或指定项目。如果要扩大 Web 的分析范围，把以下条目合并到 `$DSH_HOME/profiles/web/cordis.patch.yml`，然后重启该宿主。其他宿主请使用对应的配置目录。

```yaml
- id: session-insights
  config:
    maxInputMiB: 128
    concurrency: 1
```

`maxSessions`、`maxInputMiB`、`concurrency`、`queueLimit` 分别控制会话数、输入大小、并发数和排队数，默认值依次为 2000、64、2、8，均为正整数，上限依次为 20000、512、4、32。Worker 老生代堆预算 `workerHeapMiB` 默认为 256 与输入上限四倍中的较大值，手动设置时不得低于该值或超过 4096。提高会话数、输入或堆预算后，单个插件实例一次只分析一份报告。进程实际内存占用可能更高，每个报告文件另限 32 MiB。

单次运行可用 `--max-sessions` 和 `--max-input-mib` 收紧上限。准备工具的 `max_sessions` 和 `max_input_mib` 遵守同一限制。续跑时省略这些选项。

## DSH 兼容性

0.12.0 的验收目标为 DSH `0.4.0-rc.1`。更高版本符合 DSH 的版本要求，实际接口和依赖解析仍需逐版验证。详见 [0.12.0 升级说明](docs/releases/v0.12.0.md)。

命令行工具会按需重建本地分析缓存。已有的 V4 日志和已保存的报告无需迁移。

从源码安装时，请先检出所需的发布标签，再在该目录运行 `dsh plugin --profile web add .`。

## 单独使用 Python 命令行工具和 Skill

需要直接读取磁盘上的 V4 会话日志，或用脚本批量生成报告时，可以使用单独的命令行工具。它需要 Python 3.11 或更高版本。请在要使用的仓库版本中执行安装脚本。

macOS 和 Linux：

```bash
DSH_HOME="${DSH_HOME:-$HOME/.dsh}"
python3 scripts/bootstrap.py install --dsh-home "$DSH_HOME"
CLI="$DSH_HOME/tools/dsh-session-insights/venv/bin/dsh-session-insights"
"$CLI" report --dsh-home "$DSH_HOME" --days 30 --locale zh-CN --format html --output ./dsh-insights.html
```

Windows PowerShell：

```powershell
if (-not $env:DSH_HOME) { $env:DSH_HOME = Join-Path $HOME '.dsh' }
python scripts/bootstrap.py install --dsh-home $env:DSH_HOME
$Cli = Join-Path $env:DSH_HOME 'tools\dsh-session-insights\venv\Scripts\dsh-session-insights.exe'
& $Cli report --dsh-home $env:DSH_HOME --days 30 --locale zh-CN --format html --output .\dsh-insights.html
```

打开生成的 `dsh-insights.html`，也可以在命令行的 `report` 命令后加 `--open` 自动打开。用 `doctor --dsh-home <path>` 检查安装，`report --help` 查看筛选条件和输出格式，`semantic --help` 查看如何用脚本运行模型分析。要移除脚本安装的命令行工具和 Skill，用同一个 Python 和 DSH 目录运行 `scripts/bootstrap.py uninstall`。

工具读取 `session.v4.jsonl` 或 `session.v4.jsonl.zstd`。旧日志要先在 DSH 中迁移。如果同一个会话的最新日志无法读取，工具会报告问题，避免把旧副本算进去。

## 项目链接

- [npm 软件包](https://www.npmjs.com/package/dsh-session-insights) · [GitHub 发行版](https://github.com/GreenLv/dsh-session-insights/releases/latest) · [dsh.pub 条目](https://dsh.pub/en/plugins/dsh-session-insights/)
- [更新日志](CHANGELOG.zh-CN.md) · [贡献指南](CONTRIBUTING.md) · [分发记录](docs/distribution.md)

![dsh-session-insights 的 npm 累计下载量](https://raw.githubusercontent.com/GreenLv/dsh-session-insights/stats/npm-downloads.svg)

图中统计的是 npm 下载请求，包含重复下载和自动化请求。

有权重新授权的后续版本内容采用 MITNC-1.0，包含第三方贡献的文件保留 MIT。具体范围见 [LICENSE](LICENSE)。已按 MIT 发布的版本不受影响。
