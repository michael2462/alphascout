"""PAPER-ONLY enforcement.

AlphaScout V1 must never talk to a live-money endpoint. This module is the single place that
decides whether a broker base URL is acceptable; it accepts exactly one value. There is no
override, flag, or environment switch, by design (spec section 3).
"""

from typing import Final

PAPER_BASE_URL: Final = "https://paper-api.alpaca.markets"


class LiveTradingRejectedError(ValueError):
    """Raised when anything other than the paper endpoint is configured."""


def assert_paper_url(url: str) -> str:
    """Return the normalized paper URL, or raise LiveTradingRejectedError.

    Only an exact match (optionally with one trailing slash) is accepted. Prefix, suffix,
    userinfo, port, case and path variations are all rejected rather than parsed, so that
    look-alike hosts cannot slip through URL-parsing edge cases.
    """
    normalized = url[:-1] if url.endswith("/") else url
    if normalized != PAPER_BASE_URL:
        raise LiveTradingRejectedError(
            "Only the Alpaca PAPER endpoint is permitted in AlphaScout V1; "
            "refusing to start with a different broker base URL."
        )
    return normalized
