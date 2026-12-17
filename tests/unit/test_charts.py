# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""Tests for Plotly chart HTML generation (Phase 7, no Qt)."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest

from moneytor.domain import Currency, Money
from moneytor.tax.fit import Income, TaxFit, TaxKind
from moneytor.ui.charts import (
    MODES,
    allocation_donut_html,
    chart_html,
    holdings_pie_html,
    sector_pie_html,
    slice_labels,
)
from moneytor.ui.theme.tokens import DARK
from moneytor.ui.viewmodels import AccountBucket, HoldingRow

CAD = Currency.CAD


def _row(  # pylint: disable=too-many-arguments
    symbol: str,
    value: str,
    allocation: str,
    sector: str = "",
    *,
    asset_class: str = "equity",
    quantity: str = "1",
    currency: Currency = CAD,
    cost: str | None = None,
    gap: Decimal | None = None,
    mix: tuple[tuple[AccountBucket, Decimal], ...] = (),
    kind: TaxKind | None = None,
) -> HoldingRow:
    price = Money.of("1", currency)
    paid = Money.of(cost, CAD) if cost is not None else None
    return HoldingRow(
        symbol=symbol,
        asset_class=asset_class,
        quantity=Decimal(quantity),
        value=Money.of(value, CAD),
        allocation=Decimal(allocation),
        sector=sector,
        unit_price_native=price,
        avg_cost_display=paid,
        high_52w_pct=gap,
        account_mix=mix,
        tax_fit=None if kind is None else TaxFit(kind=kind, income=Income()),
    )


def _rows() -> tuple[HoldingRow, ...]:
    return (
        _row("SHOP", "1200.50", "0.4", "Technology"),
        _row("VFV", "1800.25", "0.6", "Financials"),
    )


def test_html_contains_plotly_and_every_symbol() -> None:
    rows = (_row("SHOP", "1200", "0.4"), _row("VFV", "1800", "0.6"))
    html = allocation_donut_html(rows, DARK)
    assert "plotly" in html.lower()
    assert "SHOP" in html
    assert "VFV" in html
    assert len(html) > 1000  # inlined plotly.js -> substantial


def test_single_holding_renders() -> None:
    html = allocation_donut_html((_row("AAPL", "999", "1.0"),), DARK)
    assert "AAPL" in html


def test_holdings_pie_groups_small_positions_into_others() -> None:
    rows = (
        _row("BIG", "9000", "0.90"),
        _row("MID", "900", "0.09"),
        _row("TINY", "50", "0.005"),  # below 1% -> Others
        _row("DUST", "50", "0.005"),  # below 1% -> Others
    )
    html = holdings_pie_html(rows, DARK)
    assert "BIG" in html and "MID" in html
    assert "Others" in html
    assert "TINY" not in html and "DUST" not in html


def test_sector_pie_aggregates_by_sector() -> None:
    rows = (
        _row("AAPL", "100", "0.5", sector="Information Technology"),
        _row("MSFT", "100", "0.3", sector="Information Technology"),
        _row("XOM", "50", "0.2", sector="Energy"),
        _row("MYSTERY", "10", "0.0"),  # no sector -> Unknown
    )
    html = sector_pie_html(rows, DARK)
    assert "Information Technology" in html
    assert "Energy" in html
    assert "Unknown" in html


def test_sector_pie_groups_small_sectors_into_other() -> None:
    rows = (
        _row("A", "9800", "0.0", sector="Information Technology"),
        _row("B", "100", "0.0", sector="Energy"),  # 1% -> Other
        _row("C", "100", "0.0", sector="Utilities"),  # 1% -> Other
    )
    html = sector_pie_html(rows, DARK)
    assert "Information Technology" in html
    assert "Other" in html
    assert "Energy" not in html and "Utilities" not in html


