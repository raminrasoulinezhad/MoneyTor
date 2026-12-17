# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""Choices made in Settings that should survive a restart.

Stored as a small JSON file next to the snapshot cache. A missing, corrupt or
unexpected file yields the defaults rather than an error: preferences are a
convenience, never a reason for the app not to start.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType

from ._private_file import write_private

DEFAULT_PREFERENCES_PATH = Path(".cache") / "preferences.json"
_VERSION = 1


@dataclass(frozen=True)
class Preferences:
    """Everything the user has chosen in Settings that is kept."""

    # Person id -> chosen tax-bracket key (see moneytor.tax.rates). Tax is
    # personal, so each person picks their own; absent means not chosen yet.
    tax_brackets: Mapping[str, str] = field(default_factory=dict)
    # Ask for the app password at start-up. Only an explicit False turns it off.
    require_password: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "tax_brackets", MappingProxyType(dict(self.tax_brackets)))

    def with_tax_bracket(self, person_id: str, bracket_key: str | None) -> Preferences:
        """A copy with ``person_id``'s bracket set, or cleared when None."""
        brackets = dict(self.tax_brackets)
        if bracket_key is None:
            brackets.pop(person_id, None)
        else:
            brackets[person_id] = bracket_key
        return replace(self, tax_brackets=brackets)


class PreferencesStore:
    """Reads and writes :class:`Preferences` as owner-only JSON."""

    def __init__(self, path: str | Path = DEFAULT_PREFERENCES_PATH) -> None:
        self._path = Path(path)

    def repoint(self, path: str | Path) -> None:
        """Read and write ``path`` from now on. Does not move the file."""
        self._path = Path(path)

    def load(self) -> Preferences:
        """The saved preferences, or defaults if there are none usable."""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return Preferences()
        if not isinstance(data, dict):
            return Preferences()
        brackets = data.get("tax_brackets")
        if not isinstance(brackets, dict):
            brackets = {}
        return Preferences(
            tax_brackets={
                str(person): str(key)
                for person, key in brackets.items()
                if isinstance(person, str) and isinstance(key, str)
            },
            # Fail closed: anything but an explicit false keeps the password gate.
            require_password=data.get("require_password") is not False,
        )

    def save(self, preferences: Preferences) -> None:
        """Persist ``preferences``, atomically and owner-only."""
        data = {
            "version": _VERSION,
            "tax_brackets": dict(preferences.tax_brackets),
            "require_password": preferences.require_password,
        }
        write_private(self._path, json.dumps(data, indent=2))
