"""Offline test for apply_external: generic external-ATS form filling against
local mock pages (careers page -> Apply -> form -> thank-you), a sign-up page
(email/password filled, Create Account NOT clicked) and a CAPTCHA page
(no auto-submit). Throwaway DB, dummy values."""
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, "/Users/rooney/Documents/jobbot")
from playwright.sync_api import sync_playwright

from jobbot.apply_external import ExternalApplier
from jobbot.db import Store

PAGES = {
    "/job": """<header><input type=search placeholder="Search jobs"></header>
        <h1>Business Analyst</h1><a href="/form">Apply now</a>""",
    "/form": """<header><label for=q>Search Jobs Now</label><input id=q type=text></header>
      <form action="/thanks" method="get">
        <label for=fn>First Name*</label><input id=fn name=fn required>
        <label for=ln>Last Name*</label><input id=ln name=ln required>
        <label for=mn>Middle name</label><input id=mn name=mn>
        <label for=em>Email*</label><input id=em type=email name=em required>
        <label for=ph>Phone*</label><input id=ph type=tel name=ph required>
        <label for=cv>Resume/CV*</label><input id=cv type=file name=cv>
        <label for=li>LinkedIn Profile</label><input id=li name=li>
        <label for=yrs>Total years of experience*</label>
        <select id=yrs name=yrs required><option>Select...</option><option>0-5</option><option>6-10</option><option>11+</option></select>
        <label for=np>Notice period (days)*</label><input id=np type=number name=np required>
        <fieldset><legend>Will you now or in the future require visa sponsorship?*</legend>
          <label><input type=radio name=sp value=y> Yes</label><label><input type=radio name=sp value=n> No</label></fieldset>
        <label><input type=checkbox name=ok required> I agree to the privacy policy</label>
        <button type=submit>Submit application</button>
      </form>""",
    "/thanks": "<h1>Thank you for applying!</h1>",
    "/gh": """<div><label for=fn>First Name*</label><input id=fn></div>
      <div><label id=cl>Country</label><input id=country role=combobox aria-labelledby=cl
        oninput="document.getElementById('cm').innerHTML = this.value.toLowerCase().startsWith('ind') ? '<div role=option>India</div><div role=option>Indonesia</div>' : ''"
        onkeydown="if(event.key==='Enter'){const o=document.querySelector('#cm [role=option]'); if(o){this.value=o.innerText; document.getElementById('cm').innerHTML='';}}">
        <div id=cm role=listbox></div></div>
      <div class=iti><label for=tel>Phone</label><input id=tel type=tel></div>
      <div><label>Resume/CV*</label><button>Attach</button><input id=resume type=file style="position:absolute;opacity:0;width:1px;height:1px"></div>
      <div><label>Cover Letter</label><button>Attach</button><input id=cover_letter type=file style="position:absolute;opacity:0;width:1px;height:1px"></div>
      <div><label id=sl>Will you now or in the future require sponsorship?*</label>
        <input id=spon role=combobox aria-labelledby=sl placeholder="Select..."
          onclick="document.getElementById('sm').innerHTML='<div role=option onclick=&quot;document.getElementById(\\'spon\\').value=this.innerText;this.parentNode.innerHTML=\\'\\'&quot;>Yes</div><div role=option onclick=&quot;document.getElementById(\\'spon\\').value=this.innerText;this.parentNode.innerHTML=\\'\\'&quot;>No</div>'">
        <div id=sm role=listbox></div></div>""",
    "/signup": """<form><label for=e>Email Address</label><input id=e type=email>
        <label for=p>Password</label><input id=p type=password>
        <label for=p2>Verify New Password</label><input id=p2 type=password>
        <button type=button onclick="document.title='CLICKED'">Create Account</button></form>""",
    "/captcha": """<form><label for=a>First Name*</label><input id=a>
        <label for=b>Last Name*</label><input id=b>
        <iframe src="about:blank#recaptcha/api2/anchor" title="reCAPTCHA"></iframe>
        <button type=button onclick="document.title='SUBMITTED'">Submit</button></form>""",
}


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0], "not found")
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<html><body>{body}</body></html>".encode())

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_port}"

