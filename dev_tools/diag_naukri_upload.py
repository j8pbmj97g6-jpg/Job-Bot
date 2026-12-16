"""Diagnostic: open a Naukri job, click Apply, wait for the chat, and dump the
chat container plus every file input on the page -- for the 'Please upload
your resume' step. Never clicks Send / Save and never uploads anything.

    .venv/bin/python dev_tools/diag_naukri_upload.py <job url> <out.html>
"""
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from jobbot.apply_naukri import CHAT_CONTAINER, _latest_bot_question, _visible
from jobbot.browser import pause, session
from jobbot.selectors import NAUKRI as S

url, out = sys.argv[1], sys.argv[2]

FILE_INPUTS_JS = """
() => [...document.querySelectorAll("input[type='file']")].map(e => {
  const r = e.getBoundingClientRect();
  return {outer: e.outerHTML, parent: e.parentElement && e.parentElement.outerHTML.slice(0, 1500),
          inChat: !!e.closest('._chatBotContainer, .chatbot_DrawerContentWrapper'),
          visible: r.width > 0 && r.height > 0};
})
"""

with session(profile_dir="~/.jobbot/chrome-profile") as ctx:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    pause(3, 4)
    page.locator(", ".join(S["apply_button"])).first.click(timeout=8000)
    pause(6, 7)
    chat = _visible(page, CHAT_CONTAINER)
    print("url:", page.url)
    print("question:", _latest_bot_question(page))
    html = chat.evaluate("e => e.outerHTML") if chat else "NO VISIBLE CHAT"
    open(out, "w").write(html)
    for f in page.evaluate(FILE_INPUTS_JS):
        print("FILE INPUT:", f)
    page.screenshot(path=out + ".png")
    print(f"wrote {len(html)} chars to {out}")
