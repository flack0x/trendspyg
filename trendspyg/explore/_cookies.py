"""The Explore cookie jar: be the same visitor in every run.

Why this exists (measured 2026-12-24): on an address Google considers busy it
refuses every visitor whose ``NID`` cookie is younger than about 75 seconds.
Each new process, and each fresh Chrome profile, starts with a new cookie. With
``cookies="disk"`` the cookie is kept in a small JSON file and presented again,
by either engine, so at most the first run has to wait for it to age.

Design choices:
- A cookie file, not a Chrome profile directory: no profile locking, so
  concurrent sessions are fine (last successful writer wins); trivial to wipe.
- Only ``google.com`` / ``trends.google.com`` cookies are kept.
- Written atomically (temp file + ``os.replace``) and, where the OS supports
  it, readable by the owner only.
- On by default since 2.0.0, off with ``cookies=False``. It is the anonymous
  cookie Google gives any visitor, not a login.
- Best-effort everywhere: a missing, corrupt or rejected jar never fails a
  fetch — the session just proceeds as a new visitor.
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Dict, List, Optional

from selenium import webdriver
from selenium.common.exceptions import WebDriverException

from ..archive import _default_db_path

_KEPT_DOMAIN_SUFFIX = "google.com"
_COOKIE_FIELDS = ("name", "value", "domain", "path", "secure", "httpOnly", "expiry")


def _default_cookie_path() -> str:
    """``TRENDSPYG_COOKIES`` env var, else ``explore_cookies.json`` beside the archive DB."""
    env = os.environ.get("TRENDSPYG_COOKIES")
    if env:
        return env
    return os.path.join(os.path.dirname(_default_db_path()), "explore_cookies.json")


def _load_cookies(path: str) -> List[Dict[str, Any]]:
    """Read the jar; ``[]`` if it is missing, unreadable or not a list of dicts."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [c for c in data if isinstance(c, dict) and "name" in c and "value" in c]


def _save_cookies(driver: webdriver.Chrome, path: str) -> int:
    """Persist the browser session's Google cookies; return how many were written."""
    try:
        return _write_jar(driver.get_cookies(), path)
    except WebDriverException:
        return 0


def _write_jar(raw: List[Dict[str, Any]], path: str) -> int:
    """Write the Google cookies among ``raw`` atomically; return how many were kept."""
    kept = [
        {k: c[k] for k in _COOKIE_FIELDS if k in c}
        for c in raw
        if str(c.get("domain", "")).lstrip(".").endswith(_KEPT_DOMAIN_SUFFIX)
    ]
    if not kept:
        return 0
    directory = os.path.dirname(path) or "."
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".explore_cookies-", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(kept, fh)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass  # not supported everywhere (Windows) — best-effort
        os.replace(tmp, path)
    except OSError:
        return 0
    return len(kept)


def _inject_cookies(driver: webdriver.Chrome, cookies: List[Dict[str, Any]]) -> int:
    """Add each saved cookie to the live session (must already be on a Google page).

    Returns how many were accepted; a cookie the driver rejects is skipped.
    """
    added = 0
    for cookie in cookies:
        try:
            driver.add_cookie(cookie)
            added += 1
        except (WebDriverException, KeyError, TypeError, ValueError):
            continue
    return added


def _forget_cookies(path: Optional[str] = None) -> bool:
    """Delete the jar. Returns True if a file was removed."""
    target = path or _default_cookie_path()
    try:
        os.remove(target)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False