def test_sector_pie_hover_counts_holdings() -> None:
    rows = (
        _row("SMALL", "100", "0.0", sector="Energy"),
        _row("BIG", "500", "0.0", sector="Energy"),
        _row("TINY", "10", "0.0", sector="Utilities"),  # < 2% -> Other
    )
    html = sector_pie_html(rows, DARK)
    assert '"customdata":["2 holdings","1 holding"]' in html
    assert "SMALL" not in html  # names are not listed


# --------------------------------------------------------------------------- #
# Figure height and privacy
# --------------------------------------------------------------------------- #


def test_donut_height_is_the_requested_one() -> None:
    # Plotly bakes a pixel height into the document, so the panel must be able
    # to ask for one that fits its card; a fixed height overflowed it. Regression
    # for a height parameter that was accepted and then silently ignored.
    html = holdings_pie_html(_rows(), DARK, height=150)
    assert re.search(r"height:150px", html)


@pytest.mark.parametrize("height", [90, 170, 420, 900])
@pytest.mark.parametrize("builder", [holdings_pie_html, sector_pie_html, allocation_donut_html])
def test_every_builder_honours_the_requested_height(builder, height: int) -> None:
    match = re.search(r"height:(\d+)px", builder(_rows(), DARK, height=height))
    assert match is not None
    assert match.group(1) == str(height)


def test_donut_displays_no_dollar_amounts() -> None:
    """Private mode must not be undone by a chart label or tooltip.

    Slices are sized by market value, so the numbers reach Plotly — but nothing
    *rendered* may show them: slice text is the symbol alone and the hover
    template is label plus percentage.
    """
    rows = _rows()
    html = holdings_pie_html(rows, DARK)

    # Plotly escapes the <br>, so match the serialised form.
    assert '"hovertemplate":"%{label}' in html
    assert "%{percent}" in html  # hover shows the share...
    assert "%{value}" not in html  # ...never the amount
    assert '"textinfo":"label"' in html  # slice text is the symbol alone
    # No human-readable currency string is rendered anywhere.
    for row in rows:
        assert row.value.format() not in html
        assert row.value.format(with_currency=False) not in html


def _portfolio() -> tuple[HoldingRow, ...]:
    mix = ((AccountBucket.TFSA, Decimal("1")),)
    return (
        _row(
            "SHOP",
            "500",
            "0.5",
            currency=Currency.USD,
            cost="20",
            gap=Decimal("0.02"),
            mix=mix,
            kind=TaxKind.GROWTH,
        ),
        _row("RY", "300", "0.3", cost="40", gap=Decimal("0.20"), kind=TaxKind.CDN_DIVIDEND),
        _row("CASH:USD", "100", "0.1", asset_class="cash", kind=TaxKind.CASH),
        _row("GIC1", "100", "0.1", asset_class="gic", cost="100", kind=TaxKind.GIC),
    )


def test_new_modes_are_in_the_selector_list() -> None:
    for name in (
        "Asset class",
        "Accounts",
        "Listing market",
        "Gain or loss",
        "52-week gap",
        "Income type",
        "Concentration",
    ):
        assert name in MODES


def test_listing_market_follows_the_quote_currency() -> None:
    html = chart_html("Listing market", _portfolio(), DARK)
    assert "United States" in html
    assert "Canada" in html
    assert "Cash USD" in html


def test_asset_class_keeps_gic_apart_from_equity() -> None:
    labels = slice_labels("Asset class", _portfolio())
    assert "Equity" in labels
    assert "GIC" in labels
    assert "Cash" in labels


def test_accounts_weight_each_holding_by_its_mix() -> None:
    rows = (
        _row(
            "RY",
            "100",
            "1",
            mix=(
                (AccountBucket.TFSA, Decimal("0.25")),
                (AccountBucket.RRSP, Decimal("0.75")),
            ),
        ),
    )
    html = chart_html("Accounts", rows, DARK)
    assert "RRSP" in html and "TFSA" in html


