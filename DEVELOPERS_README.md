# MoneyTor — developer guide

Financial aggregation cockpit for Canadian brokerages. See
[`README.md`](./README.md) to install and run it; this file covers the code.

---

## Commands

```bash
uv sync                       # create venv + install deps
uv run python src/main.py     # launch the app

uv run pytest                 # tests
uv run pytest --cov           # tests with coverage
uv run ruff check --fix       # lint + autofix
uv run ruff format            # format
uv run mypy src               # type-check
uv run pylint src/            # deep lint
uv run pre-commit run -a      # everything the hooks enforce
```

Qt needs a display. Headless (CI, SSH):
`QT_QPA_PLATFORM=offscreen uv run pytest`.

---

## Layout

```
src/
  main.py                GUI entrypoint
  moneytor/
    config/              .env loader, typed settings, log redaction
    domain/              Person, Account, Holding, Money, Currency
    connectors/          Wealthsimple, Questrade, mock + error types
    fx/                  currency conversion
    aggregation/         pure transforms: normalize, merge, roll up
    tax/                 tax brackets and the Tax fit column (pure)
    reporting/           PDF / Markdown exporters
    persistence/         snapshot cache, token store, backup folder
    ui/                  PySide6 widgets, theme, view-models
    autostart.py         launch-at-login (XDG / LaunchAgent / HKCU Run)
    formatting.py        quantity, sector and asset-class labels
tests/
  unit/                  pure logic
  integration/           connectors and GUI
  e2e/                   real start-up against a throwaway .env and cache
  fixtures/              demo portfolio for the mock connector and demo mode
scripts/                 launcher and desktop-entry installer
packaging/               desktop entry and icon
docs/                    screenshots and research notes
.claude/skills/          repo-maintenance skill for Claude Code
```

---

## Architecture

Data flows one way. Nothing skips a layer, and nothing below the UI imports Qt.

```
connectors ─┐
            ├─▸ aggregation (pure) ─▸ view-models ─▸ PySide6 UI
fx ─────────┘
```

- **Functional core, imperative shell** — money math is pure and total; I/O, network, and Qt live at the edges
- **`Decimal` everywhere** for money. Never `float`
- **Frozen dataclasses** for domain models
- **Connectors return domain models**, never raw payloads, and raise `ConnectorError` subclasses rather than network exceptions
- **The UI imports view-models**, never connectors. Two exceptions: `ui/app.py`
  wires connectors to the window, and `main_window.py` catches `ConnectorError`
  to show its message

---

## Conventions

- Explicit type hints. `Any` only with a comment saying why
- No bare `except`. Catch specific exceptions, log context, never crash the GUI
- Secrets only via `.env` through `config/` — never hardcoded, never logged
  (`config/logging.py` redacts them)
- Every `.py` and `.sh` file carries the Apache-2.0 SPDX header; the
  `insert-license` hook maintains it

---

## Versioning

`src/moneytor/__init__.py` holds `__version__` and is the **only** place the
version lives — `pyproject.toml` reads it from there. Bump it per semver:

| Bump | When |
| --- | --- |
| major | breaking change |
| minor | new feature |
| patch | fix |

---

## Testing

- Unit tests for pure code; integration tests against fixtures and a mock connector
- Real credentials are never needed — and never in CI
- GUI tests run offscreen via `pytest-qt`; `conftest.py` sets `QT_QPA_PLATFORM`
- Autostart tests write to `tmp_path` and a fake registry, so they never touch
  your real login session
- End-to-end tests call `ui.app.build_window()` — everything `run_app` does
  except the event loop — in a temporary working directory, so they exercise
  the real `.env`, cache and password gate without touching yours
- `test_invariants.py` checks rules that must hold for any portfolio (the table
  adds up to the total, allocations sum to one, …) across 25 random ones
- A hung test (a thread waiting on a dialog nobody answers) stalls the run;
  wrap ad-hoc runs in `timeout 300`
- Coverage must stay at 99% or more (`fail_under` in `pyproject.toml`); what
  is left untested is defensive guards that cannot trigger in a test run
- Tests never reach a broker or the internet, except one check that
  stockanalysis.com still publishes chart pages; it skips when offline
- Fake a Qt class through the module that imports it
  (`monkeypatch.setattr(module, "QApplication", Fake)`), never by patching an
  attribute on the real class: pytest-qt shares it, and every later test breaks

---

## CI

Two workflows, both on push and pull request:

| Workflow | Runs |
| --- | --- |
| `ci.yml` | `ruff check`, `ruff format --check`, `mypy src`, `pylint --fail-under=10`, the pre-commit hooks (except gitleaks), and `pytest --cov` on Python 3.12 and 3.14 |
| `secret-scan.yml` | `gitleaks` over the full git history |

- **3.12 and 3.14** are the ends of the supported range — the floor from
  `requires-python` and what `uv` resolves to by default
- `uv sync --locked` fails the build if `uv.lock` has drifted from
  `pyproject.toml`
- `pylint --fail-under=10` turns its floating score into a real gate: `src/` is
  at 10.00, so any new warning fails the build
  - Check its **exit code** locally, not the score: it can print `10.00/10`
    and still exit non-zero. Piping it through `tail` hides that

---

## Security

- `.env` is gitignored; `.env.example` is the committed template
- `gitleaks` runs as a pre-commit hook **and** over full history in CI
  (`.github/workflows/secret-scan.yml`) — a local hook can be skipped, CI cannot
- No secrets in fixtures, snapshots, logs, or reports
