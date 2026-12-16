"""Indeed India jobs collector.

Search results are server-rendered and paginated with start=0,10,20... Each
card carries the job key (data-jk) and, for jobs applied to on Indeed itself,
an "Easily apply" badge. The 'Easily apply' search filter has no URL form we
could find (2026-12), so the badge is read off each card instead. The job
page (viewjob?jk=...) has no stable hooks around the description, so its
text is taken from the "Full job description" heading onwards.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from playwright.sync_api import Page

from .browser import first_attr, first_text, human_scroll, pause
from .db import Store
from .selectors import INDEED as S

BASE = "https://in.indeed.com"


def build_url(search: dict, page_no: int = 1) -> str:
    params = {"q": search["keywords"]}
    if search.get("location"):
        params["l"] = search["location"]
    if search.get("posted_within_days"):
        params["fromage"] = str(search["posted_within_days"])
    if search.get("sort_by_date", True):
        params["sort"] = "date"
    if page_no > 1:
        params["start"] = str((page_no - 1) * 10)
    return f"{BASE}/jobs?{urlencode(params)}"


def _card(link):
    """The card element around a title link (the <li>, else the link itself)."""
    card = link.locator("xpath=ancestor::li[1]")
    return card if card.count() else link


_PER_YEAR = {"year": 1, "annum": 1, "month": 12, "week": 52, "day": 260, "hour": 2080}


def salary_max_lpa(text: str | None) -> float | None:
    """Top of a salary range as lakhs per annum: '₹20,000 - ₹25,000 a month' -> 3.0,
    '₹10,00,000 a year' -> 10.0. None if there's no ₹ amount."""
    if not text:
        return None
    amounts = [float(a.replace(",", "")) for a in re.findall(r"₹\s*([\d,]+(?:\.\d+)?)", text)]
    if not amounts:
        return None
    period = re.search(r"\b(year|annum|month|week|day|hour)", text, re.I)
    factor = _PER_YEAR[period.group(1).lower()] if period else 1
    return max(amounts) * factor / 100_000


def _description(text: str) -> str | None:
    i = text.find("Full job description")
    if i < 0:
        return None
    body = text[i + len("Full job description"):].strip()
    # Footer boilerplate that follows every description.
    for marker in ("\nReport job", "\nHiring Lab", "\n© 20"):
        j = body.find(marker)
        if j > 0:
            body = body[:j]
    return body.strip() or None


def _fetch_detail(page: Page, url: str) -> tuple[str | None, bool | None]:
    """(description, easy_apply) from the job page; easy_apply is None if unknown."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        pause(2.5, 4.5)
        text = page.inner_text("body", timeout=5000)
    except Exception:
        return None, None
    if "Apply on company site" in text:
        easy = False
    elif re.search(r"\bApply now\b|\bEasily apply\b", text):
        easy = True
    else:
        easy = None
    return _description(text), easy


def collect(
    page: Page,
    store: Store,
    search: dict,
    max_jobs: int = 50,
    fetch_descriptions: bool = True,
) -> dict:
    label = search.get("name", search["keywords"])
    easy_only = search.get("easy_apply_only", True)
    min_lpa = search.get("min_salary_lpa")
    new_count = dupe_count = external_count = low_pay_count = 0
    page_no = 1
    pending: list[dict] = []
    seen_keys: set[str] = set()

    # --- pass 1: harvest the result list ---
    while len(pending) + dupe_count < max_jobs:
        page.goto(build_url(search, page_no), wait_until="domcontentloaded", timeout=60_000)
        pause(3, 5.5)
        if "secure.indeed.com/auth" in page.url:
            # Confirmed 2026-12-15: page 2+ redirects to sign-in when logged out.
            print(f"  [{label}] Indeed wants a sign-in for page {page_no} -- stopping this "
                  f"search here (log in to Indeed in the bot's browser to get more pages)")
            break
        human_scroll(page, steps=5)

        links = page.locator(S["job_card_link"][0])
        count = links.count()
        if not count:
            print(f"  [{label}] no cards on page {page_no} -- end of results "
                  f"(or selectors need updating in selectors.py)")
            break
        print(f"  [{label}] page {page_no}: {count} cards")

        for i in range(count):
            if len(pending) + dupe_count >= max_jobs:
                break
            link = links.nth(i)
            jk = link.get_attribute("data-jk", timeout=1000)
            card = _card(link)
            try:
                card_text = card.inner_text(timeout=2000)
            except Exception:
                card_text = ""
            # Cards with no visible text are placeholders, not jobs.
            if not jk or jk in seen_keys or not card_text.strip():
                continue
            seen_keys.add(jk)
            if store.seen("indeed", jk):
                dupe_count += 1
                continue
            easy = "Easily apply" in card_text
            if easy_only and not easy:
                external_count += 1
                continue
            salary = next((ln for ln in card_text.splitlines() if "₹" in ln), None)
            top = salary_max_lpa(salary)
            # Most cards show no pay; only a stated range below the floor is skipped.
            if min_lpa and top is not None and top < min_lpa:
                low_pay_count += 1
                continue
            pending.append(
                {
                    "source": "indeed",
                    "external_id": jk,
                    "url": f"{BASE}/viewjob?jk={jk}",
                    "title": first_attr(card, S["card_title"], "title")
                             or first_text(card, S["card_title"]),
                    "company": first_text(card, S["card_company"]),
                    "location": first_text(card, S["card_location"]),
                    "salary": salary,
                    "easy_apply": easy,
                    "description": first_text(card, S["card_snippet"]),
                    "search_query": label,
                }
            )

        if not page.locator(S["next_page"][0]).count():
            break
        page_no += 1
        pause(4, 8)

    if external_count:
        print(f"  [{label}] skipped {external_count} 'Apply on company site' job(s)")
    if low_pay_count:
        print(f"  [{label}] skipped {low_pay_count} job(s) paying under {min_lpa} LPA")

    # --- pass 2: open each job page for the full description ---
    for job in pending:
        if fetch_descriptions:
            full, easy = _fetch_detail(page, job["url"])
            if full:
                job["description"] = full
            if easy is not None:
                job["easy_apply"] = easy
            pause(3, 6)
        if easy_only and not job["easy_apply"]:
            continue
        store.upsert_job(job)
        new_count += 1
        flag = "EA" if job["easy_apply"] else "EX"
        print(f"    + [{flag}] {(job['title'] or '?')[:48]:48} | {(job['company'] or '?')[:28]}")

    return {"new": new_count, "duplicates": dupe_count}
