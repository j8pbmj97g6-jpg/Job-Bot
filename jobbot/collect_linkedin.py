"""LinkedIn jobs collector.

Walks a saved search, clicks each result card to load the detail pane,
and stores title / company / location / full description in SQLite.

Only jobs marked Easy Apply are worth collecting if your applier targets
LinkedIn's in-platform flow -- set easy_apply_only in config.
"""

from __future__ import annotations

from urllib.parse import urlencode

from playwright.sync_api import Page

from .browser import first_attr, first_text, human_scroll, pause
from .db import Store
from .selectors import LINKEDIN as S

# LinkedIn moved job search to /jobs/search-results/ (Nov 2026). The new page
# ignores a free-text `location=`; it needs LinkedIn's numeric geoId, so map
# the config's location strings here (or set `geo_id:` on a search).
BASE = "https://www.linkedin.com/jobs/search-results/"
RESULTS_PER_PAGE = 25
GEO_IDS = {
    "bengaluru, karnataka, india": "105214831",
    "chennai, tamil nadu, india": "106888327",
    "hyderabad, telangana, india": "105556991",
    "pune, maharashtra, india": "114806696",  # Pune District
    "mumbai, maharashtra, india": "106164952",
    "delhi, india": "106187582",
    "gurugram, haryana, india": "115884833",
    "noida, uttar pradesh, india": "104869687",
    "india": "102713980",
}

# New-layout card: the outer element carrying componentkey
# "job-card-component-ref-<jobId>" (an inner copy repeats the key).
CARD_KEY_PREFIX = "job-card-component-ref-"

# LinkedIn's filter params, mapped to readable config keys
WORKPLACE = {"onsite": "1", "remote": "2", "hybrid": "3"}
POSTED_WINDOW = {"day": "r86400", "week": "r604800", "month": "r2592000"}
JOB_TYPE = {"fulltime": "F", "parttime": "P", "contract": "C", "internship": "I"}
EXPERIENCE = {
    "internship": "1",
    "entry": "2",
    "associate": "3",
    "mid-senior": "4",
    "director": "5",
}


def build_url(search: dict, start: int = 0) -> str:
    params = {"keywords": search["keywords"], "start": start}
    if search.get("location"):
        params["location"] = search["location"]
    geo = search.get("geo_id") or GEO_IDS.get((search.get("location") or "").strip().lower())
    if geo:
        params["geoId"] = geo
    elif search.get("location"):
        print(f"  !! no geoId for location {search['location']!r} -- LinkedIn will use "
              f"whatever location it last remembered; add it to GEO_IDS or set geo_id")
    if search.get("easy_apply_only", True):
        params["f_AL"] = "true"
    if search.get("posted_within"):
        params["f_TPR"] = POSTED_WINDOW.get(search["posted_within"], "r604800")
    if search.get("workplace"):
        params["f_WT"] = ",".join(
            WORKPLACE[w] for w in search["workplace"] if w in WORKPLACE
        )
    if search.get("job_type"):
        params["f_JT"] = ",".join(
            JOB_TYPE[j] for j in search["job_type"] if j in JOB_TYPE
        )
    if search.get("experience"):
        params["f_E"] = ",".join(
            EXPERIENCE[e] for e in search["experience"] if e in EXPERIENCE
        )
    return f"{BASE}?{urlencode(params)}"


def _card_job_id(card) -> str | None:
    try:
        key = card.get_attribute("componentkey", timeout=1000) or ""
        if key.startswith(CARD_KEY_PREFIX):
            return key[len(CARD_KEY_PREFIX):]
    except Exception:
        pass
    for attr in S["job_id_attrs"]:
        try:
            val = card.get_attribute(attr, timeout=1000)
            if val:
                return val
        except Exception:
            continue
    # Fall back to parsing the href
    href = first_attr(card, ["a[href*='/jobs/view/']"], "href")
    if href and "/jobs/view/" in href:
        return href.split("/jobs/view/")[1].split("/")[0].split("?")[0]
    return None


def _card_fields(card) -> dict:
    """Title / company / location / posted from a new-layout card's text lines:
    [title (+ "(Verified job)"), title, company, location, ..., "Posted 2 days ago", ...]."""
    try:
        lines = [l.strip() for l in card.inner_text(timeout=2000).split("\n") if l.strip()]
    except Exception:
        return {}
    out = {}
    if len(lines) >= 4 and lines[0].startswith(lines[1]):
        out.update(title=lines[1], company=lines[2], location=lines[3])
    elif len(lines) >= 3:
        out.update(title=lines[0], company=lines[1], location=lines[2])
    out["posted"] = next((l for l in lines if l.lower().startswith("posted ")), None) \
        or next((l for l in lines if l.lower().endswith(" ago")), None)
    out["easy"] = any(l == "Easy Apply" for l in lines)
    return out


