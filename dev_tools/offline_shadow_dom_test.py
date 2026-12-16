"""Offline test: fields and buttons inside an open shadow root (SmartRecruiters'
one-click form is built this way) are found, labelled and filled."""
import os
import sys
import tempfile

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from playwright.sync_api import sync_playwright

from jobbot.apply_external import NEXT_RE, ExternalApplier
from jobbot.db import Store

app = ExternalApplier(Store(os.path.join(tempfile.mkdtemp(), "t.db")),
                      {"profile": {"contact": {"name": "Alex Doe", "line": "r@e.com | +919999999999"}}})
HTML = """<sr-form></sr-form><script>
const host = document.querySelector('sr-form');
host.attachShadow({mode: 'open'}).innerHTML = `
  <label for=fn>First name*</label><input id=fn required>
  <label for=em>Email*</label><input id=em type=email required>
  <button>Next</button>`;
</script>"""
ok = True
with sync_playwright() as p:
    pg = p.chromium.launch(headless=True).new_page()
    pg.set_content(HTML)
    stats = app.fill_page(pg)
    vals = pg.evaluate("() => { const r = document.querySelector('sr-form').shadowRoot; return [r.getElementById('fn').value, r.getElementById('em').value]; }")
    print("fields:", stats["fields"], "values:", vals)
    ok &= stats["fields"] == 2 and vals == ["Alex", "r@e.com"]
    ok &= app._button(pg, NEXT_RE) is not None
print("ALL PASS" if ok else "SOME FAILED")
