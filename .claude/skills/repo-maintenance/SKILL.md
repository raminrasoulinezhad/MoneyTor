---
name: repo-maintenance
description: Runs a maintenance pass on the MoneyTor repo - audits first (gates, CI, privacy, dead code, house rules, tests, stale docs, dependencies), then applies small verified fixes that never change app behaviour. Use when asked to clean up, tidy, solidify, or maintain the repo, hunt dead code or stale docs, or prepare a release.
---

# MoneyTor repo maintenance

Leave the repo **green, no bigger, and truthful**. Maintenance never changes
what the app does: a fix that changes behaviour is a feature or bug fix, and
goes to the owner as a finding instead.

Copy this checklist into your reply and tick it as you go:

```
- [ ] 0. Ground rules read
- [ ] 1. Baseline recorded (local gates + CI)
- [ ] 2. Audit done, read-only (lanes A-G)
- [ ] 3. Findings ranked and shown to the owner
- [ ] 4. Approved fixes applied, one theme per commit, gates green after each
- [ ] 5. Final gates, version bump, privacy scan, report
```

## 0. Ground rules

- **Audit before you touch anything.** Steps 1-3 change no tracked file. If a
  command rewrites one anyway, run `git diff --stat`, restore exactly those
  files with `git checkout -- <file>`, and record it as a finding.
- **The repo is public and holds a real family's finances.** Nothing private
  may enter a tracked file, a commit message, or your report (see lane A).
- **Never without the owner's explicit yes:** delete a tracked file, rewrite
  history, push, upgrade a dependency across a major version, change CI or
  pre-commit config, remove a setting users may have in `.env`, or touch
  `.env`, `HANDOFF.md`, `.handoff/`, or the data folder (`.cache/` or the
  synced folder named in `.cache/storage.json`).
- **Scanner output is evidence, not permission.** Confirm each hit by reading
  the code and grepping every usage (`src/`, `tests/`, `scripts/`, `packaging/`, docs).
- **Prefer deleting to adding.** No new modules, helpers, or dependencies
  during maintenance. Run one-off tools with `uv run --with <tool>`, so they
  see the project's own packages and versions.
- Read `CLAUDE.md` and `DEVELOPERS_README.md` first; they are the rules this
  pass enforces. `HANDOFF.md` (local only) records open and settled decisions;
  don't re-ask what it records as decided.
- Never run commands that install, launch the GUI, or write outside the repo
  (`install-desktop.sh`, `src/main.py`). Check those by reading them.

## 1. Baseline

Run the gates exactly as below, matching CI, and record the results:

```bash
git status --short --branch && git log -5 --oneline
gh run list -L 3                                   # is main already red in CI?
uv sync --locked
uv run ruff check
uv run ruff format --check
uv run mypy src
uv run pylint src/ --fail-under=10 ; echo "pylint exit=$?"   # the exit code is the gate, not the score
timeout 300 uv run pytest -q --cov --cov-report=term:skip-covered --durations=10
uv run pre-commit run -a --show-diff-on-failure    # may rewrite files: see step 0
```

Record HEAD, each gate's result, test count, total coverage, the slowest
tests, and any warnings. A red gate is a **T1 finding**: finish the read-only
audit, then fix it first in step 4.

## 2. Audit (read-only)

Write every finding as
`[lane] file:line - what - evidence - proposed fix - tier`.

### A. Privacy and secrets

Never print a private value. Print only counts and file paths, and mask
anything you must show: `sed "s/$word/<NAME>/Ig"`.

- Nothing private is tracked. This must print nothing:
  `git ls-files | grep -E '^(\.env$|HANDOFF\.md$|\.handoff/|\.cache/|\.coverage$)|moneytor-report\.'`
- Untracked files are either meant to be committed or ignored:
  `git status --porcelain --ignored`. `git check-ignore -v <path>` shows which
  rule applies, including the user's global ignore file.
- Real names: split each `MONEYTOR__PERSONn__NAME` in `.env` into words of 3+
  letters and count whole-word hits, printing paths only:
  `git ls-files -z | xargs -0 grep -ilwF -- "$word"` and
  `git log --all --format=%B | grep -ciwF -- "$word"`.
  The author's name in copyright headers and `pyproject.toml` is expected.
