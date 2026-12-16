"""Personal facts the appliers need, read from config.yaml (gitignored) so they
stay out of the code -- the repository is public.

profile.work_history: one entry per employer, matched by a lowercase fragment
of the company name the forms prefill:

    work_history:
      - match: globex          # current job: to is empty
        from: 01/2022
      - match: initech
        from: 11/2016
        to: 12/2021
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


def _month_year(text) -> tuple[int | None, int | None]:
    if not text:
        return None, None
    m, y = str(text).split("/")
    return int(m), int(y)


@lru_cache(maxsize=1)
def work_history() -> dict[str, tuple[int, int, int | None, int | None]]:
    """{company fragment: (from_month, from_year, to_month, to_year)}; to = None
    means 'I currently work here'. Empty if config.yaml has none."""
    try:
        prof = (yaml.safe_load(CONFIG.read_text()) or {}).get("profile", {}) or {}
    except Exception:
        return {}
    out = {}
    for e in prof.get("work_history") or []:
        out[str(e["match"]).lower()] = (*_month_year(e.get("from")), *_month_year(e.get("to")))
    return out
