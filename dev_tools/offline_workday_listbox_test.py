"""Offline test: Workday's button dropdowns. The question is read from the
form field's label (not the button's 'Select One Required' text), answered from
saved answers / rules, and a dropdown whose question can't be read is left to
the user instead of being guessed."""
import os
import sys
import tempfile

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from playwright.sync_api import sync_playwright

from jobbot.apply_external import FIELDS_JS, ExternalApplier
from jobbot.db import Store

st = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
st.put_answer("State", "Karnataka", "select", display_question="State")
app = ExternalApplier(st, {"profile": {"contact": {"name": "T U", "line": "t@e.com"}}})


def dropdown(n, question, opts, labelled_by_self=True):
    lis = "".join(f"<li role=option onclick=\"b{n}.innerText='{o}';lb{n}.style.display='none'\">{o}</li>" for o in opts)
    lb = f'aria-labelledby="q{n} b{n}"' if labelled_by_self else ""
    return (f'<div data-automation-id="formField-x{n}"><label id=q{n}>{question}<abbr>*</abbr></label>'
            f'<button id=b{n} aria-haspopup=listbox {lb} onclick="lb{n}.style.display=\'block\'">Select One</button>'
            f'<ul role=listbox id=lb{n} style=display:none>{lis}</ul></div>')


HTML = (dropdown(1, "Have you previously worked for Northern Trust or any affiliates?", ["Yes", "No"])
        + dropdown(2, "State", ["Kerala", "Karnataka"])
        + '<button id=b3 aria-haspopup=listbox onclick="lb3.style.display=\'block\'">Select One</button>'
          '<ul role=listbox id=lb3 style=display:none><li role=option onclick="b3.innerText=\'Yes\'">Yes</li>'
          '<li role=option onclick="b3.innerText=\'No\'">No</li></ul>')
ok = True


def check(label, cond):
    global ok
    ok &= bool(cond)
    print(("PASS" if cond else "FAIL") + ": " + label)


with sync_playwright() as p:
    pg = p.chromium.launch(headless=True).new_page()
    pg.set_content(HTML)
    labels = [f["label"] for f in pg.evaluate(FIELDS_JS)]
    print("labels:", labels)
    check("question read from the field label", labels[0].startswith("Have you previously worked for Northern Trust"))
    stats = app.fill_page(pg)
    check("previous-employer dropdown -> No", pg.inner_text("#b1") == "No")
    check("State from saved answer -> Karnataka", pg.inner_text("#b2") == "Karnataka")
    check("unreadable dropdown left for the user", pg.inner_text("#b3") == "Select One" and len(stats["unknown"]) == 1)
print("ALL PASS" if ok else "SOME FAILED")
