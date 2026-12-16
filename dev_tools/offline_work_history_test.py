"""Offline test: _fill_work_history sets the From/To month+year dropdowns of
LinkedIn's work-experience entries from WORK_HISTORY, ticks 'I currently work
here' for the current job, and leaves unknown companies alone."""
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from playwright.sync_api import sync_playwright

from jobbot import apply_linkedin as A

# Test employers, independent of the real config.yaml.
A.WORK_HISTORY = {"globex": (1, 2022, None, None), "initech": (11, 2016, 12, 2021),
                  "umbrella": (2, 2015, 9, 2016)}

MONTHS = "".join(f"<option>{m}</option>" for m in ["Month"] + A._MONTHS)
YEARS = "".join(f"<option>{y}</option>" for y in ["Year"] + list(range(2026, 1990, -1)))


def entry(n, company):
    return f"""<div class="entry"><div>
      <label for="t{n}">Your title</label><input id="t{n}" value="Analyst">
      <label for="c{n}">Company</label><input id="c{n}" value="{company}">
      <p>Dates of employment</p>
      <select id="fm{n}">{MONTHS}</select><select id="fy{n}">{YEARS}</select>
      <input type="checkbox" id="cur{n}"><label for="cur{n}">I currently work here</label>
      <div id="to{n}"><select id="tm{n}">{MONTHS}</select><select id="ty{n}">{YEARS}</select></div>
      <label for="city{n}">City</label><input id="city{n}" value="Bangalore">
    </div></div>"""


HTML = ("<div id='root'>" + entry(1, "Globex") + entry(2, "Umbrella Global Services Ltd")
        + entry(3, "Acme Corp") + "</div><script>"
        "document.querySelectorAll('input[type=checkbox]').forEach(c => c.addEventListener('change', () => {"
        " document.getElementById('to' + c.id.slice(3)).style.display = c.checked ? 'none' : ''; }));"
        "</script>")

ok = True


def check(label, cond):
    global ok
    ok &= bool(cond)
    print(("PASS" if cond else "FAIL") + ": " + label)


with sync_playwright() as p:
    pg = p.chromium.launch(headless=True).new_page()
    pg.set_content(HTML)
    A._fill_work_history(pg.locator("#root"))
    val = lambda sel: pg.eval_on_selector(sel, "e => e.options[e.selectedIndex].text")
    check("current job: from January 2022", val("#fm1") == "January" and val("#fy1") == "2022")
    check("current job: 'currently work here' ticked", pg.is_checked("#cur1"))
    check("past job: February 2015 to September 2016",
          [val(s) for s in ("#fm2", "#fy2", "#tm2", "#ty2")] == ["February", "2015", "September", "2016"])
    check("past job: not ticked as current", not pg.is_checked("#cur2"))
    check("unknown company left alone", val("#fm3") == "Month" and val("#fy3") == "Year")


def entry_aria(n, company):
    return f"""<div class="entry"><div><p>Company</p><div><input aria-label="Company" value="{company}"></div></div>
      <div><p>Dates of employment</p><select id="am{n}">{MONTHS}</select><select id="ay{n}">{YEARS}</select>
      <label><input type="checkbox" id="acur{n}"> I currently work here</label>
      <select id="atm{n}">{MONTHS}</select><select id="aty{n}">{YEARS}</select></div></div>"""


with sync_playwright() as p:
    pg = p.chromium.launch(headless=True).new_page()
    pg.set_content("<div id='root' role=dialog>" + entry_aria(1, "Initech Private LTD") + entry_aria(2, "Globex") + "</div>")
    A._fill_work_history(pg.locator("#root"))
    val = lambda sel: pg.eval_on_selector(sel, "e => e.options[e.selectedIndex].text")
    check("aria-label markup: Initech Nov 2016 to Dec 2021",
          [val(s) for s in ("#am1", "#ay1", "#atm1", "#aty1")] == ["November", "2016", "December", "2021"])
    check("aria-label markup: Globex current, ticked", pg.is_checked("#acur2") and val("#am2") == "January")
print("ALL PASS" if ok else "SOME FAILED")