d = tempfile.mkdtemp()
resume = os.path.join(d, "resume.pdf")
open(resume, "wb").write(b"%PDF-1.4 dummy")
store = Store(os.path.join(d, "t.db"))
store.conn.execute("INSERT INTO external_credentials (platform, tenant, email, password, created_at) "
                   "VALUES ('workday','x','dummy@example.com','Dummy#Pass1',0)")
store.conn.commit()
store.put_answer("notice_period", "60 Days", "select", display_question="Notice period")
cfg = {"profile": {"resume_path": resume, "contact": {"name": "Test Person",
       "line": "dummy@example.com | +910000000000 | City | linkedin.com/in/test-person"}},
       "applier": {"external_auto_submit": True}}
A = ExternalApplier(store, cfg)

ok = True


def check(label, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("PASS" if cond else "FAIL") + f": {label} {detail}")


with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context()
    seen = {}
    orig_fill = A.fill_page

    def spy(page):  # record the form's values just before Submit is clicked
        st = orig_fill(page)
        if "/form" in page.url:
            g = lambda s: page.input_value(s)
            seen.update(fn=g("#fn"), ln=g("#ln"), mn=g("#mn"), em=g("#em"), ph=g("#ph"), li=g("#li"),
                        np=g("#np"), q=g("#q"),
                        yrs=page.eval_on_selector("#yrs", "e => e.options[e.selectedIndex].text"),
                        sp=page.eval_on_selector("input[name=sp]:checked", "e => e.value") if page.locator("input[name=sp]:checked").count() else None,
                        ok=page.is_checked("input[name=ok]"),
                        cv=page.eval_on_selector("#cv", "e => e.files.length"))
        return st
    A.fill_page = spy

    job = {"apply_url": BASE + "/job"}
    t0 = time.time()
    out = A.apply(ctx, job)
    check("careers page -> form -> submitted", out == "submitted", f"(got {out}, {time.time()-t0:.0f}s)")
    check("first/last name from profile", seen.get("fn") == "Test" and seen.get("ln") == "Person", str(seen))
    check("optional unknown field left empty", seen.get("mn") == "")
    check("email from shared credential", seen.get("em") == "dummy@example.com")
    check("phone digits", seen.get("ph") == "0000000000", seen.get("ph"))
    check("linkedin url", seen.get("li") == "https://www.linkedin.com/in/test-person", seen.get("li"))
    check("years select picks 11+ for 12 total", seen.get("yrs") == "11+", seen.get("yrs"))
    check("number box gets digits from '60 Days'", seen.get("np") == "60", seen.get("np"))
    check("sponsorship radio -> No", seen.get("sp") == "n", str(seen.get("sp")))
    check("consent checkbox ticked", seen.get("ok") is True)
    check("resume uploaded", seen.get("cv") == 1)
    check("header search box untouched", seen.get("q") == "")
    A.fill_page = orig_fill

    pg = ctx.new_page()
    pg.goto(BASE + "/gh")
    A.fill_page(pg)
    check("gh: resume uploaded via id=resume ('Attach' label)", pg.eval_on_selector("#resume", "e => e.files.length") == 1)
    check("gh: cover letter box left alone", pg.eval_on_selector("#cover_letter", "e => e.files.length") == 0)
    check("gh: country typed + picked", pg.input_value("#country") == "India", pg.input_value("#country"))
    check("gh: phone gets +91 inside intl-tel-input", pg.input_value("#tel") == "+910000000000", pg.input_value("#tel"))
    check("gh: menu-only Yes/No combobox -> No", pg.input_value("#spon") == "No", pg.input_value("#spon"))

    pg = ctx.new_page()
    pg.goto(BASE + "/signup")
    st = A.fill_page(pg)
    check("signup: email filled", pg.input_value("#e") == "dummy@example.com")
    check("signup: password + verify filled", pg.input_value("#p") == "Dummy#Pass1" and pg.input_value("#p2") == "Dummy#Pass1")
    check("signup: password page detected", st["password"])
    check("signup: Create Account not clicked by fill", pg.title() != "CLICKED")
    check("password not saved to answers",
          not store.conn.execute("SELECT 1 FROM answers WHERE answer = 'Dummy#Pass1'").fetchone())

    pg = ctx.new_page()
    pg.goto(BASE + "/captcha")
    A.fill_page(pg)
    check("captcha detected (no auto-submit)", A._has_captcha(pg))
    b.close()

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