- Any other `.env` value (emails, tokens, the app password), as counts only:
  ```bash
  grep -vE '^\s*(#|$)' .env | while IFS= read -r l; do v=${l#*=}; [ ${#v} -ge 6 ] && \
    echo "${l%%=*}: files=$(git ls-files -z | xargs -0 grep -lF -- "$v" | wc -l) history=$(git log --all -p | grep -cF -- "$v")"; done
  ```
- Real balances and holdings can't be checked without reading the data
  folder, so don't. Instead, check that fixtures and tests use round,
  made-up numbers and that the demo data (`tests/fixtures/`) is obviously fake.
- Code that prints or logs emails, account ids, or balances (`scripts/`,
  `_LOG.` calls with account data).
- Images in `docs/` show demo or private-mode data only. Look at them.
- Branches on GitHub: `git ls-remote --heads origin`. Local `origin/*`
  refs may be stale; `git fetch --prune` before trusting `git branch -r`.
- Secrets in history: gitleaks is a Go binary, not on PyPI, so `uvx` can't
  fetch it. Use the copy pre-commit built:
  `$(ls ~/.cache/pre-commit/*/golangenv-*/bin/gitleaks | head -1) git --no-banner`
  (step 1's pre-commit run
  covers only the working tree). The permission system may block this or
  `git fetch --prune`; if so, list it under "needs the owner" rather than
  working around the block.

### B. Dead code and debt
- `uv run --with vulture vulture src tests --min-confidence 60`, then confirm
  each hit with a grep. Qt slots, signal handlers, `__all__` exports, and pytest
  fixtures are common false positives
- Commented-out code and debug prints: `uv run ruff check --select ERA,T20`
- Modules nothing imports; test helpers no test uses; scripts under `scripts/`
  that neither docs nor `packaging/` nor `src/` mention
- `scripts/*.py` type-check: `uv run mypy scripts` (the `mypy src` gate never
  sees them, so they rot)
- Settings parsed in `config/settings.py` that nothing downstream reads
- Every `shortcut:` comment: is its limit still true and still worth it?

### C. House rules (from CLAUDE.md)
- `float` on money outside display-only chart and pixel code:
  `grep -rn "float(" src`
- Bare `except:`, or broad `except Exception` that neither re-raises nor logs
  a reason. Cleanup followed by a bare `raise` is fine
- `Any` without a comment justifying it: `grep -rn "Any\b" src`
- Layer leaks:
  - Qt imported outside `src/moneytor/ui/`
  - `connectors` imported from `ui/` other than `ui/app.py`, the composition root
  - I/O (`open`, `read_text`, `httpx`) in `domain/`, `aggregation/`, `tax/`, or
    `fx/` other than `fx/live.py`, which fetches rates by design
- Colours outside the theme: `grep -rnE "#[0-9a-fA-F]{6}\b|QColor\(|rgba\(" src | grep -v ui/theme/`
- Design numbers in CLAUDE.md (padding, radius) match `ui/theme/tokens.py`

### D. Tests
- Coverage is held at 99% by `fail_under` in `pyproject.toml`. A new gap is a
  finding; money math, connectors, and `persistence/` matter most. Don't chase
  defensive guards that cannot trigger
- A test that needs the internet must skip when offline, not fail
- Tests that touch the network: `grep -rnE "urlopen|httpx\.|requests\.|socket" tests`
- Tests that assert nothing, are skipped, use `importorskip` on a declared
  dev dependency, or duplicate another test
- The slowest tests from step 1's `--durations`

### E. Docs tell the truth
- Commands in `README.md` and `DEVELOPERS_README.md` exist and take the flags
  shown. Verify by reading the script or running `--help`
- The layout tree in `DEVELOPERS_README.md` matches `src/`, `tests/`, and top-level folders
- Features added since the README last changed are in it:
  `git log --oneline $(git log -1 --format=%h -- README.md)..HEAD`
