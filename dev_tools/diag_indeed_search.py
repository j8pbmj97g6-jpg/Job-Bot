"""Diagnostic: open an Indeed India search and dump the job cards' structure
so collect_indeed.py's selectors can be written/updated. Read-only.

    .venv/bin/python dev_tools/diag_indeed_search.py <out_dir> [profile_dir]
"""
import json
import os
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from jobbot.browser import human_scroll, pause, session

out = sys.argv[1]
profile = sys.argv[2] if len(sys.argv) > 2 else "~/.jobbot/chrome-profile-dev"
URL = "https://in.indeed.com/jobs?q=business+analyst&l=Bengaluru%2C+Karnataka&fromage=7"

CARDS_JS = """
() => {
  const cards = [...document.querySelectorAll('[data-jk]')];
  return {count: cards.length, title: document.title,
          first: cards.slice(0, 2).map(c => (c.closest('li') || c).outerHTML.slice(0, 6000)),
          pagination: (document.querySelector('nav[aria-label*="agination"], [data-testid*="pagination"]') || {}).outerHTML || null};
}
"""

with session(profile_dir=os.path.expanduser(profile)) as ctx:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(URL, wait_until="domcontentloaded", timeout=60_000)
    pause(5, 7)
    human_scroll(page, steps=3)
    info = page.evaluate(CARDS_JS)
    page.screenshot(path=os.path.join(out, "indeed_search.png"))
    print("url:", page.url, "| title:", info["title"], "| cards:", info["count"])
    json.dump(info, open(os.path.join(out, "indeed_search.json"), "w"), indent=1)
    if info["count"]:
        cards = page.locator("[data-jk]")
        cards.first.click(timeout=5000)
        pause(3, 4)
        detail = page.evaluate("""() => {
          const p = document.querySelector('#jobsearch-ViewjobPaneWrapper, .jobsearch-RightPane, [class*="ViewJob"]');
          return p ? p.outerHTML.slice(0, 30000) : 'NO DETAIL PANE';
        }""")
        open(os.path.join(out, "indeed_detail.html"), "w").write(detail)
        page.screenshot(path=os.path.join(out, "indeed_detail.png"))
        print("detail pane chars:", len(detail))
