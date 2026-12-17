# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""Application bootstrap: load credentials, build connectors, launch the cockpit."""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from PySide6.QtWidgets import QApplication

from moneytor.aggregation import (
    DEFAULT_SECTORS,
    EQUIVALENT_LISTINGS,
    AssetMap,
    SectorMap,
    apply_sector_map,
)
from moneytor.config.errors import ConfigError
from moneytor.config.logging import setup_logging
from moneytor.config.settings import (
    PersonCredentials,
    Settings,
    load_settings,
    read_app_password,
)
from moneytor.connectors import (
    Connector,
    MockConnector,
    QuestradeConnector,
    WealthsimpleConnector,
)
from moneytor.connectors.errors import ConnectorError
from moneytor.connectors.wealthsimple import OtpProvider
from moneytor.domain.enums import Institution
from moneytor.domain.models import Account, Person
from moneytor.fx.live import SnapshotFxProvider
from moneytor.persistence import SnapshotCache
from moneytor.persistence.preferences import PreferencesStore
from moneytor.persistence.storage import AppStorage, DataDirectoryUnavailable
from moneytor.persistence.token_store import TokenStore

from .main_window import MainWindow
from .otp import GuiOtpProvider
from .workers import ProgressFn

_LOG = logging.getLogger(__name__)

# Fallback USD->CAD used before the first fetch / when the rate API is offline.
_FALLBACK_USD_CAD = Decimal("1.36")

_FIXTURE = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "mock_accounts.json"
# Optional user-maintained ticker -> GICS sector overrides, layered over the
# bundled DEFAULT_SECTORS (both fill gaps the brokers leave).
_SECTOR_MAP_PATH = Path(".cache") / "sectors.json"
# Optional user-maintained groups of tickers that are one company, layered after
# the bundled EQUIVALENT_LISTINGS: [["CCO", "CCJ"], ...].
_LISTINGS_PATH = Path(".cache") / "listings.json"


def _load_sector_map(path: Path | None = None) -> SectorMap:
    """The bundled ticker->sector defaults, overlaid with the user's file.

    The user's entries win, so a wrong or outdated default can always be
    corrected locally without editing the package.
    """
    source = _SECTOR_MAP_PATH if path is None else path
    overrides: Mapping[str, str] = {}
    if source.exists():
        try:
            overrides = SectorMap.from_file(source).sectors
        except (OSError, ValueError) as exc:
            _LOG.warning("Ignoring invalid sector map %s: %s", source, exc)
    return SectorMap({**DEFAULT_SECTORS, **overrides})


def _load_asset_map(path: Path | None = None) -> AssetMap:
    """The bundled one-company-two-tickers groups, plus the user's own.

    The bundled groups come first, so a ticker the user lists again keeps its
    bundled grouping rather than being split off.
    """
    source = _LISTINGS_PATH if path is None else path
    groups: list[list[str]] = [list(g) for g in EQUIVALENT_LISTINGS]
    if source.exists():
        try:
            groups.extend(AssetMap.groups_from_file(source))
        except (OSError, ValueError) as exc:
            _LOG.warning("Ignoring invalid listing groups %s: %s", source, exc)
    return AssetMap.from_groups(groups)


def apply_configured_names(people: tuple[Person, ...], settings: Settings) -> tuple[Person, ...]:
    """Rename each person to the ``NAME`` configured for them in ``.env``.

    The snapshot cache stores whatever name was current when it was written, so
    without this a cached launch keeps showing the old one — a placeholder like
    "Person1" — until the next live fetch. People without a configured name,
    and the demo portfolio, are left as they are.
    """
    names = {creds.person_id: creds.name for creds in settings.people if creds.name}
    return tuple(
        replace(person, name=names[person.id]) if person.id in names else person
        for person in people
    )


def demo_people() -> tuple[Person, ...]:
    """Load the bundled mock portfolio as one or more demo people."""
    connector = MockConnector.from_fixture(Institution.QUESTRADE, _FIXTURE)
    connector.authenticate()
    accounts = connector.fetch_accounts()

    people_accounts: dict[str, list[Account]] = {}
    for account in accounts:
        people_accounts.setdefault(account.person_id, []).append(account)

    return tuple(
        Person(
            id=person_id,
            name=f"Demo {person_id.capitalize()}",
            accounts=tuple(person_accounts),
        )
        for person_id, person_accounts in sorted(people_accounts.items())
    )


