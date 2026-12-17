<p align="center">
  <img src="docs/images/logo.png" alt="MoneyTor logo" width="420">
</p>

# MoneyTor

Your family's whole portfolio on one screen.

MoneyTor connects to **Wealthsimple** and **Questrade**, merges everyone's
holdings into a single view, converts it all to one currency, and shows it on a
dashboard with charts and exportable reports.

- Runs entirely on your computer — it talks to your brokers and an exchange-rate
  API, and to no MoneyTor server, because there isn't one
- Multiple people, multiple accounts (TFSA, RRSP, Margin, GIC…)
- Merges the same stock held across different accounts and exchanges
- CAD ⇄ USD conversion, always with exact decimals
- PDF and Markdown reports
- Dark and light themes

> Developers: see [`DEVELOPERS_README.md`](./DEVELOPERS_README.md).

---

## The dashboard

![MoneyTor dashboard](docs/images/app_screenshot.png)

| Area | What it shows |
| --- | --- |
| **KPI cards** (left) | Total value, annual dividends, GIC interest, income, holdings count, top position |
| **Charts** (center) | Two panels. Each one switches on its own among holdings, sectors, asset class, account type, listing market, gain or loss, distance from the 52-week high, income type, and concentration. Hover a sector slice to see how many holdings are in it |
| **Holdings table** (bottom) | Every position merged across accounts, with allocation %, 52-week high distance, price, average price paid, a pie of which account types hold it, its tax fit, and a chart icon that opens the price chart in a second tab when stockanalysis.com has one. Columns fit the window. Long sector names are shortened (hover for the full name) |
| **Sidebar** (left) | Toggle people and accounts on and off |
| **Search** (above the table, Ctrl+F) | Type to find holdings by symbol or name. To search one column, type `column: value`, e.g. `sector: health`. Combine filters: `sector: energy class: etf`. Columns: symbol, name, sector, class, accounts, tax fit |
| **⚙ Settings** (top right) | Grouped in tabs down the left: theme, private mode, start at login, password on launch, income range for taxes, backup folder, export |

### Reading the numbers

- **Top bar:** when the data was fetched, and the USD/CAD rate used
  - `Updated 14:05 · USD/CAD 1.3987` — live data
  - `Cached data from 2026-10-14 21:03 — Refresh for live prices` — the last
    fetch, shown instantly on launch. Prices may be out of date
  - `(estimate)` after the rate — no real rate yet; press Refresh
- **Cash** has its own rows (`CASH:CAD`, `CASH:USD`), so the table always adds
  up to the total. Margin debt shows as a negative cash row
- **Avg Paid** is what you paid per share, from your broker's records
  - `—` — your broker has no cost on record (common for transferred-in shares)
  - `*` — only some shares have a cost on record; hover for details
- **Joint accounts** that both of you can log in to are counted once
- Exported reports carry the data's own date, marked `(cached)` when it is

### The Accounts pie

Each row's pie shows how that holding splits across account types, by value:

| Colour | Account type |
| --- | --- |
| 🟢 Green | TFSA |
| 🔵 Blue | RRSP (including spousal) |
| 🟠 Amber | FHSA |
| 🟣 Violet | Margin & Cash (non-registered) |
| ⚪ Grey | Other (RESP, LIRA, RRIF, managed, anything unrecognised) |

- Hover a pie for the exact split; hover the column header for the key
- Click the header to group rows by their main account type
- It follows the sidebar — untick an account and the pies update

### The Tax fit column

How each holding's income is taxed, and how much a registered account
(TFSA, RRSP, FHSA) would save on it.

- **Set it up:** ⚙ Settings → **Taxes** → pick each person's taxable income
  range. Until you do, the column only names the kind of income
