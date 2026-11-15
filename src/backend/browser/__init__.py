"""Collaborative browser backend.

Handles page inspection, source clipping, work sync, and bounded agent stepping.
"""

from src.backend.browser.service import (
    BrowserActionType,
    BrowserAgentModelOutput,
    BrowserClipRequest,
    BrowserConnectWorkRequest,
    BrowserElement,
    BrowserFetchError,
    BrowserHistoryEntry,
    BrowserInspectRequest,
    BrowserService,
    BrowserSnapshot,
    BrowserStepRequest,
    BrowserStepResponse,
    BrowserUrlError,
    normalize_browser_url,
    parse_browser_html,
)

__all__ = [
    "BrowserActionType",
    "BrowserAgentModelOutput",
    "BrowserClipRequest",
    "BrowserConnectWorkRequest",
    "BrowserElement",
    "BrowserFetchError",
    "BrowserHistoryEntry",
    "BrowserInspectRequest",
    "BrowserService",
    "BrowserSnapshot",
    "BrowserStepRequest",
    "BrowserStepResponse",
    "BrowserUrlError",
    "normalize_browser_url",
    "parse_browser_html",
]
