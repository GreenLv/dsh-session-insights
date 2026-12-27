# dsh-session-insights

[简体中文](README.zh-CN.md) | [Русский](README.ru-RU.md) | [Introduction](https://greenlv.github.io/blogs/chat-log-is-not-a-retrospective/) | [Changelog](CHANGELOG.md)

[![CI](https://github.com/GreenLv/dsh-session-insights/actions/workflows/ci.yml/badge.svg)](https://github.com/GreenLv/dsh-session-insights/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/GreenLv/dsh-session-insights)](https://github.com/GreenLv/dsh-session-insights/releases/latest)
[![License: MITNC-1.0 and MIT](https://img.shields.io/badge/license-MITNC--1.0%20%2B%20MIT-blue.svg)](LICENSE)

Run `/session-insights` in DeepSeek Harness (DSH) to turn your session history into an offline HTML report. See where you spent time across projects, then open individual sessions to investigate tool failures and retries.

![Report overview with daily active time, failed tool calls and affected sessions](https://raw.githubusercontent.com/GreenLv/dsh-session-insights/main/assets/screenshots/dashboard-overview-en.png)

In this example, **18 tool calls failed** across **12 of 122 synthetic sessions**. A single session can contain several failures.

## Quick start

The 0.12.0 plugin supports DSH `0.4.0-rc.1` and later. This release targets 0.4.0-rc.1 for testing. Check the host interfaces and dependencies separately on later versions. If you still use DSH 0.3.0-rc.5, keep DSI 0.11.1 until you upgrade DSH. The plugin uses the host’s Cordis runtime (`~4.3.0`) and requires Node.js `^24.22.3 || >=26.13.1`. Node 25 is unsupported. The plugin runs without Python.

Before upgrading the plugin or CLI, finish any analysis that uses a model. Otherwise, start a new analysis after upgrading.

The full 0.4.0-rc.1 host dependency tree has known vulnerabilities. Review the [security policy](SECURITY.md#known-upstream-dependency-gap) before use.

DSI 0.12.0 reads V4 sessions even when DSH records a workspace environment change (`environment/change`). The change adds no task or tool call to the counts. The environment ID stays out of reports.

In a workspace with several directories, reports still group sessions by the working directory recorded in each session. Choosing one directory does not include the others.

For DSH Web, run:

```bash
dsh plugin --profile web add dsh-session-insights@0.12.0
dsh web
```

In the DSH message box, run:

```text
/session-insights --days 30 --locale en --deterministic
```

Open the returned `report.html` path in your browser. The plugin writes it and `report.json` to a new directory under `$DSH_HOME/insights/runs/`. This command analyzes the selected sessions locally, without asking a model to read them.

**Desktop.** Install the same package with the official app's plugin controls. On macOS you can also use the app's bundled CLI:

```bash
"/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh" plugin --profile desktop add dsh-session-insights@0.12.0
```

If a Windows reinstall fails with `EPERM` because files are in use, close Desktop and its child host before retrying. Then run `/session-insights --days 30 --locale en --deterministic` in the chat box and open the returned HTML file.

## Read the report

Select **View affected sessions** on the overview to find sessions with failed tool calls. If you already selected a project or entered a search term, your filters stay in place.

![Four Atlas sessions matching API with failed tool calls](https://raw.githubusercontent.com/GreenLv/dsh-session-insights/main/assets/screenshots/dashboard-sessions-en.png)

Of the 12 affected sessions, **four** match the project `Atlas` and the search term `API`. Expand any row to inspect it.

**Before sharing**, check the count and privacy mode beside the export buttons. JSON details and Markdown summaries cover all matching pages. The original HTML still contains the other sessions. When you export a subset, it excludes model findings about the full report.

- Select a count in **Tools and permissions** to see the matching sessions. Tool names suggest behavior but cannot prove ownership or side effects.
- Compare daily averages for sessions, active hours and tool calls. Token totals reflect recorded usage. Check your provider’s bill for actual charges.
- See which projects and workflows account for the most activity. Follow the evidence to sessions with failures, retries or unfinished work.
- Review when you work and which tools, skills and plugins you use. With model analysis enabled, the report can also suggest changes to your workflow and give you prompts to try.

The HTML includes its data and styles and works offline. The companion JSON follows the [report schema](docs/schema/report-v1.schema.json). Interpret inferred patterns alongside their evidence, especially when judging whether work was completed.

## Choose what to share

Remove `--deterministic` to have the current DSH agent review selected session evidence and write findings. It works through batches one at a time. Wait for the final report path after the command says the run was queued.

With model analysis, your configured provider receives selected excerpts. Its data handling and charges apply. Redaction reduces exposure, but sensitive text can still appear in excerpts.

| `--privacy` | What the report keeps |
| --- | --- |
| `redacted` (default) | Selected excerpts with identities, paths and likely secrets filtered |
| `metrics` | Aggregate measurements only. Model analysis is skipped. |
| `local` | Selected text and local paths after secret filtering. Use `--deterministic` to keep the analysis on this machine. |

Model analysis uses the report’s privacy mode unless you set `--analysis-privacy` separately. Either privacy option set to `metrics` skips that stage. See the [security policy](SECURITY.md) for what the plugin reads, writes and sends.

## Select, resume or remove a run

```text
/session-insights [--days N] [--project PATH] [--locale zh-CN|en|ru]
  [--max-sessions N] [--max-input-mib N]
  [--privacy MODE] [--analysis-privacy MODE] [--analysis-depth conversation|evidence]
  [--report-timezone ZONE] [--deterministic] [--resume] [--workdir RUN] [--no-open]
```

- Use `--project` with an absolute path, for example `/path/to/project` or `C:/path/to/project` on Windows. Quote paths containing spaces. The filter includes the named directory and its descendants.
- Dates and hours use the host timezone by default. Set `--report-timezone Asia/Shanghai` or `--report-timezone UTC+08:00` to choose another.
- Resume model analysis with `--resume --workdir RUN` using the version that started the run and the same days, project, locale, timezone, depth and privacy settings. If more than one run matches, use the reported directory to choose. When model output remains invalid after one repair attempt, the workflow can keep a local report marked as a fallback.
- For a report generated directly by the command, `--no-open` returns just the file path. Open the HTML yourself when you want to view it.

Run directories hold the report and its evidence until you remove them. Type `/session-insights --cleanup RUN` to preview one run, then add `--confirm` to delete that run and its reports. The plugin only removes directories it marked as its own. If the agent requests cleanup through its tool, the host must ask you to approve it.

### Large reports

The native plugin stops at 2,000 sessions or 64 MiB of cumulative UTF-8 JSON snapshots, whichever comes first. Disk size can differ. Narrow the date range or project first. To give Web more room, merge this entry into `$DSH_HOME/profiles/web/cordis.patch.yml` and restart the profile. Use the corresponding profile directory for other hosts.

```yaml
- id: session-insights
  config:
    maxInputMiB: 128
    concurrency: 1
```

The defaults for `maxSessions`, `maxInputMiB`, `concurrency` and `queueLimit` are 2000, 64, 2 and 8. Each is a positive integer with a maximum of 20000, 512, 4 and 32 respectively. The Worker old-space budget `workerHeapMiB` defaults to the larger of 256 and four times `maxInputMiB`. This is also its minimum, with a ceiling of 4096. Increasing the session, input or heap budget above the defaults forces one analysis at a time per plugin instance. Peak process memory can be higher. Each report file has a separate 32 MiB limit.

Use `--max-sessions` and `--max-input-mib` to lower limits for one run. The prepare tool accepts `max_sessions` and `max_input_mib` under the same caps. Omit these options on resume.

## DSH compatibility

DSH `0.4.0-rc.1` is the verification target for 0.12.0. Later hosts qualify under the same version range and need separate verification of their interfaces and package resolution. See the [0.12.0 upgrade notes](docs/releases/v0.12.0.md).

The CLI rebuilds its local analysis cache as needed. Existing V4 logs and saved reports stay intact.

For a source installation, check out the intended release tag before running `dsh plugin --profile web add .` from that checkout.

## Standalone Python CLI and Skill

Use the standalone CLI to read on-disk V4 session logs or generate reports from a script. It requires Python 3.11 or later. Run the installer from the version of this repository you want to use.

On macOS or Linux:

```bash
DSH_HOME="${DSH_HOME:-$HOME/.dsh}"
python3 scripts/bootstrap.py install --dsh-home "$DSH_HOME"
CLI="$DSH_HOME/tools/dsh-session-insights/venv/bin/dsh-session-insights"
"$CLI" report --dsh-home "$DSH_HOME" --days 30 --locale en --format html --output ./dsh-insights.html
```

On Windows, in PowerShell:

```powershell
if (-not $env:DSH_HOME) { $env:DSH_HOME = Join-Path $HOME '.dsh' }
python scripts/bootstrap.py install --dsh-home $env:DSH_HOME
$Cli = Join-Path $env:DSH_HOME 'tools\dsh-session-insights\venv\Scripts\dsh-session-insights.exe'
& $Cli report --dsh-home $env:DSH_HOME --days 30 --locale en --format html --output .\dsh-insights.html
```

Open the resulting `dsh-insights.html`, or add `--open` to the CLI report command to open it automatically. Use `doctor --dsh-home <path>` to check the installation, `report --help` for other formats and filters, and `semantic --help` for scripted model review. Run `scripts/bootstrap.py uninstall` with the same Python and DSH home to remove the managed CLI and Skill.

The CLI reads `session.v4.jsonl` or `session.v4.jsonl.zstd`. Migrate older logs in DSH first. When the latest log cannot be read, the CLI reports the problem rather than counting an older copy of the same session.

## Project links

- [npm package](https://www.npmjs.com/package/dsh-session-insights) · [GitHub releases](https://github.com/GreenLv/dsh-session-insights/releases/latest) · [dsh.pub listing](https://dsh.pub/en/plugins/dsh-session-insights/)
- [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Distribution record](docs/distribution.md)

![Cumulative npm downloads for dsh-session-insights](https://raw.githubusercontent.com/GreenLv/dsh-session-insights/stats/npm-downloads.svg)

The chart counts npm download requests, which can include repeated downloads and automation.

This repository uses MITNC-1.0 for eligible new revisions and MIT for the files that contain third-party contributions. See [LICENSE](LICENSE) for the exact scope. Previously published MIT versions are unchanged.
