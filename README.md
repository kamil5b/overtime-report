# overtime-report

A Claude skill that turns GitHub activity outside working hours (commits, pull requests, review
requests, reviews and comments) into a plain-language Markdown Overtime Report. Read-only.

## Requirements

Python 3.8+ and the [GitHub CLI](https://cli.github.com/), signed in with `gh auth login`.

## Install as a Claude Code skill

```bash
git clone https://github.com/kamil5b/overtime-report ~/.claude/skills/overtime-report
```

## Run the script directly

```bash
python3 scripts/overtime_report.py --repo=owner/app,other-org/api --timezone=+7
```

| Option | Default |
|---|---|
| `--repo`, `--repository` | required, `owner/repo` |
| `--users` | everyone |
| `--timezone` | `0` (UTC) |
| `--start-date` / `--end-date` | yesterday / today |
| `--work-start-at` / `--work-end-at` | `10:00` / `18:00` |
| `--work-days` | `mon-fri` |

## Limits

It shows when activity reached GitHub, not hours worked. It does not know holidays, leave or
overtime approvals. Reports name individuals, so keep them private.
