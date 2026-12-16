"""Diagnostic: open each site's profile-resume page in the bot's browser and dump
file inputs and upload/delete buttons. Look-only -- uploads nothing.

    .venv/bin/python dev_tools/diag_resume_pages.py <out_dir>
"""
import os
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from jobbot.browser import pause, session

PAGES = {
    "naukri": "https://www.naukri.com/mnjuser/profile",
    "linkedin": "https://www.linkedin.com/jobs/application-settings/",
    "indeed": "https://profile.indeed.com/",
}
DUMP_JS = r"""
() => ({
  files: [...document.querySelectorAll("input[type=file]")].map(e => e.outerHTML.slice(0, 300)),
  buttons: [...document.querySelectorAll("button, a, label, [role=button]")]
    .filter(e => /resume|cv|upload|update|replace|delete|remove/i.test(e.innerText || e.getAttribute("aria-label") || ""))
    .map(e => e.tagName + " | " + (e.innerText || e.getAttribute("aria-label") || "").trim().slice(0, 60)
               + " | " + (e.id || "") + " | " + (e.className || "").toString().slice(0, 60)).slice(0, 25),
  resumeText: [...document.querySelectorAll("*")].map(e => e.childElementCount === 0 ? (e.innerText || "") : "")
    .filter(t => /\.pdf|\.docx?|uploaded on|last updated/i.test(t)).slice(0, 10),
})
"""

out = sys.argv[1]
with session() as ctx:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    for site, url in PAGES.items():
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        pause(5, 6)
        info = page.evaluate(DUMP_JS)
        print(f"\n### {site}: {page.url}")
        for k, v in info.items():
            for item in v:
                print(f"  {k}: {item}")
        page.screenshot(path=os.path.join(out, f"resume_{site}.png"))
