# GitHub Widgets

A lightweight GitHub contributions heatmap and PR/issue notification widget for the [Omarchy](https://omarchy.org) top bar.

## Features

- **24-week contribution heatmap** matched to your active Omarchy theme
- **Daily stats**: Today, 7-day total, and current streak
- **Filtered notifications**: Participating PRs and issues (Open, Draft, Merged, Closed) with CI/noise filtered out
- **Gentle on rate limits**: Conditional `ETag` / `Last-Modified` polling for notifications (`304 Not Modified`) and TTL caching for GraphQL queries
- **Zero Python dependencies**: Pure Python 3 standard library using your local `gh` CLI session

## Lightweight & Minimal Footprint

Built to stay fast and tiny without Electron or heavy background runtimes:

- **Plugin install size**: **< 500 KB** (`~436 KB` on disk)
- **Runtime cache**: **< 50 KB** (`state.json` + `meta.json` under `$XDG_CACHE_HOME/omarchy/jay.github-desktop/`)
- **Zero external packages**: No `pip install`, no Node/npm runtime, and no background bloat
- **Future cross-platform CLI**: Planned standalone native Go binaries (~4–7 MB single executable per OS for macOS, Windows, and Linux) — end users will not need Go or Python installed, and each OS downloads only its own minimal binary

## Installation

Install directly with the Omarchy plugin CLI:

```bash
omarchy plugin add https://github.com/jay-yadavv/github-widgets.git --enable
```

Make sure `gh` is authenticated:

```bash
gh auth login
```

Or install from a local clone:

```bash
git clone https://github.com/jay-yadavv/github-widgets.git
cd github-widgets
./scripts/install-omarchy.sh
```

## Controls

- **Left click** bar icon: toggle popup panel
- **Middle click** bar icon: force refresh
- **Right click** bar icon: open GitHub notifications in browser
- **Filter pill** inside popup: cycle `All` → `PRs` → `Issues` → `Unread`

## Development & Tests

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
omarchy plugin validate .
```

## Roadmap

Tracked via GitHub Issues:
- Impact Score weighting (meaningful PRs/reviews/docs over raw commit counts)
- Contribution categories (`Code`, `Reviews`, `Docs`, `Triage`, `Maintenance`)
- Cross-platform forge support (GitLab & Codeberg)
- Privacy controls & shareable Public Profile page
- Cross-distro Linux (Waybar/Polybar), macOS, and Windows support

## License

[MIT](LICENSE)
