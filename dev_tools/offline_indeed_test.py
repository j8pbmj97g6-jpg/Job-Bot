"""Offline test of collect_indeed against mocks of the in.indeed.com markup
captured live on 2026-12-15 (data-jk cards, 'Easily apply' badge, a blank
placeholder card, page-2 sign-in redirect). Requests to in.indeed.com are
intercepted with page.route -- no Indeed access, throwaway DB."""
import os
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playwright.sync_api import sync_playwright

from jobbot import browser, collect_indeed as I
from jobbot.db import Store

browser.pause = I.pause = lambda *a, **k: None  # no human pacing offline
I.human_scroll = lambda *a, **k: None

ok = True


def check(label, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("PASS" if cond else "FAIL") + f": {label} {detail}")


def card(jk, title, company, location, easy=False, salary=None):
    badge = '<span>Easily apply</span>' if easy else ""
    pay = f'<div>{salary}</div>' if salary else ""
    return f"""
    <li><div class="cardOutline tapItem result job_{jk}">{badge}
      <h3 class="jobTitle"><a data-jk="{jk}" href="/rc/clk?jk={jk}">
        <span title="{title}" id="jobTitle-{jk}">{title}</span></a></h3>
      <span data-testid="company-name">{company}</span>
      <div data-testid="text-location">{location}</div>{pay}
      <div data-testid="belowJobSnippet"><ul><li>snippet for {title}</li></ul></div>
    </div></li>"""


PAGE1 = f"""<html><body><ul>
  {card("aaa111", "Business Analyst", "Acme", "Bengaluru, Karnataka", easy=True, salary="₹30,00,000 - ₹40,00,000 a year")}
  {card("bbb222", "Product Owner", "Globex", "Bengaluru, Karnataka")}
  {card("ccc333", "Senior Business Analyst", "Initech", "Hybrid work in Bengaluru", easy=True)}
  {card("ddd444", "Business Analyst cum Sales", "LowPay", "Bengaluru", easy=True,
        salary="₹20,000 - ₹25,000 a month")}
  <li><a data-jk="a1b2c3d4e5f67890" href="#"></a></li>
  </ul>
  <nav aria-label="pagination"><a data-testid="pagination-page-next" href="/jobs?start=10">next</a></nav>
</body></html>"""

VIEWJOB = {
    "aaa111": "Business Analyst\nAcme\nApply now\nFull job description\nGather requirements.\n"
              "Write user stories.\nReport job\nHiring Lab footer",
    # The card said 'Easily apply' but the job page only offers the company site.
    "ccc333": "Senior Business Analyst\nInitech\nApply on company site\nFull job description\nOwn the backlog.",
}

hits = {"auth": 0, "viewjob": []}


def handle(route):
    url = urlparse(route.request.url)
    if url.netloc == "secure.indeed.com":
        hits["auth"] += 1
        return route.fulfill(status=200, content_type="text/html; charset=utf-8", body="<html>Sign In</html>")
    if url.path == "/jobs":
        if parse_qs(url.query).get("start"):
            # Logged-out page 2 -> sign-in wall, as seen live.
            return route.fulfill(status=302, headers={
                "Location": "https://secure.indeed.com/auth?co=IN&from=page-two-signin"})
        return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PAGE1)
    if url.path == "/viewjob":
        jk = parse_qs(url.query)["jk"][0]
        hits["viewjob"].append(jk)
        body = "<html><body><pre>" + VIEWJOB.get(jk, "") + "</pre></body></html>"
        return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
    return route.fulfill(status=404, body="")


store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
SEARCH = {"name": "BA - Blr", "keywords": "business analyst", "location": "Bengaluru, Karnataka",
          "posted_within_days": 7, "min_salary_lpa": 30}

check("search URL carries q, l, fromage, sort=date; page 2 is start=10",
      I.build_url(SEARCH, 2) == "https://in.indeed.com/jobs?q=business+analyst"
      "&l=Bengaluru%2C+Karnataka&fromage=7&sort=date&start=10", f"({I.build_url(SEARCH, 2)})")

for text, want in [("₹20,000 - ₹25,000 a month", 3.0), ("₹10,00,000 a year", 10.0),
                   ("₹28,00,000 - ₹35,00,000 a year", 35.0), ("₹500 an hour", 10.4),
                   ("Full-time", None), (None, None)]:
    got = I.salary_max_lpa(text)
    check(f"salary_max_lpa({text!r})", got == want or (got and want and abs(got - want) < 0.01), f"(got {got})")

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    page = b.new_page()
    page.route("**/*", handle)

    result = I.collect(page, store, SEARCH, max_jobs=50)
    rows = {r["external_id"]: r for r in store.conn.execute("SELECT * FROM jobs")}

    check("only the 'Easily apply' card that is still Indeed-apply on its page is stored",
          set(rows) == {"aaa111"}, f"(stored={sorted(rows)})")
    check("company-site and under-30-LPA cards never opened; blank placeholder card ignored",
          "bbb222" not in hits["viewjob"] and "ddd444" not in hits["viewjob"] and "a1b2c3d4e5f67890" not in hits["viewjob"],
          f"(opened={hits['viewjob']})")
    check("stops at the page-2 sign-in wall instead of looping", hits["auth"] == 1 and result["new"] == 1,
          f"(auth hits={hits['auth']}, result={result})")
    r = rows.get("aaa111")
    check("fields parsed from the card",
          r and r["source"] == "indeed" and r["title"] == "Business Analyst" and r["company"] == "Acme"
          and r["location"] == "Bengaluru, Karnataka" and r["salary"] == "₹30,00,000 - ₹40,00,000 a year"
          and r["url"] == "https://in.indeed.com/viewjob?jk=aaa111" and r["easy_apply"] == 1,
          f"({dict(r) if r else None})")
    check("description = text after 'Full job description', footer trimmed",
          r and r["description"] == "Gather requirements.\nWrite user stories.", f"({r and r['description']!r})")

    # A second run sees the stored job as a duplicate.
    hits["viewjob"].clear()
    result2 = I.collect(page, store, SEARCH, max_jobs=50)
    check("re-run counts stored job as already seen and stores nothing new",
          result2 == {"new": 0, "duplicates": 1}, f"(got {result2})")
    b.close()

store.close()
print("ALL PASS" if ok else "SOME FAILED")
