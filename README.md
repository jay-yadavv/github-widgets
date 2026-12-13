# GitHub Widgets

A lightweight GitHub contributions heatmap and PR/issue notification widget for the [Omarchy](https://omarchy.org) top bar.

![GitHub Widgets Omarchy Preview](docs/omarchy-preview.png)

## Features

- **Theme-matched 24-week heatmap** + Today, 7d, and streak stats
- **Focused notifications**: Participating PRs & issues (Open, Draft, Merged, Closed) without CI noise
- **Rate-limit friendly**: Conditional `ETag` polling (`304 Not Modified`) and TTL caching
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

## Roadmap

Tracked via GitHub Issues: Impact Score, contribution categories, GitLab & Codeberg, privacy controls, public profile page, and cross-platform Go CLI (Linux, macOS, Windows).

## License

[MIT](LICENSE)
