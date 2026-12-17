# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.


"""Settings that survive a restart."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from moneytor.persistence.preferences import Preferences, PreferencesStore


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    assert PreferencesStore(tmp_path / "prefs.json").load() == Preferences()


def test_round_trip(tmp_path: Path) -> None:
    store = PreferencesStore(tmp_path / "prefs.json")
    prefs = Preferences().with_tax_bracket("person1", "on2026-117045")
    store.save(prefs)
    assert store.load().tax_brackets == {"person1": "on2026-117045"}


def test_clearing_a_bracket(tmp_path: Path) -> None:
    prefs = (
        Preferences().with_tax_bracket("person1", "on2026-117045").with_tax_bracket("person1", None)
    )
    assert dict(prefs.tax_brackets) == {}


def test_preferences_are_immutable() -> None:
    prefs = Preferences(tax_brackets={"a": "b"})
    with pytest.raises(TypeError):
        prefs.tax_brackets["a"] = "c"  # type: ignore[index]


@pytest.mark.parametrize(
    "content", ["{not json", "[]", '{"tax_brackets": "x"}', '{"tax_brackets": {"p": 3}}']
)
def test_bad_files_never_stop_the_app(tmp_path: Path, content: str) -> None:
    path = tmp_path / "prefs.json"
    path.write_text(content, encoding="utf-8")
    assert dict(PreferencesStore(path).load().tax_brackets) == {}


def test_file_is_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "prefs.json"
    PreferencesStore(path).save(Preferences())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_require_password_round_trips_and_fails_closed(tmp_path) -> None:
    path = tmp_path / "p.json"
    store = PreferencesStore(path)
    store.save(Preferences(require_password=False))
    assert store.load().require_password is False
    # Keeps the choice when a bracket is set later.
    assert store.load().with_tax_bracket("p1", "k").require_password is False
    # Anything but an explicit false keeps the gate on.
    for raw in ('{"require_password": "no"}', '{"require_password": 0}', "{}", "not json"):
        path.write_text(raw, encoding="utf-8")
        assert store.load().require_password is True


def test_repoint_saves_to_the_new_file(tmp_path: Path) -> None:
    store = PreferencesStore(tmp_path / "a.json")
    store.repoint(tmp_path / "b.json")
    store.save(Preferences(require_password=False))
    assert not (tmp_path / "a.json").exists()
    assert PreferencesStore(tmp_path / "b.json").load().require_password is False
