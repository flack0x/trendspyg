"""Which region codes Google answers, taken from Google's own two lists (new in 2.0.0).

The Trending Now paths (RSS and the full list) cover 125 countries and 1,013
sub-regions; Explore covers those and 2,543 more: every other country, the US
metro areas (``US-NY-501``) and further sub-regions. ``_regions.json`` holds
both lists as Google served them on 2026-12-24; the weekly live check compares
them with Google's current ones.
"""

from __future__ import annotations

import difflib
import json
import os
from functools import lru_cache
from typing import Any, Dict, FrozenSet, List, Tuple

from .exceptions import InvalidParameterError

_ALIASES = {"UK": "GB"}


@lru_cache(maxsize=1)
def _load() -> Tuple[Dict[str, str], FrozenSet[str]]:
    path = os.path.join(os.path.dirname(__file__), "_regions.json")
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    return data["explore"], frozenset(data["trending"])


def region_names(explore: bool = False) -> Dict[str, str]:
    """``{code: English name}`` for the Trending Now regions, or all of Explore's."""
    names, trending = _load()
    return dict(names) if explore else {code: names[code] for code in sorted(trending)}


def _similar(geo: str, codes: Dict[str, str]) -> List[str]:
    """Up to five likely codes for a mistyped code or a region's name."""
    if geo in _ALIASES:
        return [_ALIASES[geo]]
    by_name: Dict[str, str] = {}
    for code, name in codes.items():
        by_name.setdefault(name.upper(), code)
    found = [by_name[name] for name in difflib.get_close_matches(geo, by_name, n=3, cutoff=0.8)]
    found += difflib.get_close_matches(geo, codes, n=5, cutoff=0.6)
    return list(dict.fromkeys(found))[:5]


def _validate(geo: Any, explore: bool) -> str:
    if not isinstance(geo, str):
        raise InvalidParameterError(
            f"geo must be a region code string such as 'US' or 'GB-ENG' (got {geo!r})."
        )
    code = geo.strip().upper()
    names, trending = _load()
    if code in names and (explore or code in trending):
        return code
    if code in names:
        raise InvalidParameterError(
            f"Google publishes no Trending Now list for '{code}' ({names[code]}). "
            "Keyword analysis (the Explore functions) does cover it."
        )
    message = f"Invalid geo code '{geo}'."
    similar = _similar(code, names if explore else region_names())
    if similar:
        listed = ", ".join(f"{match} ({names[match]})" for match in similar)
        message += f" Did you mean one of: {listed}?"
    listed_codes = names if explore else trending
    countries = sum("-" not in item for item in listed_codes)
    message += (
        f"\n\nAvailable: {countries} countries (US, GB, DE, ...) and "
        f"{len(listed_codes) - countries:,} sub-regions (US-CA, GB-ENG, ...). "
        f"trendspyg.regions.region_names({'explore=True' if explore else ''}) lists them."
    )
    raise InvalidParameterError(message)


def validate_geo(geo: Any) -> str:
    """The upper-case code of a Trending Now region, or ``InvalidParameterError``."""
    return _validate(geo, explore=False)


def validate_explore_geo(geo: Any) -> str:
    """The upper-case code of an Explore region; ``""`` and ``None`` mean worldwide."""
    if geo is None or (isinstance(geo, str) and not geo.strip()):
        return ""
    return _validate(geo, explore=True)