def _connectors_for(
    creds: PersonCredentials,
    token_store: TokenStore,
    otp_provider: OtpProvider | None = None,
) -> list[Connector]:
    """Build the live connectors a person has credentials for."""
    connectors: list[Connector] = []
    if creds.questrade_refresh_token is not None:
        connectors.append(
            QuestradeConnector(
                person_id=creds.person_id,
                seed_refresh_token=creds.questrade_refresh_token.reveal(),
                token_store=token_store,
            )
        )
    if creds.wealthsimple_email is not None and creds.wealthsimple_password is not None:
        # Give the 2FA prompt this person's name + email so the user knows
        # which account the code is for.
        account_otp: OtpProvider | None = otp_provider
        if isinstance(otp_provider, GuiOtpProvider):
            account_otp = otp_provider.for_account(creds.display_name, creds.wealthsimple_email)
        connectors.append(
            WealthsimpleConnector(
                person_id=creds.person_id,
                email=creds.wealthsimple_email,
                password=creds.wealthsimple_password,
                otp_provider=account_otp,
                token_store=token_store,
            )
        )
    return connectors


def _fetch(creds: PersonCredentials, connector: Connector) -> tuple[Account, ...]:
    """Log in and fetch one person's accounts at one broker.

    A failure is re-raised as the same error type, prefixed with whose login it
    was: with two people at one broker, "Questrade rejected the refresh token"
    alone does not say which token to renew.
    """
    try:
        connector.authenticate()
        return connector.fetch_accounts()
    except ConnectorError as exc:
        institution = connector.institution.value.capitalize()
        raise type(exc)(f"{creds.display_name}'s {institution}: {exc}") from exc


def live_people(
    settings: Settings,
    token_store: TokenStore,
    otp_provider: OtpProvider | None = None,
    report: ProgressFn | None = None,
) -> tuple[Person, ...]:
    """Authenticate and fetch every configured person's accounts.

    Connector failures (auth/rate-limit/transport) propagate as ``ConnectorError``
    so the UI surfaces them via the error banner instead of crashing. Wealthsimple
    2FA is satisfied by ``otp_provider`` (a GUI prompt in the app).

    ``report(done, total, label)`` is called before each person/institution
    fetch (and once more on completion) so the UI can drive a loading bar. Every
    connector is built up front so ``total`` is known before the first network
    call.
    """
    # Flatten to (person, connector) jobs up front so the progress total is the
    # full count of fetches before any I/O begins.
    jobs = [
        (creds, connector)
        for creds in settings.people
        for connector in _connectors_for(creds, token_store, otp_provider)
    ]
    total = len(jobs)

    accounts_by_person: dict[str, list[Account]] = {}
    names = {creds.person_id: creds.display_name for creds in settings.people}
    seen: set[tuple[Institution, str]] = set()
    for done, (creds, connector) in enumerate(jobs):
        if report is not None:
            institution = connector.institution.value.capitalize()
            report(done, total, f"Fetching {creds.display_name} — {institution}")
        for account in _fetch(creds, connector):
            # A joint account shows up in both holders' logins with the same
            # number; counting it under each would double it in every total.
            key = (account.institution, account.id)
            if key in seen:
                _LOG.info("Skipping a %s account already loaded.", account.institution.value)
                continue
            seen.add(key)
            accounts_by_person.setdefault(creds.person_id, []).append(account)
    if report is not None:
        report(total, total, "Finalizing")

    return tuple(
        Person(id=person_id, name=names[person_id], accounts=tuple(accounts))
        for person_id, accounts in accounts_by_person.items()
        if accounts
    )


def _load_settings_safely() -> tuple[Settings, ConfigError | None]:
    """Load settings, or report why they could not be loaded.

    On a config error the app still opens — the user needs to see the message —
    but with no credentials, and with the password gate recovered on its own so
    a typo elsewhere in ``.env`` cannot open the portfolio unlocked.
    """
    try:
        return load_settings(), None
    except ConfigError as exc:
        _LOG.error("Invalid configuration: %s", exc)
        return Settings(app_password=read_app_password()), exc


def _follow_storage(
    storage: AppStorage,
    cache: SnapshotCache,
    token_store: TokenStore,
    window: MainWindow,
) -> None:
    """Point the open stores at the folder a move just switched to."""
    cache.repoint(storage.snapshot_path)
    token_store.repoint(storage.token_path)
    window.repoint_preferences(storage.preferences_path)


def run_app(argv: list[str] | None = None) -> int:
    """Create the QApplication, show the cockpit, and run the event loop."""
    app = QApplication.instance() or QApplication(argv or sys.argv)
    _window = build_window()  # held so the window lives as long as the event loop
    return app.exec()


