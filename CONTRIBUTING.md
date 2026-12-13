# Contributing

Pull requests and issues are welcome.

## Development Setup

```bash
git clone https://github.com/jay-yadavv/github-widgets.git
cd github-widgets
python3 -m unittest discover -s tests -p "test_*.py" -v
```

If you are testing on Omarchy:

```bash
omarchy plugin validate .
omarchy agent look plugin .
```

## Guidelines

- Keep `fetch_github.py` dependency-free (Python 3 standard library only).
- Use `textFormat: Text.PlainText` on all QML `Text` items that display external data.
- Validate all external URLs before opening them with `xdg-open`.
- Add unit tests under `tests/` for any new parsing or filtering behavior.
