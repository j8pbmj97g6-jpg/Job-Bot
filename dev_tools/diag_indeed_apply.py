"""Diagnostic: open an Indeed job, click 'Apply now', and walk the Indeed Apply
(smartapply) steps by clicking Continue -- NEVER Submit. Stops at the first
step showing a submit button, a step that won't advance, or after 8 steps.
Dumps each step's fields/buttons and a screenshot.

    .venv/bin/python dev_tools/diag_indeed_apply.py <viewjob url> <out_dir>
"""
import json
import os
import re
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from jobbot.browser import pause, session

url, out = sys.argv[1], sys.argv[2]

STEP_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const lab = e => {
    if (e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l) return l.innerText.trim(); }
    const l = e.closest('label, fieldset'); return l ? l.innerText.trim().slice(0, 150) : (e.getAttribute('aria-label') || '');
  };
  return {
    url: location.href,
    headings: [...document.querySelectorAll('h1,h2,h3,legend')].filter(vis).map(h => h.innerText.trim()).filter(Boolean).slice(0, 12),
    fields: [...document.querySelectorAll('input,select,textarea')].filter(e => vis(e) || e.type === 'file' || e.type === 'radio' || e.type === 'checkbox')
      .filter(e => !['hidden','submit'].includes(e.type))
      .map(e => ({tag: e.tagName, type: e.type, name: e.name, id: e.id, value: (e.type === 'radio' || e.type === 'checkbox') ? (e.checked ? 'CHECKED:' + e.value : e.value) : (e.value || '').slice(0, 60),
                  required: e.required || e.getAttribute('aria-required') === 'true', label: lab(e).slice(0, 150),
                  options: e.tagName === 'SELECT' ? [...e.options].map(o => o.text).slice(0, 12) : undefined})).slice(0, 40),
    buttons: [...document.querySelectorAll('button,[role=button],a[role=button]')].filter(vis)
      .map(b => (b.innerText || b.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 50)).filter(Boolean).slice(0, 25),
    testids: [...new Set([...document.querySelectorAll('[data-testid]')].filter(vis).map(e => e.dataset.testid))].slice(0, 60),
  };
}
"""

with session() as ctx:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    pause(4, 5)
    # 2026-12: a link to smartapply.indeed.com, "Apply with Indeed" when signed in.
    btn = page.locator("[data-testid='viewjob-indeed-apply']")
    print("apply buttons:", btn.count(), "| company-site:", page.get_by_text("Apply on company site").count())
    if not btn.count():
        page.screenshot(path=os.path.join(out, "ia_job.png")); sys.exit("no Apply now button")
    before = len(ctx.pages)
    btn.first.click()
    pause(5, 7)
    if len(ctx.pages) > before:
        page = ctx.pages[-1]
        page.wait_for_load_state("domcontentloaded")
        pause(3, 4)
    for step in range(1, 9):
        info = page.evaluate(STEP_JS)
        json.dump(info, open(os.path.join(out, f"ia_step{step}.json"), "w"), indent=1)
        page.screenshot(path=os.path.join(out, f"ia_step{step}.png"), full_page=True)
        print(f"\n## step {step}: {info['url'][:110]}")
        print("  headings:", info["headings"])
        for f in info["fields"]:
            print("  field:", {k: v for k, v in f.items() if v not in (None, '', False)})
        print("  buttons:", info["buttons"])
        if any(re.search(r"submit", b, re.I) for b in info["buttons"]):
            print("  -> submit button present: STOPPING (review step)"); break
        cont = page.get_by_role("button", name=re.compile(r"^\s*Continue\s*$", re.I))
        if not cont.count():
            print("  -> no Continue button: STOPPING"); break
        prev = info["url"] + "|" + "|".join(info["headings"])
        cont.first.click()
        pause(4, 5)
        now = page.evaluate(STEP_JS)
        if now["url"] + "|" + "|".join(now["headings"]) == prev:
            print("  -> did not advance (probably needs answers): STOPPING")
            page.screenshot(path=os.path.join(out, f"ia_step{step}_blocked.png"), full_page=True)
            break