- `.env.example` keys = keys `config/settings.py` reads = keys documented in the README
- `TODO.md`: drop items that are done, fix its version line
- Internal links and image paths resolve

### F. Dependencies
- Unused or undeclared: `uv run --with deptry deptry src` (plain `uvx deptry`
  can't see the project's packages and reports false positives)
- Outdated: `uv lock --upgrade --dry-run`. Report; don't upgrade
- Pre-commit hook versions (`.pre-commit-config.yaml` revs) match `uv.lock`
- The licence hook keeps `--allow-past-years`, or every header is flagged
  on New Year

### G. Repo hygiene
- Junk on disk that nothing creates any more (`git status --ignored`). Report it; don't delete
- Stale local branches merged into `main`: `git branch --merged main`
- CI runs the same gates as step 1

## 3. Rank and ask

Sort the findings into tiers and show them to the owner before fixing anything:

| Tier | What | Default |
| --- | --- | --- |
| T1 | Red gate or CI; privacy or secret exposure | Fix first; ask before any history rewrite |
| T2 | Docs that state something false; broken house rule | Fix |
| T3 | Dead code, unused settings or deps, stale TODOs, test gaps | Fix once usage is confirmed |
| T4 | Style, refactors, upgrades, config changes | List only, unless the owner asks |

Mark each finding **fix now** or **needs a decision** (anything in the
"never without a yes" list). If the owner asked for an audit, stop here. If
they asked you to clean up, show the list and go straight on with the
fix-now items; only the needs-a-decision items wait for their answer.

## 4. Fix

- One theme per commit (e.g. "remove dead code", "docs match the code").
- After each fix run `uv run ruff check && uv run mypy src` and the tests
  nearest the change. Run the full baseline before each commit. Red means
  revert that fix, not patch around it.
- A deletion must be preceded by a grep that shows no remaining use.
- A pylint design limit (`too-many-*`) is fixed by moving code, not by a
  disable. Check that the fix doesn't trip a neighbouring limit
  (fewer public methods can mean more locals in the caller).
- Renaming a placeholder (a person id, a ticker): grep that the new name is
  unused first, or two test people collapse into one.
- In tests, fake a Qt class through the module that imports it, never by
  patching the real class: pytest-qt shares it and later tests break.
- A justifying comment on an import goes at the end of that line. A comment
  line inside the import block breaks ruff's import sorting.
- Commit message: one plain sentence saying what changed and why, ending
  with a period. If the hooks reformat files, re-add them and commit again.

**Red flags: stop and rethink if you are**
- writing more lines than you delete
- creating new files (other than a test that pins a fix)
- changing a test's expected value to make it pass
- silencing a linter without a one-line reason next to the silence
- touching behaviour the owner can see in the app

## 5. Finish

1. Full baseline again; compare with step 1. Coverage must not drop; the test
   count may drop only by tests deleted as dead or duplicate.
2. Bump the patch version in `src/moneytor/__init__.py` and
   `tests/unit/test_smoke.py`, then `uv sync --reinstall-package moneytor`.
3. Privacy scan of everything outgoing, counts only. Keep the name-word
   check and the `.env` value check as two separate loops; one combined
   loop is easy to get wrong:
   ```bash
   d=$(git diff origin/main..HEAD); m=$(git log origin/main..HEAD --format=%B)
   grep -E '^MONEYTOR__PERSON[0-9]+__NAME=' .env | cut -d= -f2- | tr -d '"' | tr ' ' '\n' | \
     awk 'length>=3' | sort -u | nl | while read i w; do
     echo "name-word$i: diff=$(printf %s "$d" | grep -ciwF -- "$w") msg=$(printf %s "$m" | grep -ciwF -- "$w")"; done
   ```
   Then lane A's `.env` value loop over the same `$d` and `$m`. Short values
   such as `CAD` match harmlessly; judge each by its key name, never by
   printing it.
4. Report to the owner: baseline vs final numbers, commits made, findings left
   for their decision. **Ask before pushing.** After a push, check
   `gh run list -L 2` until CI is green.

## Stop when
- every fix-now finding is fixed or reverted,
- the gates and CI are green, and
- the remaining findings are written down for the owner.
