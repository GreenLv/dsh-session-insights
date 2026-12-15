# Assets

The screenshots use synthetic sessions derived from the test fixture. They contain no real session content, paths or credentials.

| File | Content | Source | sha256 |
|---|---|---|---|
| `social/hero.jpg` | Language-neutral hero/cover for the README and social previews (1600×900) | Reused from the author-owned publication cover of article `ART-000004` in `blog-content` (imagegen-generated project asset) | `5f7cf82348c8c78e725ee286b6d2676acc3a93a89c71a530c3a24ab85d9c463e` |
| `screenshots/dashboard-overview-en.png` | English overview | DSI 0.10.1, synthetic data | `3b43f9a189a2dc98891882aacbf373e0d05b8377531230ea51528a6cffb41ad6` |
| `screenshots/dashboard-overview-ru.png` | Russian overview | DSI 0.10.1, synthetic data | `9b080e1f009f0095b7c16f0802385faa46a8348c010ab11da67aed18667d65d2` |
| `screenshots/dashboard-overview-zh.png` | Simplified Chinese overview | DSI 0.10.1, synthetic data | `6f935aa99eed84a8312cdf748b1e4163c7287552ee43f8ef5a6b23441e505129` |
| `screenshots/dashboard-sessions-en.png` | English filtered sessions | DSI 0.10.1, synthetic data | `35ab224ae044001a09623223cd788f02c4c6e5f1308b05b6e622f0edc7920ef8` |
| `screenshots/dashboard-sessions-ru.png` | Russian filtered sessions | DSI 0.10.1, synthetic data | `ce976dda092e02c87a3711d3c646855bdfc8093537b8253414a84251e828b2d9` |
| `screenshots/dashboard-sessions-zh.png` | Simplified Chinese filtered sessions | DSI 0.10.1, synthetic data | `b8604bd1c42c2c2b55ac5ae76a98dd060a5c7a7a1092b325a3a4635b7a002c21` |

## Refreshing the screenshots

Render the current dashboard in English, Simplified Chinese and Russian with the same synthetic data. The 0.10.1 captures use the plugin analyzer with 122 sessions derived from `tests/fixtures/synthetic-session.jsonl`, three projects and 18 failed tool calls in 12 sessions. Chrome rendered the report offline in light mode at 1080 CSS pixels wide and 1.5× pixel density.

1. Capture the overview through the daily trend and review counts.
2. Select Atlas, search for `API` in the sessions tab, then return to the overview and open the affected sessions. Capture the four results and the export count.
3. Check the README examples and image descriptions against both views. Update the checksums above and the repository's [screenshot list](../screenshots.json). Keep the English and Chinese overview URLs stable for external listings.

The repository list describes the available assets. External catalogs maintain their own registrations.
