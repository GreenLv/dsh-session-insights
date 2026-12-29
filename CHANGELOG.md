# Changelog

[简体中文](CHANGELOG.zh-CN.md)

<a name="release-guide"></a>

Releases are listed newest first. The [archive](https://github.com/GreenLv/dsh-session-insights/blob/5b15ba6f3a3c8640359d70c26b0a4d27e4433825/CHANGELOG.md) records the detailed history through 0.10.0.

## 0.12.1 - 2026-12-29

Supports DSH 0.4.0-rc.2 and later. The verification target is 0.4.0-rc.2.

### Upgrade and compatibility

- Keep DSI 0.12.0 while using DSH 0.4.0-rc.1. Existing V4 logs and saved reports need no migration. Finish pending model-assisted analyses with the version that started them, or start a new analysis after upgrading.

### Security

- The full test host audit still reports 27 upstream advisories (23 high and 4 moderate). The maintainer's decision applies only to the host manifest, lock and findings reviewed for 0.12.1.

[Upgrade and risk notes](docs/releases/v0.12.1.md)

## 0.12.0 - 2026-12-27

Supports DSH 0.4.0-rc.1 and later. The verification target is 0.4.0-rc.1.

### Improvements

- The plugin and CLI can now analyze V4 sessions that record workspace environment changes. Previously, one such event could cause the entire session to be rejected. Reports still group work by the recorded working directory and omit the environment ID.

### Upgrade and compatibility

- The plugin now requires Cordis `~4.3.0`. The Node.js requirement remains `^24.22.3 || >=26.13.1`. On DSH 0.3.0-rc.5, keep DSI 0.11.1 until you upgrade DSH.
- Existing V4 logs and saved reports need no migration. Finish pending model-assisted analyses with the original version or start them again after upgrading.

### Security

- The full test host audit still reports 27 upstream advisories (23 high and 4 moderate). Any risk acceptance applies only to the exact host manifest, lock and findings reviewed for this release.

[Upgrade and risk notes](docs/releases/v0.12.0.md)

## 0.11.1 - 2026-12-25

Supports DSH 0.3.0-rc.5 and later. The verification target is 0.3.0-rc.5.

### Fixes

- Reports count `pwsh` calls even when the log has no `description`.
- When Bash or PowerShell moves a command to the background, the handoff alone no longer counts as a successful or failed verification. Explicit failures still count, and background job outcomes are tracked separately.

### Upgrade and compatibility

- Keep DSI 0.11.0 while using DSH 0.3.0-rc.4. Finish pending model-assisted analyses with their original DSI version, or start fresh after upgrading. Existing reports and V4 logs remain usable.

### Security

- The full test host still has 27 upstream advisories (23 high and 4 moderate). The risk decision applies only to this release’s exact reviewed host manifest, lockfile and findings.

[Upgrade and security notes](docs/releases/v0.11.1.md)

## 0.11.0 - 2026-12-19

Supports DSH 0.3.0-rc.4 and later. Acceptance used 0.3.0-rc.4. The plugin still reads existing V4 logs.

### Upgrade and compatibility

- Bash calls recorded without a description count the same as those with one. A host that restricts tool access can hide individual plugin tools.
- The plugin can resume compatible 0.10.x runs. Finish pending standalone CLI runs with the old version or start fresh after upgrading. The CLI refreshes its local cache as needed.

### Security

- The full test host retains 27 upstream advisories (23 high and 4 moderate). The risk decision covers only this release’s reviewed host manifest, lockfile and findings.

[Upgrade and security notes](docs/releases/v0.11.0.md)

## 0.10.1 - 2026-12-15

Supports DSH 0.3.0-rc.2 and later. Acceptance used 0.3.0-rc.2.

The overview separates failed tool calls from the number of sessions affected. Open those sessions without losing your filters.

### Improvements

- When no tool calls failed, the overview links to unfinished sessions if there are any.
- Check the match count and privacy mode beside the export buttons. Exports cover all matching pages. The original HTML retains the other sessions.

### Fixes

- Only the failure count is red in a session row. Dates, durations and filter controls stay together on narrow screens.
- Exports from empty reports omit full-report recommendations and model analysis.

### Upgrade and compatibility

- Regenerate reports after upgrading. Saved HTML keeps its old layout. The analyzer identity and cache format are unchanged from 0.10.0.
- Coming from before 0.10.0? Finish active semantic runs in the original version or start fresh after upgrading.

### Security

- The full test host still has 27 advisories (23 high, 4 moderate). The decision for this release applies only to the reviewed host manifest, lockfile and findings.

[Upgrade and security notes](docs/releases/v0.10.1.md)

## 0.10.0 - 2026-12-15

Supports DSH 0.3.0-rc.2 and later. Acceptance used 0.3.0-rc.2. Finish any active semantic analysis with its original version, or start a fresh run after upgrading. Saved reports still open.

### Upgrade and compatibility

- Use Node.js `^24.22.3 || >=26.13.1` and Cordis `~4.2.0`. Node.js 25 is unsupported. The standalone CLI rebuilds outdated caches.

### Fixes

- A V4 report now stops at the last event visible when reading begins. Switching execution hosts without changing the local directory leaves the directory count unchanged.
- Action card choices alone are insufficient evidence of tool approval or execution.

### Security

- The full rc.2 test host still has 27 advisories, including 23 high and 4 moderate. The maintainer accepted the exact reviewed inputs for this version.

[upgrade and security notes](docs/releases/v0.10.0.md)

## 0.9.0 - 2026-12-12

Supports DSH 0.2.2-rc.5 and later.

Find the sessions behind a tool outcome, then search, page through and export the filtered results in the offline report.

### Improvements

- Profile settings can raise the analysis limits. The default limits stay in place, with separate messages for session count, input size, Worker heap and report size.

### Fixes

- Repeated tool failures keep separate evidence, so you can trace them to individual calls.

### Upgrade and compatibility

- Start a fresh semantic run after upgrading to the new analysis identity `v4-dsh022rc5.2`.

### Security

- The exact full rc.5 test host still has 13 known advisories, including one critical.

[Issue #9](https://github.com/GreenLv/dsh-session-insights/issues/9) · [upgrade and security notes](docs/releases/v0.9.0.md)

## 0.8.3 - 2026-11-20

Supports DSH 0.2.2-rc.5 and later. Reports count completion and search usage more precisely.

### Fixes

- Only explicit completion counts as completed. Blocked turns, turns at the output token limit, and unknown endings stay incomplete. The end of an inherited turn is insufficient evidence that the user task completed.
- Auxiliary search requests are excluded from call and token totals. Attempts with usage samples are counted separately, with their sample usage excluded from token totals.

### Upgrade and compatibility

- Finish active semantic runs with their original version or start over. Existing reports still open and deterministic caches rebuild when needed. Verify later DSH releases separately.

### Security

- The maintainer accepted 10 advisories, 4 high and 6 moderate, for the exact 0.8.3 host inputs. The raw host scan still exits with code 1.

[security](SECURITY.md#known-upstream-dependency-gap)

## 0.8.2 - 2026-11-15

Supports DSH 0.2.2-rc.3 and later. Acceptance on 0.2.2-rc.3 covered imported DeepSeek conversations and source-log preservation.

### Upgrade and compatibility

- Use Node.js `>=24.9.0`, Cordis `~4.1.0` and Python `>=3.11`. Finish 0.8.1 semantic runs with that version or start a fresh run. Saved reports still open, and old caches rebuild from source.

### Improvements

- Coverage includes imported search, attachments and continued conversations. Missing usage on imported events stays unknown. Import source labels do not count as local model requests.

### Security

- The maintainer accepted 10 host advisories, including 4 high, for the exact tested rc.3 inputs. The raw host scan remains nonzero.

[security policy](SECURITY.md#known-upstream-dependency-gap)

## 0.8.1 - 2026-11-13

Supports DSH 0.2.2-rc.2 and later. Acceptance used 0.2.2-rc.2.

Reports distinguish a cancelled or unavailable approval from an execution failure and keep separate evidence for each blocked call.

### Fixes

- Approval cancellation and unavailability receive separate counts. Repeated non-grants keep distinct evidence for semantic analysis even when their summaries match.
- Team-mode changes count as configuration context. Unknown required V4 events still cause the affected read to fail.

### Upgrade and compatibility

- Use Node.js `>=24.9.0` and Cordis `~4.1.0`. Start a fresh semantic run or finish the active run with its original version. Saved reports and logs remain available.

### Security

- DSH rc.2 replaces the vulnerable Zod pins from 0.8.0. The maintainer accepted a separate set of 10 known advisories for the exact 0.8.1 full host inputs.

[security policy](SECURITY.md#known-upstream-dependency-gap)

## 0.8.0 - 2026-11-07

Supports DSH 0.2.2-rc.1 and later.

Reports now count caller cancellation separately, including for `run_code` and its nested calls. Calls that have started may leave side effects.

### Improvements

- Reports separate cancellations, execution failures, rejected approvals and unknown outcomes. Each cancellation keeps distinct evidence, including calls inherited from another session.

### Upgrade and compatibility

- Use Node.js `>=24.9.0` and Cordis `~4.1.0`. Update separately installed CLI and Skill copies through their managed installer.
- Finish earlier semantic runs with the original version, or begin a new one. Saved reports and V4 logs remain usable. The CLI rebuilds old caches from source.

### Security

- Three rc.1 packages still pin vulnerable `zod@4.4.3`. The maintainer accepted the risk for the exact reviewed 0.8.0 inputs.

[GHSA-mrhx-c7xc-m3w5](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5) · [security policy](SECURITY.md#known-upstream-dependency-gap) · [0.8.0 release notes](docs/releases/v0.8.0.md) · [candidate record](docs/acceptance/v0.8.0-candidate.md)

## 0.7.0 - 2026-11-03

Supports DSH 0.2.1-rc.2 and later. The primary test host was 0.2.1-rc.5. Compatibility tests also covered 0.2.1-rc.2.

Russian is now available throughout the reporting workflow. Semantic runs started with 0.6.1 remain resumable.

### Improvements

- Russian (`ru`) covers deterministic reports, the dashboard, semantic prompts, native runtime and CLI. A Russian README is also available, with localization by @xilec.

### Upgrade and compatibility

- Saved reports still open, and old CLI caches rebuild from source.

### Security

- The reviewed rc.5 host cohort still pinned vulnerable `zod@4.4.3`. The maintainer accepted the risk for that reviewed cohort.

[#2](https://github.com/GreenLv/dsh-session-insights/pull/2) · [0.7.0 release notes](docs/releases/v0.7.0.md)

## 0.6.1 - 2026-10-26

Supports DSH 0.2.1-rc.2 and later. The primary test host was 0.2.1-rc.3.

Report writing, model data and run cleanup have tighter safeguards. Start a new analysis after upgrading.

### Security

- The report writer refuses source-log targets, symlinks, hard links and conflicting paths. The deterministic cache retains a smaller privacy-filtered record. Invalid model output leaves the last valid result available.
- Model-requested native cleanup requires human approval for that call. To preview one run manually, use `/session-insights --cleanup <run>`. Add `--confirm` to delete it.
- The maintainer accepted the known `zod@4.4.3` risk for the reviewed rc.2 and rc.3 inputs.

### Fixes

- Same-named projects retain distinct anonymous identities. Each report uses one timezone. The semantic summary must match the current validated batches.
- The CLI resolves relative project paths from the invoking directory and writes redirected output in UTF-8. The native command requires an absolute project path. Corruption inside the selected project still raises an error.

### Upgrade and compatibility

- Saved reports still open and outdated caches are ignored.

[security policy at v0.6.1](https://github.com/GreenLv/dsh-session-insights/blob/v0.6.1/SECURITY.md#known-upstream-dependency-gap-in-061) · [release acceptance record](docs/acceptance/v0.6.1-release.md) · [published 0.6.1 changelog](https://github.com/GreenLv/dsh-session-insights/blob/v0.6.1/CHANGELOG.md#061---2026-10-26)

<a name="060"></a>

## 0.6.0 - 2026-10-18

Supports DSH 0.2.1-rc.2 and later.

Reports show what happened to background jobs and which directories a session worked in.

### Improvements

- Track delegation and completion separately. Dispatch and the end of the parent turn alone are insufficient evidence of completion. Directory history includes inherited segments subject to the privacy mode.
- Reports recognize search and fetch calls, model selections and retries, and show the source of token counts. Third-party plugin record coverage includes type and count only.

### Upgrade and compatibility

- Start a new semantic run after upgrading. The Cordis peer range is `~4.0.5`. V4 logs remain valid and outdated deterministic caches are ignored.

[0.6.0 release acceptance](docs/acceptance/v0.6.0-release.md) · [development record](docs/acceptance/v0.6.0-rc2.1-candidate.md) · [published changelog](https://github.com/GreenLv/dsh-session-insights/blob/v0.6.0/CHANGELOG.md#060)

## 0.5.2 - 2026-09-30

Supports DSH 0.2.0-rc.2 and later.

Resuming an analysis now checks the saved selection. Native analyses queue extra work, and the Python CLI reports logs above its read limits.

### Fixes

- Resume checks project, dates, privacy, depth and language. Conflicts stop resumption, and ambiguous matches prompt you to choose. Cancellation and unload stop queued requests.
- The Python CLI reports size or decompression limits without silently truncating or using an older log. Scheduled prompts and asynchronous replies count as injected context.

### Improvements

- `--no-open` returns the report path without opening the file, serving it or uploading it. Single-card rows and narrow filters display more cleanly.

### Upgrade and compatibility

- Start a new analysis when upgrading from 0.5.1. Saved reports stay on disk. Update separately installed CLI and Skill copies individually.

[0.5.2 candidate record](docs/acceptance/v0.5.2-candidate.md) · [published changelog](https://github.com/GreenLv/dsh-session-insights/blob/v0.5.2/CHANGELOG.md#052---2026-09-30)

## 0.5.1 - 2026-09-29

Supports only DSH 0.2.0-rc.1.

Reports separate interrupted calls with unknown outcomes from confirmed failures. If a call may have changed external state, check the actual result before retrying.

### Fixes

- The report distinguishes missing outcomes from calls with no recorded start. Reused call IDs in different turns retain separate evidence.

### Upgrade and compatibility

- Start a new analysis after upgrading. Caches rebuild as needed and saved reports remain available.

[release acceptance](docs/acceptance/v0.5.1-release.md)

## 0.5.0 - 2026-09-26

Supports only DSH 0.1.7-rc.2. The plugin and Python CLI now read V4 session logs only. Migrate older logs in DSH and start a fresh analysis.

### Improvements

- Reports count nested tool calls, distinguish permission denials from execution failures and exclude injected instructions from human-work statistics.
- Cancelling an analysis or unloading the plugin stops tasks belonging to that run. npm and Python package versions now match.

[release acceptance](docs/acceptance/v0.5.0-release.md)

## 0.4.0 - 2026-09-20

Supports only DSH 0.1.5-rc.2.

The DSH plugin can generate reports without Python. The standalone Python CLI remains available.

### Improvements

- Preview or delete one managed run at a time. Resumption uses validated model output already stored in that run.

### Fixes

- The plugin refuses linked paths and validates model output before saving. Recorded tool failures stay failures even when their output includes success text.

### Upgrade and compatibility

- Finish earlier Python runs in the CLI or start fresh in the plugin. Native DSH acceptance was pending at the package publication readback.

[release receipt](docs/acceptance/v0.4.0-release-receipt.json)

## 0.3.2 - 2026-09-11

Supports only DSH 0.1.5-rc.2. All published compatibility fields now agree, so installers and plugin markets use the same requirement. Runtime behavior is unchanged from 0.3.1.

### Upgrade and compatibility

- The previous source, CI and macOS behavior evidence applies to the unchanged runtime. Installation, publication and market readback apply to the new 0.3.2 package.

## 0.3.1 - 2026-09-11

Supports DSH 0.1.0-rc.8 and later. Sessions migrated by DSH 0.1.5-rc.2 can now appear in reports without counting old and new log generations twice.

### Fixes

- Read compressed and plaintext generations 0–3 and select the latest per session. An unreadable, ambiguous or unsupported latest generation is reported. A corrupt zstd file no longer aborts the entire analysis.
- Human prompts and injected context have separate counts. Message replacement follows conversation order, and both report paths use the caller's time window.

### Upgrade and compatibility

- macOS verification used DSH 0.1.5-rc.2.

[acceptance record](docs/acceptance/v0.1.5-rc.2-compatibility.md)

## 0.3.0 - 2026-08-25

Supports DSH 0.1.0-rc.8 and later.

The report ranks the skills, plugins and MCP services you use most, and shows active time in hours.

### Improvements

- The overview leads with active hours and token use. Daily hours have their own chart, numbers follow the report language, and filtered totals include separate web search counts.
- Deterministic reports expose per-session skill counts in `skill_calls`. Cards stack in a single column on narrow screens.

### Fixes

- Section navigation follows the content in view and keeps headings visible after jumping to session details or evidence.

[0.3.0 acceptance summary](docs/acceptance/v0.3.0-summary.md)

## 0.2.0 - 2026-08-22

Supports DSH 0.1.0-rc.8 and later as declared by the plugin’s peer dependencies. Native checks used 0.1.1-rc.1.

Run `/session-insights` in DSH to review past sessions and generate local HTML and JSON. The standalone file-log CLI is still available.

### Improvements

- The npm Bundle uses DSH session queries to review bounded batches. Raw snapshots stream to the analyzer, with no copies in the run directory. Reports respect the selected Chinese or English locale.
- Model-assisted review is the Bundle default. Use `--deterministic` for a local report without model calls, or `--resume` to continue a recent incomplete run.

### Fixes

- Resume, cancellation and fallback clean up run state consistently. Project filtering handles macOS path aliases, paths with spaces and Windows paths.

[the v0.2.0 acceptance record](docs/acceptance/v0.2.0-candidate.md)

## 0.1.0 - 2026-08-21

Supports DSH 0.1.0-rc.8, verified in isolated environments on macOS and Windows 11. The first release turns DSH file logs into an offline workflow dashboard and companion JSON.

### Improvements

- Use the Python CLI or managed DSH Skill with three privacy modes. Model-assisted analysis batches can resume, validate output and explicitly fall back when needed.

### Fixes

- Windows launchers are created at their final paths. Whole `<redacted>` placeholders pass privacy checks while credential values are rejected.

### Upgrade and compatibility

- Linux native acceptance, real-session and real-model checks, and Windows DSH GUI Skill rescanning were pending.
