# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""Plotly chart generation for the dashboard.

Pure functions returning self-contained HTML (Plotly.js embedded inline so the
desktop app needs no network). Kept Qt-free for unit-testing.

Note: Plotly requires plain ``float`` inputs. Converting ``Decimal`` amounts to
``float`` here is safe because it is *display-only* — no financial arithmetic
happens on these values (CLAUDE.md's Decimal rule applies to calculations).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal

import plotly.graph_objects as go

from moneytor.ui.theme.tokens import ThemeTokens
from moneytor.ui.viewmodels import HoldingRow

# Names shown in each chart panel's selector, in menu order.
MODES: tuple[str, ...] = (
    "Holdings",
    "Sectors",
    "Asset class",
    "Accounts",
    "Listing market",
    "Gain or loss",
    "52-week gap",
    "Income type",
    "Concentration",
)

# A pleasant categorical palette anchored on the emerald accent.
_PALETTE = [
    "#10b981",
    "#3b82f6",
    "#f59e0b",
    "#ef4444",
    "#8b5cf6",
    "#14b8a6",
    "#ec4899",
    "#84cc16",
]

# Slices below these fractions of the total are grouped into a catch-all.
_HOLDINGS_THRESHOLD = Decimal("0.01")  # holdings pie: < 1% -> "Others"
_SECTOR_THRESHOLD = Decimal("0.02")  # sector pie: < 2% -> "Other"
_UNKNOWN_SECTOR = "Unknown"

# Plotly needs a pixel height; the panel passes its own so the figure cannot
# overflow the card. This default only applies to direct callers.
DEFAULT_CHART_HEIGHT = 170


def _donut_html(
    labels: Sequence[str],
    values: Sequence[Decimal],
    tokens: ThemeTokens,
    height: int = DEFAULT_CHART_HEIGHT,
    details: Sequence[str] | None = None,
) -> str:
    """Render a donut chart from parallel label/value sequences as full HTML.

    Only positive slices are drawn: a pie cannot show a negative share, and a
    margin-debt cash line would otherwise distort every other slice.
    ``details``, parallel to ``labels``, adds an extra hover line per slice.
    """
    extra = details if details is not None else [""] * len(labels)
    slices = [
        (label, value, detail)
        for label, value, detail in zip(labels, values, extra, strict=True)
        if value > 0
    ]
    hover = "%{label}<br>%{percent}"
    if details is not None:
        hover += "<br>%{customdata}"
    figure = go.Figure(
        data=[
            go.Pie(
                labels=[label for label, _, _ in slices],
                values=[float(value) for _, value, _ in slices],
                customdata=[detail for _, _, detail in slices],
                hole=0.5,
                marker={"colors": _PALETTE, "line": {"color": tokens.surface, "width": 2}},
                # Symbol-only labels drawn on the slices keep the pie large;
                # the percentage is still available on hover.
                textinfo="label",
                textposition="inside",
                insidetextorientation="horizontal",
                textfont={"color": "white", "size": 13},
                hovertemplate=hover + "<extra></extra>",
                sort=False,
            )
        ]
    )
    figure.update_layout(
        paper_bgcolor=tokens.surface,
        plot_bgcolor=tokens.surface,
        font={"color": tokens.text, "family": tokens.font_family},
        showlegend=False,
        margin={"t": 8, "b": 8, "l": 8, "r": 8},
        height=height,
    )
    return figure.to_html(
        include_plotlyjs="inline",
        full_html=True,
        config={"displayModeBar": False, "responsive": True},
    )


def allocation_donut_html(
    rows: Sequence[HoldingRow], tokens: ThemeTokens, height: int = DEFAULT_CHART_HEIGHT
) -> str:
    """Donut of allocation by symbol (every holding shown individually)."""
    return _donut_html([r.symbol for r in rows], [r.value.amount for r in rows], tokens, height)


def _grouped(
    totals: dict[str, Decimal], threshold: Decimal, other_label: str
) -> tuple[list[str], list[Decimal]]:
    """Order slices by value desc, rolling those under ``threshold`` into one.

    Non-positive totals (margin debt) are left out first: summed into the
    catch-all they would cancel real holdings out of it.
    """
    totals = {k: v for k, v in totals.items() if v > 0}
    grand = sum(totals.values(), Decimal("0"))
    cutoff = grand * threshold
    kept = sorted(
        ((k, v) for k, v in totals.items() if grand == 0 or v >= cutoff),
        key=lambda kv: kv[1],
        reverse=True,
    )
    other = sum((v for v in totals.values() if grand > 0 and v < cutoff), Decimal("0"))
    labels = [k for k, _ in kept]
    values = [v for _, v in kept]
    if other > 0:
        labels.append(other_label)
        values.append(other)
    return labels, values


def holdings_pie_html(
    rows: Sequence[HoldingRow], tokens: ThemeTokens, height: int = DEFAULT_CHART_HEIGHT
) -> str:
    """Donut by symbol, grouping holdings under 1% of the portfolio into 'Others'."""
    totals: dict[str, Decimal] = {row.symbol: row.value.amount for row in rows}
    labels, values = _grouped(totals, _HOLDINGS_THRESHOLD, "Others")
    return _donut_html(labels, values, tokens, height)


def sector_pie_html(
    rows: Sequence[HoldingRow], tokens: ThemeTokens, height: int = DEFAULT_CHART_HEIGHT
) -> str:
    """Donut by GICS sector ('Unknown' when missing), sectors under 2% as 'Other'.

    Hovering a slice shows how many holdings it contains.
    """
    labels, values = _grouped(_sector_totals(rows), _SECTOR_THRESHOLD, "Other")
    kept = set(labels)
    counts: dict[str, int] = {}
    for row in rows:
        if row.value.amount > 0:
            sector = row.sector or _UNKNOWN_SECTOR
            key = sector if sector in kept else "Other"
            counts[key] = counts.get(key, 0) + 1
    details = [_holdings_count(counts.get(label, 0)) for label in labels]
    return _donut_html(labels, values, tokens, height, details)


def _holdings_count(count: int) -> str:
    return f"{count} holding" if count == 1 else f"{count} holdings"


# A move smaller than this versus cost is "about flat" (cash, and rounding).
_FLAT = Decimal("0.005")

# Chart labels. Fixed income stays separate from cash: the table folds the two
# together, but an allocation chart is where that difference matters.
_ASSET_LABELS = {
    "equity": "Equity",
    "etf": "ETF/Index",
    "cash": "Cash",
    "gic": "GIC",
    "fixed_income": "Fixed income",
    "crypto": "Crypto",
    "other": "Other",
}


def _add(totals: dict[str, Decimal], key: str, amount: Decimal) -> None:
    if amount > 0:
        totals[key] = totals.get(key, Decimal("0")) + amount


def _by_row(rows: Sequence[HoldingRow], key_of: Callable[[HoldingRow], str]) -> dict[str, Decimal]:
    """Sum market value by ``key_of(row)``. Non-positive rows are left out."""
    totals: dict[str, Decimal] = {}
    for row in rows:
        _add(totals, key_of(row), row.value.amount)
    return totals


def _asset_class(row: HoldingRow) -> str:
    return _ASSET_LABELS.get(row.asset_class, row.asset_class.replace("_", " ").title())


def _accounts(rows: Sequence[HoldingRow]) -> dict[str, Decimal]:
    """Value split by the account-type mix already on each row."""
    totals: dict[str, Decimal] = {}
    for row in rows:
        amount = row.value.amount
        if amount <= 0:
            continue
        if not row.account_mix:
            _add(totals, "Unsplit", amount)
            continue
        for bucket, share in row.account_mix:
            _add(totals, bucket.value, amount * share)
    return totals


def _cash_market(row: HoldingRow) -> str:
    """Cash split by the currency named in a ``CASH:USD`` symbol."""
    if row.symbol.startswith("CASH:") and ":" in row.symbol:
        return "Cash " + row.symbol.split(":", 1)[1]
    if row.unit_price_native is not None:
        return "Cash " + row.unit_price_native.currency.value
    return "Cash"


def _listing_market(row: HoldingRow) -> str:
    """Where the position is quoted, from its price currency.

    This is the listing venue, not the company's home country. That country
    is not in the data.
    """
    if row.asset_class == "cash" or row.symbol.startswith("CASH:"):
        return _cash_market(row)
    price = row.unit_price_native
    if price is None:
        return "Unknown"
    return {"USD": "United States", "CAD": "Canada"}.get(price.currency.value, price.currency.value)


def _gain_or_loss(row: HoldingRow) -> str:
    """In profit, at a loss, flat, or cost unknown — versus average cost."""
    cost_price = row.avg_cost_display
    if cost_price is None or row.quantity == 0:
        return "Cost unknown"
    cost = cost_price.amount * row.quantity
    if cost <= 0:
        return "Cost unknown"
    change = (row.value.amount - cost) / cost
    if change > _FLAT:
        return "In profit"
    if change < -_FLAT:
        return "At a loss"
    return "About flat"


def _gap_bucket(row: HoldingRow) -> str:
    """How far the price sits under its 52-week high. ``high_52w_pct`` is that gap."""
    gap = row.high_52w_pct
    if gap is None:
        return "No high"
    if gap <= Decimal("0.05"):
        return "Near high"
    if gap <= Decimal("0.15"):
        return "Off 5-15%"
    if gap <= Decimal("0.30"):
        return "Off 15-30%"
    return "Off 30%+"


def _income_type(row: HoldingRow) -> str:
    if row.tax_fit is None:
        return "Unknown"
    return row.tax_fit.kind.value


def _concentration(rows: Sequence[HoldingRow]) -> dict[str, Decimal]:
    """Largest holding, the next few, and everything else."""
    ordered = sorted(
        (row for row in rows if row.value.amount > 0),
        key=lambda row: row.value.amount,
        reverse=True,
    )
    totals: dict[str, Decimal] = {}
    if not ordered:
        return totals
    top, *rest = ordered
    _add(totals, top.symbol, top.value.amount)
    nxt, tail = rest[:4], rest[4:]
    if nxt:
        label = "Next 4" if tail else f"Next {len(nxt)}"
        _add(totals, label, sum((row.value.amount for row in nxt), Decimal("0")))
    if tail:
        _add(totals, "The rest", sum((row.value.amount for row in tail), Decimal("0")))
    return totals


def _sector_totals(rows: Sequence[HoldingRow]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for row in rows:
        _add(totals, row.sector or _UNKNOWN_SECTOR, row.value.amount)
    return totals


_ROW_KEYS: dict[str, Callable[[HoldingRow], str]] = {
    "Asset class": _asset_class,
    "Listing market": _listing_market,
    "Gain or loss": _gain_or_loss,
    "52-week gap": _gap_bucket,
    "Income type": _income_type,
}


def _totals_for(mode: str, rows: Sequence[HoldingRow]) -> dict[str, Decimal]:
    if mode == "Accounts":
        return _accounts(rows)
    if mode == "Concentration":
        return _concentration(rows)
    key_of = _ROW_KEYS.get(mode)
    if key_of is None:
        return {}
    return _by_row(rows, key_of)


def slice_labels(mode: str, rows: Sequence[HoldingRow]) -> list[str]:
    """Slice names for ``mode``, largest first. Used by the headless summary."""
    labels, _values = _grouped(_totals_for(mode, rows), Decimal("0"), "Other")
    return labels


def chart_html(
    mode: str,
    rows: Sequence[HoldingRow],
    tokens: ThemeTokens,
    height: int = DEFAULT_CHART_HEIGHT,
) -> str:
    """The donut for a selector mode. Unknown modes fall back to holdings."""
    if mode == "Sectors":
        return sector_pie_html(rows, tokens, height)
    if mode == "Holdings" or mode not in MODES:
        return holdings_pie_html(rows, tokens, height)
    labels, values = _grouped(_totals_for(mode, rows), Decimal("0"), "Other")
    return _donut_html(labels, values, tokens, height)
