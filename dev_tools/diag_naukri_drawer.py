"""Diagnostic: open a Naukri job, click Apply, and dump the questionnaire
drawer's HTML so its selectors can be updated. Never clicks Save / Submit.

    .venv/bin/python dev_tools/diag_naukri_drawer.py <job url> <out.html>
"""
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from jobbot.browser import pause, session
from jobbot.selectors import NAUKRI as S

url, out = sys.argv[1], sys.argv[2]

DUMP_JS = """
() => {
  // The drawer slides in from the right: take the element under a point in
  // it and walk up to its outermost fixed-position ancestor.
  let n = document.elementFromPoint(window.innerWidth - 200, 300), best = null;
  while (n && n !== document.body) {
    if (getComputedStyle(n).position === 'fixed') best = n;
    n = n.parentElement;
  }
  return best ? best.outerHTML : 'NO FIXED DRAWER FOUND';
}
"""

with session(profile_dir="~/.jobbot/chrome-profile") as ctx:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    pause(3, 4)
    page.locator(", ".join(S["apply_button"])).first.click(timeout=8000)
    pause(4, 5)
    html = page.evaluate(DUMP_JS)
    open(out, "w").write(html)
    page.screenshot(path=out + ".png")
    print(f"url after click: {page.url}\nwrote {len(html)} chars to {out}")
