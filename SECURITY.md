# Security Policy

## Reporting a Vulnerability

Please report security issues privately through GitHub Security Advisories on `jay-yadavv/github-widgets` instead of opening a public issue.

## Security Practices

- All QML text sinks use `Text.PlainText` to avoid rich-text markup injection.
- External URLs are validated against `https://github.com/` before invoking `xdg-open`.
- API requests rely on local `gh` CLI authentication and never write tokens into `state.json`.
