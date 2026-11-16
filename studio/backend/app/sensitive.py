"""Deterministic scan for explicit wording (workflows/sensitive_terms.json), the backstop that keeps
confidential text from reaching a hosted model even when the local model's own check misses it."""
from __future__ import annotations

import functools
import json
import re

from . import config

TERMS_PATH = config.BACKEND_DIR / "workflows" / "sensitive_terms.json"


@functools.lru_cache(maxsize=1)
def _pattern() -> re.Pattern[str]:
    terms = json.loads(TERMS_PATH.read_text())["terms"]
    parts = [re.escape(t[:-1]) + r"[\w-]*" if t.endswith("*") else re.escape(t) for t in terms]
    return re.compile(r"(?<![\w-])(?:" + "|".join(parts) + r")(?![\w-])", re.I)


def hits(text: str) -> list[str]:
    """The distinct listed terms found in `text`, lower-cased."""
    return sorted({m.group(0).lower() for m in _pattern().finditer(text or "")})
