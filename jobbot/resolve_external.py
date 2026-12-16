"""Find where external (non-Easy-Apply) LinkedIn postings send you.

LinkedIn only shows an "Apply" button for these; the employer's real URL
appears once it's clicked. For each job this opens the posting, reads the
link (or clicks Apply and catches the new tab), records the URL and the ATS
it belongs to (workday, icims, ...), and closes the tab. READ-ONLY: nothing
on the employer site is filled in or clicked.
"""
from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlparse

from playwright.sync_api import BrowserContext, Page

from .browser import pause
from .db import Store

# Host substring -> ATS name. First match wins.
ATS_HOSTS = [
    ("myworkdayjobs.com", "workday"),
    ("myworkdaysite.com", "workday"),
    ("workday.com", "workday"),
    ("icims.com", "icims"),
    ("oraclecloud.com", "oracle_cloud"),
    ("taleo.net", "taleo"),
    ("successfactors", "successfactors"),
    ("greenhouse.io", "greenhouse"),
    ("lever.co", "lever"),
    ("smartrecruiters.com", "smartrecruiters"),
    ("ashbyhq.com", "ashby"),
    ("darwinbox", "darwinbox"),
    ("zohorecruit", "zoho"),
    ("keka.com", "keka"),
    ("freshteam", "freshteam"),
    ("jobvite.com", "jobvite"),
    ("workable.com", "workable"),
    ("bamboohr.com", "bamboohr"),
    ("recruitee.com", "recruitee"),
    ("teamtailor.com", "teamtailor"),
    ("eightfold.ai", "eightfold"),
    ("phenompeople", "phenom"),
    ("brassring", "brassring"),
    ("ultipro.com", "ukg"),
    ("naukri.com", "naukri"),
]

# The external Apply control on the job's top card. Easy Apply ones are
# excluded by text below, not by selector.
APPLY_CONTROLS = [
    "button.jobs-apply-button",
    "a.jobs-apply-button",
    "a[aria-label*='Apply']",
    "button[aria-label*='Apply']",
]


# Markers in the employer page's HTML, for ATSes hidden behind the company's
# own domain (e.g. careers.ey.com is SuccessFactors underneath).
ATS_PAGE_MARKERS = [
    ("myworkdayjobs", "workday"),
    ("myworkdaysite", "workday"),
    ("successfactors", "successfactors"),
    ("icims", "icims"),
    ("oraclecloud", "oracle_cloud"),
    ("taleo", "taleo"),
    ("greenhouse.io", "greenhouse"),
    ("lever.co", "lever"),
    ("smartrecruiters", "smartrecruiters"),
    ("phenompeople", "phenom"),
]


def classify(url: str | None) -> str:
    if not url:
        return "unknown"
    host = urlparse(url).netloc.lower()
    for needle, name in ATS_HOSTS:
        if needle in host:
            return name
    return "other"


def _unwrap(url: str) -> str:
    """LinkedIn sometimes wraps the target: .../redir?url=<encoded>."""
    q = parse_qs(urlparse(url).query)
    for key in ("url", "target", "dest"):
        if q.get(key):
            return unquote(q[key][0])
    return url


def _find_apply(page: Page):
    for sel in APPLY_CONTROLS:
        loc = page.locator(sel)
        for i in range(min(loc.count(), 4)):
            el = loc.nth(i)
            try:
                if not el.is_visible():
                    continue
                label = ((el.get_attribute("aria-label") or "") + " " + el.inner_text(timeout=1500)).lower()
            except Exception:
                continue
            if "easy apply" in label or "apply" not in label:
                continue
            return el
    return None