_ABOUT_JOB_JS = r"""() => {
  const h = [...document.querySelectorAll('h1,h2,h3,h4,span,div,p')]
    .find(x => x.childElementCount <= 1 && x.innerText && x.innerText.trim() === 'About the job');
  if (!h || !h.parentElement) return null;
  const t = h.parentElement.innerText.trim();
  return t.replace(/^About the job\s*/, '');
}"""


_DETAIL_POSTED_JS = r"""() => {
  // detail pane = the lazy column that is not the results list
  const pane = [...document.querySelectorAll('[data-testid=lazy-column]')]
    .find(c => c.getAttribute('componentkey') !== 'SearchResultsMainContent' && /About the job/.test(c.innerText));
  const m = pane && pane.innerText.match(/\b(\d+\s+(?:minute|hour|day|week|month)s?\s+ago)/i);
  return m ? m[1] : null;
}"""


def _detail_posted(page: Page) -> str | None:
    try:
        return page.evaluate(_DETAIL_POSTED_JS)
    except Exception:
        return None


def _new_layout_description(page: Page) -> str | None:
    try:
        return page.evaluate(_ABOUT_JOB_JS)
    except Exception:
        return None


def _expand_description(page: Page) -> None:
    for sel in S["see_more_button"]:
        try:
            btn = page.locator(sel).first
            if btn.count() and btn.is_visible():
                btn.click(timeout=2000)
                pause(0.4, 1.0)
                return
        except Exception:
            continue


def collect(page: Page, store: Store, search: dict, max_jobs: int = 50) -> dict:
    """Collect up to max_jobs results for one saved search."""
    label = search.get("name", search["keywords"])
    new_count = dupe_count = 0
    start = 0

    while new_count + dupe_count < max_jobs:
        url = build_url(search, start)
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        pause(2.5, 5.0)

        # Force lazy-loaded cards to render
        human_scroll(page, steps=8)
        pause(1.0, 2.0)

        cards = None
        for sel in S["job_card"]:
            loc = page.locator(sel)
            if loc.count():
                cards = loc
                break

        if not cards or cards.count() == 0:
            print(f"  [{label}] no cards at start={start} -- end of results "
                  f"(or selectors need updating in selectors.py)")
            break

        if cards.count() and (cards.first.get_attribute("componentkey") or "").startswith(CARD_KEY_PREFIX):
            # wait for the rest of the lazy list, then de-dupe nested copies
            pause(1.0, 2.0)
        count = cards.count()
        print(f"  [{label}] page {start // RESULTS_PER_PAGE + 1}: {count} cards")

        for i in range(count):
            if new_count + dupe_count >= max_jobs:
                break

            card = cards.nth(i)
            job_id = _card_job_id(card)
            if not job_id:
                continue

            if store.seen("linkedin", job_id):
                dupe_count += 1
                continue

            # Click the card to load the detail pane, rather than opening a
            # new tab -- fewer requests, closer to real browsing.
            try:
                card.scroll_into_view_if_needed(timeout=3000)
                card.click(timeout=5000)
            except Exception:
                continue
            pause(1.5, 3.2)
            _expand_description(page)

            cf = _card_fields(card) if job_id and (card.get_attribute("componentkey") or "").startswith(CARD_KEY_PREFIX) else {}
            title = (
                first_text(page, S["detail_title"])
                or cf.get("title")
                or first_text(card, S["card_title"])
            )
            company = (
                first_text(page, S["detail_company"])
                or cf.get("company")
                or first_text(card, S["card_company"])
            )
            description = first_text(page, S["detail_description"]) or _new_layout_description(page)
            meta = first_text(page, S["detail_meta"]) or cf.get("posted") or ""
            if cf and not cf.get("posted"):
                ago = _detail_posted(page)  # "Viewed" cards hide the age
                meta = f"Posted {ago}" if ago else meta
            location = cf.get("location") or first_text(card, S["card_location"])
            easy = bool(cf.get("easy"))
            for sel in S["easy_apply_button"]:
                try:
                    btn = page.locator(sel).first
                    if btn.count() and "easy apply" in (btn.inner_text(timeout=1500) or "").lower():
                        easy = True
                        break
                except Exception:
                    continue

            store.upsert_job(
                {
                    "source": "linkedin",
                    "external_id": job_id,
                    "url": f"https://www.linkedin.com/jobs/view/{job_id}/",
                    "title": title,
                    "company": company,
                    "location": location,
                    "posted": meta,
                    "easy_apply": easy,
                    "description": description,
                    "search_query": label,
                    "raw": {"meta": meta},
                }
            )
            new_count += 1
            flag = "EA" if easy else "  "
            print(f"    + [{flag}] {(title or '?')[:48]:48} | {(company or '?')[:28]}")

        start += RESULTS_PER_PAGE
        pause(4, 8)  # deliberate gap between result pages

    return {"new": new_count, "duplicates": dupe_count}
