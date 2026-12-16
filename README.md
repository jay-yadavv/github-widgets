# GitHub Widgets

A lightweight GitHub contributions heatmap and PR/issue notification widget for the [Omarchy](https://omarchy.org) top bar.

## Screenshots

### Dark Theme
![GitHub Widgets Dark Theme](docs/preview-dark.png)

### Light Theme
![GitHub Widgets Light Theme](docs/preview-light.png)

### Glass Theme
![GitHub Widgets Glass Theme](docs/preview-glass.png)

## Architecture

![GitHub Widgets Architecture](docs/architecture.png)

## Features

- **Theme-matched 24-week heatmap** + Today, 7d, and streak stats
- **Focused notifications**: Participating PRs & issues (Open, Draft, Merged, Closed) without CI noise
- **Rate-limit friendly**: Conditional `ETag` polling (`304 Not Modified`) and TTL caching
- **Impact Score**: Weighted categories (merged PRs, reviews, docs, triage, maintenance) with diminishing returns and daily soft cap
- **Tiny footprint**: `< 500 KB` plugin (`~436 KB`), `< 50 KB` cache, zero Python/Node deps (planned `< 10 MB` single Go binary per OS)

## Installation

```bash
omarchy plugin add https://github.com/jay-yadavv/github-widgets.git --enable
gh auth login
```

Or install from a local clone:

```bash
git clone https://github.com/jay-yadavv/github-widgets.git
cd github-widgets && ./scripts/install-omarchy.sh
```

## Controls

- **Left click**: toggle popup · **Middle click**: force refresh · **Right click**: open notifications
- **Filter pill**: `All` → `PRs` → `Issues` → `Unread`

## Development & Tests

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
omarchy plugin validate .
```

## Architecture Overview

The widget consists of three main components:

1. **Panel.qml** — Bar widget + keyboard-driven popup panel. Renders the heatmap, streak stats, and notification list. Watches `state.json` for updates.
2. **Main.qml** — Background service that polls GitHub every 60 seconds (conditional `ETag`/`Last-Modified`) and writes the shared `state.json` cache.
3. **fetch_github.py** — Python core that calls `gh` CLI (GraphQL for calendar/activity, REST for notifications), computes Impact Score with 5 contribution categories, and handles TTL caching + enrichment cache.

Future roadmap includes a cross-platform Go binary replacing the Python core for faster startup and single-file distribution.

## Roadmap

Tracked via GitHub Issues: Impact Score, contribution categories, GitLab & Codeberg, privacy controls, public profile page, and cross-platform Go CLI (Linux, macOS, Windows).

## License

[MIT](LICENSE)