def build_window() -> MainWindow:  # pylint: disable=too-many-statements
    """Wire settings, cache, connectors and the window; show it, and return it.

    Everything ``run_app`` does short of entering the event loop, so tests can
    drive real start-up end to end. Paths (``.env``, ``.cache/``) resolve
    against the working directory.

    Cold-starts from the snapshot cache when present (instant, offline). When
    credentials are configured in ``.env`` the Refresh button (and an automatic
    cold-start fetch) pulls live data through the real connectors; otherwise the
    app stays in demo mode with the bundled fixture.
    """
    settings, config_error = _load_settings_safely()
    # Configure logging with secret redaction before anything can log.
    setup_logging(settings.log_level, settings.secret_values())
    currency = settings.display_currency
    # Resumes an interrupted folder move before any store opens a file.
    storage = AppStorage()
    cache = SnapshotCache(storage.snapshot_path)
    token_store = TokenStore(storage.token_path)
    has_credentials = bool(settings.people)
    # Created on the GUI thread; its dialog is marshalled there when a worker
    # thread requests a 2FA code during a Wealthsimple login.
    otp_provider = GuiOtpProvider()
    # One provider instance, shared with the window and refreshed on every fetch
    # so USD<->CAD stays reasonably current without a live feed.
    provider = SnapshotFxProvider(_FALLBACK_USD_CAD)
    sector_map = _load_sector_map(storage.sectors_path)

    def loader(report: ProgressFn | None = None) -> tuple[Person, ...]:
        # A missing sync folder must not be recreated by a refresh.
        storage.ensure_available()
        if config_error is not None:
            # Never fall back to the demo portfolio here: it used to be fetched
            # and then saved over the user's real cache.
            raise config_error
        provider.refresh()  # off the UI thread, alongside the data fetch
        if not has_credentials:
            if report is not None:
                report(0, 1, "Loading demo portfolio")
            demo = apply_sector_map(demo_people(), sector_map)
            if report is not None:
                report(1, 1, "Loading demo portfolio")
            return demo  # demo data is never cached
        fetched = live_people(settings, token_store, otp_provider, report=report)
        fetched = apply_sector_map(fetched, sector_map)
        fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M")
        cache.save(fetched, currency, as_of=fetched_at, usd_cad=provider.usd_cad)
        return fetched

    # Build the cockpit empty and show it maximized first, so the password gate
    # below can lock the *same* window (a full-screen overlay) rather than a
    # separate dialog. No data is loaded until the app is unlocked.
    preferences = PreferencesStore(storage.preferences_path)
    window = MainWindow(
        people=(),
        provider=provider,
        display_currency=currency,
        loader=loader,
        asset_map=_load_asset_map(storage.listings_path),
        preferences=preferences,
        password=None if settings.app_password is None else settings.app_password.reveal(),
    )
    storage.add_listener(lambda: _follow_storage(storage, cache, token_store, window))
    window.attach_storage(storage)
    otp_provider.parent_widget = window  # center the 2FA dialog on the window
    window.closing.connect(otp_provider.cancel)
    if config_error is not None:
        window.banner.show_message(
            f"There is a problem in your .env file: {config_error} "
            "Fix it and restart MoneyTor. Refresh is off until then."
        )
    # Open filling the screen; the resize() in MainWindow is the restored-down size.
    window.showMaximized()

    def load_data() -> None:
        try:
            storage.ensure_available()
        except DataDirectoryUnavailable as exc:
            current = window.banner.message
            text = str(exc) if not current else f"{current} {exc}"
            window.banner.show_message(text)
            return
        if storage.startup_warning and not window.banner.message:
            window.banner.show_message(storage.startup_warning)
        # Re-apply the sector overrides on cached loads too — the cache predates
        # any edits to sectors.json, and brokers that omit sectors (Wealthsimple)
        # would otherwise stay "Unknown" until the next live fetch.
        cached = cache.load()
        if cached is not None:
            # Value cached prices at the rate they were fetched with, not the
            # built-in placeholder: the two only agree by coincidence.
            if cached.usd_cad is not None:
                provider.use_rate(cached.usd_cad)
            people = apply_configured_names(cached.people, settings)
            window.show_cached(apply_sector_map(people, sector_map), cached.as_of)
        elif not has_credentials and config_error is None:
            window.set_people(apply_sector_map(demo_people(), sector_map))
        # With credentials but no cache, fetch live immediately (off-thread, with
        # the loading state and error banner) so the user sees real data on launch.
        if has_credentials and cached is None:
            window.reload_data()

    # Gate the cockpit behind the configured password (MONEYTOR_APP_PASSWORD) as a
    # full-window lock overlay; data loads only once unlocked. Unset = no gate.
    # The user may switch the start-up gate off in Settings; Log out still locks.
    if settings.app_password is not None and preferences.load().require_password:
        overlay = window.lock(settings.app_password.reveal())
        overlay.unlocked.connect(load_data)
        overlay.cancelled.connect(window.close)
    else:
        load_data()

    return window
