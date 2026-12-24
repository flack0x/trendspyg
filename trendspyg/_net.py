"""The proxy, if any, that the current call's plain HTTP requests go through (new in 2.0.0).

Without one, ``requests`` follows the ``HTTPS_PROXY`` / ``HTTP_PROXY``
environment variables as usual. Chrome is never given a proxy, so whoever sets
one here must not fall back to the browser.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Dict, Iterator, Optional

_proxy: "ContextVar[Optional[str]]" = ContextVar("trendspyg_proxy", default=None)


@contextmanager
def through(proxy: Optional[str]) -> Iterator[None]:
    """Send this block's plain requests through ``proxy`` (``None`` changes nothing)."""
    token = _proxy.set(proxy)
    try:
        yield
    finally:
        _proxy.reset(token)


def proxies() -> Optional[Dict[str, str]]:
    """The ``proxies=`` argument for ``requests``."""
    proxy = _proxy.get()
    return {"http": proxy, "https": proxy} if proxy else None
