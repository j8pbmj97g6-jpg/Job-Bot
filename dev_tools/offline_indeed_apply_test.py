"""Offline test of apply_indeed against mocks of the Indeed Apply flow captured
live on 2026-12-16: viewjob 'Apply with Indeed' link -> smartapply
resume-selection-module -> questions-module (q_ fields, '*' = required) ->
review-module ('Submit your application') -> post-apply. Requests are
intercepted with page.route -- no Indeed access, throwaway DB."""
import os
import sys
import tempfile
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playwright.sync_api import sync_playwright

from jobbot import apply_indeed as A
from jobbot.db import Store

A.pause = lambda *a, **k: None

ok = True


def check(label, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("PASS" if cond else "FAIL") + f": {label} {detail}")


SA = "https://smartapply.indeed.com/beta/indeedapply/form"
NBSP = "\u00a0"


def viewjob(jk, extra=""):
    if jk == "applied":
        return "<html><body><h1>Business Analyst</h1><div>Acme</div><div>Applied</div>Full job description x</body></html>"
    jobtype = "Full-time, Contractual / Temporary" if jk == "contract" else "Full-time, Permanent"
    return f"""<html><body><h1>Business Analyst</h1><div>Acme</div><div>{jobtype}</div>
      <a role="link" data-testid="viewjob-indeed-apply" href="{SA}/resume-selection-module/resume-selection?jk={jk}">Apply with Indeed</a>
      <h2>Full job description</h2><p>Write user stories. Contractual obligations apply.</p></body></html>"""


def page_for(path, jk):
    nxt = {"resume-selection": f"{SA}/questions-module/questions/1?jk={jk}",
           "questions": f"{SA}/review-module?jk={jk}"}
    if "resume-selection" in path:
        return f"""<html><body><h1>Add a resume</h1>
          <input type="radio" name="resume-selection" id="r1" value="structured" checked><label for="r1">Use your Indeed Resume</label>
          <input type="radio" name="resume-selection" id="r2" value="file"><label for="r2">My_Resume.pdf</label>
          <button onclick="window.__resume=document.getElementById('r2').checked; location.href='{nxt['resume-selection']}'">Continue</button>
          <script>setTimeout(()=>{{}},0)</script></body></html>"""
    if "questions" in path:
        unknown = """<label for="q4">What is your favourite colour?{NBSP}*</label>
          <input type="text" name="q_4" id="q4" required>""".replace("{NBSP}", NBSP) if jk == "unknown" else ""
        return f"""<html><body><h1>Answer these questions from the employer</h1>
          <label for="q1">How many years of Jira experience do you have?{NBSP}*</label>
          <input type="text" name="q_1" id="q1" required>
          <label for="q2">What is your notice period?</label><textarea name="q_2" id="q2"></textarea>
          <label for="q3">What is your current location?</label><textarea name="q_3" id="q3">Bengaluru, Karnataka, India</textarea>
          <fieldset><legend>Are you willing to work from office?{NBSP}*</legend>
            <input type="radio" name="q_5" id="q5a" value="1" required><label for="q5a">Yes</label>
            <input type="radio" name="q_5" id="q5b" value="0"><label for="q5b">No</label></fieldset>
          {unknown}
          <button onclick="
            const ok=[...document.querySelectorAll('[required]')].every(e=>e.type==='radio'
              ? document.querySelector('[name='+e.name+']:checked') : e.value.trim());
            window.parent.__answers = {{q1: q1.value, q2: q2.value, q3: q3.value,
              q5: (document.querySelector('[name=q_5]:checked')||{{}}).id}};
            localStorage.setItem('answers', JSON.stringify(window.parent.__answers));
            if (ok) location.href='{nxt['questions']}'; else document.body.insertAdjacentHTML('beforeend','<div role=alert>Answer required</div>');
          ">Continue</button></body></html>"""
    if "review-module" in path:
        # Buttons render a moment after load, as seen live.
        return f"""<html><body><h1>Please review your application</h1><div id="b"></div>
          <script>setTimeout(()=>{{document.getElementById('b').innerHTML=
            '<button onclick="location.href=\\'{SA}/post-apply?jk={jk}\\'">Submit your application</button>'}}, 1500)</script>
          </body></html>"""
    if "post-apply" in path:
        return "<html><body><h1>Your application has been submitted!</h1></body></html>"
    return "<html><body>?</body></html>"


def handle(route):
    u = urlparse(route.request.url)
    jk = (u.query.split("jk=") + [""])[1].split("&")[0]
    body = viewjob(jk) if u.path == "/viewjob" else page_for(u.path, jk)
    route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)


store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))


def job(jk, jid):
    store.upsert_job({"source": "indeed", "external_id": jk, "url": f"https://in.indeed.com/viewjob?jk={jk}",
                      "title": "Business Analyst", "company": "Acme", "easy_apply": True})
    return store.conn.execute("SELECT * FROM jobs WHERE external_id = ?", (jk,)).fetchone()


with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context()
    ctx.route("**/*", handle)
    page = ctx.new_page()

    out = A.apply_to_job(page, store, job("ok1", 1), auto_submit=True,
                         resume_name="My_Resume.pdf", resume_path=None)
    check("full flow: resume -> questions -> review -> submit", out == "submitted", f"(got {out!r})")
    saved = store.get_answer("experience_as_jira") or store.get_answer("How many years of Jira experience do you have?")
    check("required years question auto-answered and saved", saved and saved["answer"] == "10",
          f"({dict(saved) if saved else None})")

    out = A.apply_to_job(page, store, job("ok2", 2), auto_submit=True, resume_name="My_Resume.pdf",
                         dry_run=True)
    check("dry run stops at the review step without submitting", out == "dry_run" and "post-apply" not in page.url,
          f"(got {out!r}, url={page.url})")

    out = A.apply_to_job(page, store, job("contract", 3), auto_submit=True)
    check("contract / temporary job skipped (header only, not description text)", out == "skipped", f"(got {out!r})")

    out = A.apply_to_job(page, store, job("applied", 4), auto_submit=True)
    check("already-applied job recognised", out == "already_applied", f"(got {out!r})")

    j = job("unknown", 5)
    out = A.apply_to_job(page, store, j, auto_submit=True, resume_name="My_Resume.pdf")
    queued = store.conn.execute("SELECT question_raw FROM review_queue WHERE job_id = ?", (j["id"],)).fetchall()
    check("required question with no answer -> needs_review, noted in review queue",
          out == "needs_review" and [r[0] for r in queued] == ["What is your favourite colour?"],
          f"(got {out!r}, queued={[r[0] for r in queued]})")

    # A permanent job whose description mentions "contractual" is NOT skipped (covered by ok1).
    b.close()

store.close()
print("ALL PASS" if ok else "SOME FAILED")