- **What it shows:**
  - `Cdn dividend · High` — the kind of income, and how much sheltering it is
    worth: **High** (saves 1%+ of its value a year), **Medium** (0.4%+), **Low**
  - `US dividend · High · RRSP` — US dividends lose 15% everywhere except an RRSP
  - `GIC · Cdn div > 2.28%` — the Canadian dividend yield that would beat this
    GIC after tax, **in the account it's held in**
  - `Yield unknown` — the broker didn't send a dividend yield (most
    Wealthsimple holdings, for now)
- **Hover** for the reasoning: the yearly tax in each account type, and the
  estimated tax as held today. Private mode hides the dollar amounts
- **Each person's own range applies to their accounts.** Tax rates are Ontario
  2026, federal + provincial
- **It prices income only** (interest, dividends). Capital gains depend on
  future growth and when you sell, so they're explained, not estimated
- The choice is saved in the data folder (`preferences.json`). Background:
  [Which account for which investment](docs/research/which-account-for-which-investment.md)

### Why are the numbers hidden behind `••••••`?

That screenshot has **private mode** on — a privacy screen for when someone is
looking over your shoulder.

- Hides every dollar figure: total value, dividends, GIC interest, income, and each holding's shares and market value
- Leaves the safe context visible: allocation %, sectors, prices, the account pies
- Turning it **on** is instant; turning it **off** needs your password

---

## Install