def resolve_one(ctx: BrowserContext, page: Page, job) -> tuple[str | None, str, str]:
    """Returns (url, ats, note)."""
    if job["source"] == "naukri":
        return _resolve_naukri(ctx, page, job)
    page.goto(job["url"], wait_until="domcontentloaded")
    pause(2.5, 4.5)
    if "/jobs/view/" not in page.url:
        return None, "expired", f"redirected to {page.url[:80]}"

    btn = _find_apply(page)
    if btn is None:
        if page.get_by_text("No longer accepting applications").count():
            return None, "expired", "no longer accepting applications"
        return None, "unknown", "no external Apply button found"

    tag = btn.evaluate("e => e.tagName").lower()
    href = btn.get_attribute("href") if tag == "a" else None
    if href and "linkedin.com/jobs/view" not in href:
        # Often a tracker link that only redirects to the real careers page
        # once it runs in a browser -- open it rather than trusting the href.
        how = "opened link"
        tab = ctx.new_page()
        try:
            tab.goto(_unwrap(href), wait_until="domcontentloaded", timeout=30000)
        except Exception:
            pass
    else:
        # Button: clicking opens the employer site in a new tab.
        how = "clicked Apply"
        try:
            with ctx.expect_page(timeout=15000) as new:
                btn.click()
            tab = new.value
        except Exception:
            # No tab -- LinkedIn may have shown its own dialog instead. Leave it.
            page.keyboard.press("Escape")
            return None, "unknown", "Apply opened no new tab"
    # Background tabs get their timers throttled, so JS redirects on
    # tracker links never fire; bring it to the front.
    tab.bring_to_front()
    try:
        url = _settled_url(tab)
        ats = classify(url)
        if _is_dead(tab):
            ats = "dead_link"
        elif ats == "other":
            ats = _ats_from_page(tab)
    finally:
        tab.close()
        page.bring_to_front()
    return url, ats, how


def _resolve_naukri(ctx: BrowserContext, page: Page, job) -> tuple[str | None, str, str]:
    """Naukri's 'Apply on company site' button opens the employer's page in a new tab."""
    from .selectors import NAUKRI
    page.goto(job["url"], wait_until="domcontentloaded", timeout=45000)
    pause(2.5, 4.0)
    btn = None
    for sel in NAUKRI["company_site_button"]:
        loc = page.locator(sel)
        if loc.count() and loc.first.is_visible():
            btn = loc.first
            break
    if btn is None:
        return None, "expired", "no 'Apply on company site' button"
    try:
        with ctx.expect_page(timeout=15000) as new:
            btn.click()
        tab = new.value
    except Exception:
        return None, "unknown", "company-site button opened no new tab"
    tab.bring_to_front()
    try:
        url = _settled_url(tab)
        ats = classify(url)
        if _is_dead(tab):
            ats = "dead_link"
        elif ats == "other":
            ats = _ats_from_page(tab)
    finally:
        tab.close()
        page.bring_to_front()
    return url, ats, "clicked Apply on company site"


def _settled_url(tab: Page, max_wait: float = 25, quiet: float = 8) -> str:
    """Tracking links (jometer, prng.co, ...) bounce several times before
    the real careers page; wait until the URL stops changing."""
    import time
    try:
        tab.wait_for_load_state("domcontentloaded", timeout=20000)
    except Exception:
        pass
    last, since, start = tab.url, time.time(), time.time()
    while time.time() - start < max_wait:
        tab.wait_for_timeout(500)
        if tab.url != last:
            last, since = tab.url, time.time()
        elif time.time() - since >= quiet:
            break
    return _unwrap(last)


def _is_dead(tab: Page) -> bool:
    """Removed posting or broken tracker link."""
    try:
        title = tab.title().lower()
    except Exception:
        title = ""
    url = tab.url.lower()
    return (
        "404" in url or "errorpage" in url or "not found" in title
        or "sorry" in title or "no longer available" in title
    )


def _ats_from_page(tab: Page) -> str:
    try:
        html = tab.content().lower()
    except Exception:
        return "other"
    for needle, name in ATS_PAGE_MARKERS:
        if needle in html:
            return name
    return "other"


def resolve_pending(ctx: BrowserContext, store: Store, jobs, limit: int | None) -> dict[str, int]:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    counts: dict[str, int] = {}
    for n, job in enumerate(jobs[:limit] if limit else jobs, 1):
        try:
            url, ats, note = resolve_one(ctx, page, job)
        except Exception as e:  # one bad posting shouldn't stop the run
            url, ats, note = None, "unknown", f"error: {e}"[:120]
        store.set_apply_url(job["id"], url, ats)
        counts[ats] = counts.get(ats, 0) + 1
        print(f"  {n:3}. [{ats:14}] {(job['title'] or '?')[:40]:40} | {(job['company'] or '?')[:22]:22} "
              f"{(url or note)[:70]}")
        pause(3, 6)
    return counts
