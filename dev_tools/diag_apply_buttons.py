"""Diagnostic: open a careers page and list every visible button / link whose
text, aria-label or title mentions apply / sign in / account, so the
apply-external button patterns can be checked. Clicks nothing.

    .venv/bin/python dev_tools/diag_apply_buttons.py <url> [out.png]
"""
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from jobbot.browser import pause, session

LIST_JS = r"""
() => [...document.querySelectorAll('a, button, [role=button], input[type=submit], input[type=button]')]
  .filter(e => e.offsetWidth || e.offsetHeight)
  .map(e => ({tag: e.tagName, role: e.getAttribute('role'),
              text: (e.innerText || e.value || '').replace(/\s+/g, ' ').trim().slice(0, 60),
              aria: e.getAttribute('aria-label'), title: e.getAttribute('title'),
              href: (e.getAttribute('href') || '').slice(0, 90)}))
  .filter(b => /apply|sign ?in|log ?in|account|register/i.test([b.text, b.aria, b.title].join(' ')))
"""

url = sys.argv[1]
with session(profile_dir="~/.jobbot/chrome-profile") as ctx:
    page = ctx.new_page()
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    pause(6, 7)
    for b in page.evaluate(LIST_JS):
        print(b)
    if len(sys.argv) > 2:
        page.screenshot(path=sys.argv[2])