MoneyTor uses [**uv**](https://docs.astral.sh/uv/), which installs Python for
you. You don't need Python already.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

<details>
<summary>Windows (PowerShell)</summary>

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```
</details>

Then:

```bash
git clone https://github.com/raminrasoulinezhad/MoneyTor.git moneytor
cd moneytor
uv sync
```

---

## Set up your accounts

Your credentials live in a `.env` file that never leaves your computer.

```bash
cp .env.example .env
```

Open `.env` and fill it in.

**App settings**

| Key | What it does |
| --- | --- |
| `MONEYTOR_DISPLAY_CURRENCY` | Currency everything is shown in — `CAD` or `USD` |
| `MONEYTOR_LOG_LEVEL` | How chatty the logs are — `INFO` is fine |
| `MONEYTOR_APP_PASSWORD` | Password asked on launch. Leave blank for no lock. To skip it on launch but keep **Log out**, untick *Ask for my password when MoneyTor opens* in ⚙ Settings → Startup (that needs the password once) |

**Accounts** — one block per person. Replace `PERSON1` with a short name like
`ALEX`. Add as many people as you like.

```dotenv
# Wealthsimple
MONEYTOR__PERSON1__WEALTHSIMPLE_EMAIL=you@example.com
MONEYTOR__PERSON1__WEALTHSIMPLE_PASSWORD=your-password

# Questrade — App Hub → Register a personal app → copy the refresh token
MONEYTOR__PERSON1__QUESTRADE_REFRESH_TOKEN=your-refresh-token
```

- A person can have Wealthsimple, Questrade, or both
- Add `MONEYTOR__PERSON1__NAME=Alex` to show a real name instead of "Person1"
- Wealthsimple may text you a 2FA code on first connection — MoneyTor will ask for it
- 🔒 **Never share `.env`.** It holds real passwords. It is already gitignored

No credentials? MoneyTor still opens, using a demo portfolio.

---

## Run

```bash
uv run python src/main.py
```

### Optional: a desktop icon (Linux)

```bash
./scripts/install-desktop.sh
```

Press **Super** and type "MoneyTor", or double-click the desktop icon.

To remove the launchers later:

```bash
./scripts/install-desktop.sh --uninstall
```

It lists what it will delete and asks first — add `-y` to skip the prompt. Only
the launchers go; MoneyTor, your `.env`, and your cached data stay put.

Prefer MoneyTor to open by itself? Tick **Open MoneyTor when I log in** in
⚙ Settings — it works on Linux, macOS, and Windows, and unticking removes it.
The app still starts locked, so logging in doesn't expose your portfolio.

---

## A synced copy of your data

MoneyTor keeps its files on this computer, in a private `.cache` folder, until
you choose somewhere else.

⚙ Settings → **Backup** → **Choose folder…** and pick a folder that MEGA,
Google Drive, or any other sync app already watches. MoneyTor asks before
moving anything. It copies each file, checks the copy, and only then removes
the original. A spare copy stays in `.cache/backups`.

What moves: the portfolio snapshot, preferences, your sector and listing
files, saved reports, and the brokerage refresh tokens the app needs to
reconnect. New reports default to a `reports` folder inside it.

Leave the setting unset and nothing leaves `.cache`. If that folder is later
unplugged or not synced, MoneyTor stops and does not create a second copy.
**Keep on this computer** moves everything back.

---

## Fixing a wrong sector

Sectors come from your broker, but Wealthsimple reports almost none, so MoneyTor
ships a built-in ticker → sector table to fill the gaps. The order is:

1. What your broker says
2. What the other broker says, if you hold the same stock there
3. Your own `sectors.json`
4. MoneyTor's built-in table

To fill a missing sector, create `sectors.json` in the data folder. That folder is `.cache` until you set a backup folder in Settings. Your entries beat MoneyTor's built-in table, but not a sector a broker already reports:

```json
{
  "CVE": "Energy",
  "ATH": "Energy"
}
```

- Use the plain ticker — `CVE` also covers `CVE.TO`
- Keep share-class and unit suffixes in full — `TECK.A`, `CAR.UN`
- Stick to the 11 GICS sector names, or `Bullion`, `Crypto`, `Commodities`. Any other name, such as `Index` for broad-market ETFs, shows up as its own sector
- Changes apply on the next launch; no need to refetch

Cash, GICs, bullion, and crypto are bucketed automatically and ignore this file.

---

## One company, two tickers

A stock listed in Canada and the US under the **same** ticker (`AEM` and
`AEM.TO`) already shows as one row. When the tickers differ, MoneyTor merges
the ones it knows about into a single row:

| Company | Shown as | Also includes |
| --- | --- | --- |
| Cameco | `CCO` | `CCJ` |
| Fortuna Mining | `FVI` | `FSM` |
| Altius Minerals | `ALS` | `ATUSF` |
| West Red Lake Gold | `WRLG` | `WRLGF` |

- Hover the symbol to see which tickers were merged
- Searching either ticker finds the row
- Price shows in the first ticker's currency; Avg Paid covers both

To add your own, create `listings.json` in the data folder — the first ticker in each group
is the one shown:

```json
[
  ["ABX", "B"]
]
```

⚠️ **Only merge listings that are the same share, one for one.** Merging adds
up share counts, so it is wrong for a US ADR traded at a ratio (often a `…Y`
ticker) or a Canadian CDR. To check a pair: the Canadian price ÷ the US price
should equal today's USD/CAD rate.

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `command not found: uv` | Restart your terminal after installing uv |
| Login fails or asks for a code | Wealthsimple 2FA — enter the texted code when prompted |
| "Could not refresh: Sam's Questrade: …" | That person's Questrade token expired — paste a new one into `.env` |
| "There is a problem in your .env file" | Fix the key it names and restart. Your data stays as it was; Refresh is off until then |
| A person won't load | They need *either* a Questrade token *or* both a Wealthsimple email **and** password |
| Values won't unhide | Private mode needs `MONEYTOR_APP_PASSWORD` — the same one used on launch |
| A holding shows the wrong sector | Add it to `sectors.json` in the data folder — see [Fixing a wrong sector](#fixing-a-wrong-sector) |
| "The backup folder … is not available" | The synced folder is unplugged or not finished syncing. Reconnect it. MoneyTor will not write a second copy |

---

## Further reading

- [Which account for which investment](docs/research/which-account-for-which-investment.md)
  — how TFSA, RRSP, spousal RRSP, FHSA and regular accounts are taxed, and what
  belongs where

---

## License

[Apache License 2.0](LICENSE) · Copyright (c) 2026 Seyedramin Rasoulinezhad ·
see [NOTICE](NOTICE)