def test_gain_or_loss_compares_value_with_average_cost() -> None:
    rows = (
        _row("UP", "150", "0.5", cost="100"),
        _row("DOWN", "50", "0.5", cost="100"),
        _row("GIFT", "40", "0", cost=None),
    )
    assert set(slice_labels("Gain or loss", rows)) == {"In profit", "At a loss", "Cost unknown"}


def test_gap_buckets_use_the_52_week_distance() -> None:
    rows = (
        _row("NEAR", "10", "0.25", gap=Decimal("0.01")),
        _row("MID", "10", "0.25", gap=Decimal("0.10")),
        _row("FAR", "10", "0.25", gap=Decimal("0.40")),
        _row("CASH:CAD", "10", "0.25", asset_class="cash"),
    )
    labels = set(slice_labels("52-week gap", rows))
    assert labels == {"Near high", "Off 5-15%", "Off 30%+", "No high"}


def test_income_type_uses_the_tax_kind() -> None:
    labels = slice_labels("Income type", _portfolio())
    assert "Growth" in labels
    assert "Cdn dividend" in labels
    assert "Cash" in labels
    assert "GIC" in labels


def test_concentration_isolates_the_largest_name() -> None:
    rows = tuple(_row(symbol, "100", "0.1") for symbol in ("A", "B", "C", "D", "E", "F"))
    rows = (_row("BIG", "500", "0.5"), *rows)
    labels = slice_labels("Concentration", rows)
    assert labels[0] == "BIG"
    assert "Next 4" in labels
    assert "The rest" in labels


def test_every_new_chart_hides_dollar_amounts() -> None:
    rows = _portfolio()
    for mode in MODES:
        html = chart_html(mode, rows, DARK, height=180)
        assert "%{value}" not in html
        assert rows[0].value.format() not in html


# --------------------------------------------------------------------------- #
# Grouping helpers on odd rows
# --------------------------------------------------------------------------- #


def test_non_positive_rows_are_left_out_of_every_grouping() -> None:
    from moneytor.ui.charts import _accounts, _add

    rows = (_row("A", "100", "1.0", "Energy"), _row("DEBT", "-50", "0.0", "Energy"))
    totals: dict[str, Decimal] = {}
    _add(totals, "x", Decimal("0"))
    assert totals == {}
    assert _accounts(rows) == {"Unsplit": Decimal("100")}
    assert "1 holding" in sector_pie_html(rows, DARK)  # the debt row isn't counted


def test_cash_and_listing_labels_fall_back_sensibly() -> None:
    from moneytor.ui.charts import _cash_market, _listing_market

    usd_cash = _row("CASH", "10", "0.1", asset_class="cash", currency=Currency.USD)
    assert _cash_market(usd_cash) == "Cash USD"
    plain = HoldingRow(
        symbol="CASH",
        asset_class="cash",
        quantity=Decimal("1"),
        value=Money.of("1", Currency.CAD),
        allocation=Decimal("0"),
    )
    assert _cash_market(plain) == "Cash"
    no_price = HoldingRow(
        symbol="X",
        asset_class="equity",
        quantity=Decimal("1"),
        value=Money.of("1", Currency.CAD),
        allocation=Decimal("0"),
    )
    assert _listing_market(no_price) == "Unknown"


def test_gain_income_and_unknown_mode_labels() -> None:
    from moneytor.ui.charts import _gain_or_loss, _income_type, _totals_for

    free = _row("GIFT", "100", "1.0", cost="0")
    assert _gain_or_loss(free) == "Cost unknown"
    assert _income_type(free) == "Unknown"
    assert _totals_for("No such mode", (free,)) == {}


def test_concentration_with_none_or_one_holding() -> None:
    from moneytor.ui.charts import _concentration

    assert _concentration(()) == {}
    assert _concentration((_row("ONLY", "100", "1.0"),)) == {"ONLY": Decimal("100")}
