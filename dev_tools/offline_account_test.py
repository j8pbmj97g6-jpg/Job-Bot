"""Offline test: apply-external's account step. A sign-in page with no saved
account clicks through to sign-up; the sign-up form is filled with the shared
email + password, submitted, and the account saved for that host; a later
sign-in on the same host uses the saved account. Also: the Apply button is
found by its visible text even when its aria-label says more."""
import os
import sys
import tempfile

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from playwright.sync_api import sync_playwright

from jobbot.apply_external import APPLY_RE, ExternalApplier
from jobbot.db import Store

store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
store.save_external_credential("workday", "shared.example", "me@example.com", "Shared#Pass123")
cfg = {"profile": {"resume_path": "resume.pdf", "contact": {"name": "Test User", "line": "me@example.com | +919999999999"}}}
app = ExternalApplier(store, cfg)
ok = True


def check(label, cond):
    global ok
    ok &= bool(cond)
    print(("PASS" if cond else "FAIL") + ": " + label)


SIGNIN = """<form onsubmit="return false">
 <label for=e>Email Address</label><input id=e type=email>
 <label for=p>Password</label><input id=p type=password>
 <button onclick="document.body.innerHTML='<h1>My applications</h1>'">Sign In</button>
 <a href="#" onclick="document.body.innerHTML=SIGNUP; return false">Create Account</a></form>
<script>window.SIGNUP = `__SIGNUP__`;</script>"""
SIGNUP = """<form onsubmit="return false">
 <label for=e2>Email Address</label><input id=e2 type=email>
 <label for=p1>Password</label><input id=p1 type=password>
 <label for=p2>Verify New Password</label><input id=p2 type=password>
 <label><input type=checkbox id=agree> I agree to the terms</label>
 <button onclick="window.SENT = [e2.value, p1.value, p2.value, agree.checked];
   document.body.innerHTML='<p>We have sent you a verification email.</p>'">Create Account</button></form>"""

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_page()
    pg.route("https://jobs.acme.test/**", lambda r: r.fulfill(
        content_type="text/html", body=SIGNIN.replace("__SIGNUP__", SIGNUP.replace("`", ""))))
    pg.goto("https://jobs.acme.test/login")
    r1 = app._handle_account(pg)
    check("no saved account -> opens sign-up form", r1 == "to_signup")
    r2 = app._handle_account(pg)
    sent = pg.evaluate("window.SENT"); print("   sent:", sent)
    check("sign-up filled with shared email + password and terms ticked",
          sent == ["me@example.com", "Shared#Pass123", "Shared#Pass123", True])
    check("verification email detected", r2 == "verify")
    check("account saved for this host", store.get_external_credential("other", "jobs.acme.test") is not None)

    pg2 = b.new_page()
    pg2.route("https://jobs.acme.test/**", lambda r: r.fulfill(
        content_type="text/html", body=SIGNIN.replace("__SIGNUP__", "")))
    pg2.goto("https://jobs.acme.test/login")
    check("saved account -> signs in", app._handle_account(pg2) == "signed_in")

    pg3 = b.new_page()
    pg3.set_content('<a href="#x" aria-label="Apply for this job. This will open the job application in a new tab.">Apply for this job</a>')
    check("Apply link found despite longer aria-label", app._button(pg3, APPLY_RE) is not None)
print("ALL PASS" if ok else "SOME FAILED")
