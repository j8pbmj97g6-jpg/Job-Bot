"""Offline test of apply_naukri against a mock reproducing the real chat-widget
DOM captured live on 2026-09-22 (contenteditable input box, class-based
selectors, dynamic per-session element ids). No Naukri access, throwaway DB."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playwright.sync_api import sync_playwright

from jobbot import apply_naukri as N
from jobbot.db import Store

JOB = {
    "title": "Product Owner",
    "company": "Acme Corp",
    "url": "about:blank",  # overwritten per test via page.set_content
    "external_id": "12345",
    "easy_apply": 1,
}


def chat_html(rid="abc123", question="How many years of experience do you have in SQL?"):
    """Mirrors the real captured structure closely enough for selector tests."""
    return f"""
    <button id="apply-button">Apply</button>
    <div class="_chatBotContainer chatbot_DrawerContentWrapper" id="_{rid}Container">
      <div class="chatbot_Nav"><div class="chatBot chatBot-ic-cross"></div></div>
      <div class="chatbot_MessageContainer">
        <ul class="list">
          <li class="botItem chatbot_ListItem"><div class="botMsg msg"><div><span>{question}</span></div></div></li>
        </ul>
      </div>
      <div class="footerInputBoxWrapper">
        <div id="userInput_{rid}InputBox" class="textArea" contenteditable="true"
             data-placeholder="Type message here..."></div>
      </div>
      <div class="sendMsgbtn_container"><div class="sendMsg disabled" tabindex="0">Save</div></div>
    </div>
    """


ok = True


def check(label, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("PASS" if cond else "FAIL") + f": {label} {detail}")


store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)

    # 1) Cached answer is typed into the contenteditable box
    store.put_answer(N.canonicalize("How many years of experience do you have in SQL?") or "x",
                      "12", "text", display_question="How many years of experience do you have in SQL?")
    page = b.new_page()
    page.set_content(chat_html())
    q = N._latest_bot_question(page)
    check("reads the bot's question text", "SQL" in q, f"(got {q!r})")
    ok_ans = N._answer_question(page, store, q)
    typed = page.inner_text("[contenteditable]")
    check("cached answer typed into contenteditable box", ok_ans and typed == "12", f"(box text={typed!r})")

    # 2) Success detection from the saveApply URL shape actually observed live
    url_ok = ("https://www.naukri.com/myapply/saveApply?strJobsarr=[12345]&applytype=single"
              "&multiApplyResp=%7B%2212345%22%3A200%7D&jobTitle=Product%20Owner")
    check("recognizes a real success URL", N._apply_result_from_url(url_ok, "12345") == "submitted")

    url_fail = url_ok.replace("200", "500")
    check("recognizes a non-200 result as error", N._apply_result_from_url(url_fail, "12345") == "error")

    check("a normal job URL is not mistaken for a result", N._apply_result_from_url(
        "https://www.naukri.com/job-listings-product-owner-98765", "12345") is None)

    # 3) Chip-style multiple-choice question, cached answer clicked
    chip_html = """
    <div class="chatbot_MessageContainer">
      <ul class="list"><li class="botItem chatbot_ListItem"><div class="botMsg msg"><div><span>Are you willing to relocate?</span></div></div></li></ul>
      <button class="chip">Yes</button>
      <button class="chip">No</button>
    </div>
    """
    store.put_answer(N.canonicalize("Are you willing to relocate?") or "y", "Yes", "chip",
                      display_question="Are you willing to relocate?")
    page2 = b.new_page()
    page2.set_content(chip_html)
    page2.evaluate("document.querySelectorAll('.chip').forEach(c => c.onclick = () => c.setAttribute('data-clicked','1'))")
    handled = N._answer_question(page2, store, "Are you willing to relocate?")
    clicked = page2.evaluate("[...document.querySelectorAll('.chip')].map(c => c.getAttribute('data-clicked'))")
    check("cached chip answer clicked", handled and clicked == ["1", None], f"(clicked={clicked})")

    # 4) End-to-end via apply_to_job() itself, which does its own page.goto()
    # first thing -- serve the mock over a real local HTTP server so that
    # navigation actually loads it (set_content would be wiped by the goto).
    # auto_submit=True must click Save itself, with no input() call blocking
    # the run, and must return 'submitted' from the real saveApply URL shape.
    import http.server
    import threading

    rid = "e2e1"
    html4 = f"""<html><body>
    <button id="apply-button">Apply</button>
    {chat_html(rid=rid, question="How many years of experience do you have in SQL?")}
    <script>
      const box = document.getElementById('userInput_{rid}InputBox');
      new MutationObserver(() => {{
        if (box.innerText.trim()) document.querySelector('.sendMsg').classList.remove('disabled');
      }}).observe(box, {{childList: true, characterData: true, subtree: true}});
      document.querySelector('.sendMsg').addEventListener('click', () => {{
        history.pushState({{}}, '', '/myapply/saveApply?strJobsarr=[12345]&applytype=single'
          + '&multiApplyResp=%7B%2212345%22%3A200%7D&jobTitle=Product%20Owner');
      }});
    </script>
    </body></html>"""

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html4.encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    store.put_answer(N.canonicalize("How many years of experience do you have in SQL?") or "x",
                      "12", "text", display_question="How many years of experience do you have in SQL?")
    page4 = b.new_page()
    job4 = dict(JOB)
    job4["url"] = f"http://127.0.0.1:{srv.server_port}/"
    outcome = N.apply_to_job(page4, store, job4, auto_submit=True)
    check("auto_submit clicks Save itself and detects success, no input() block",
          outcome == "submitted", f"(got {outcome!r})")
    srv.shutdown()

    # 5) Silent success: clicking Apply submits via a background request (no
    # URL change, no recognised widget), but the page replaces its Apply
    # button with the word "Applied" -- confirmed live behavior. The fallback
    # check in apply_to_job() must catch this rather than report failure.
    silent_html = (
        "<html><body><button id='apply-button'>Apply</button>"
        "<script>"
        "document.getElementById('apply-button').addEventListener('click', function() {"
        "  this.replaceWith(document.createTextNode('Applied'));"
        "});"
        "</script></body></html>"
    )

    class H2(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(silent_html.encode())

        def log_message(self, *a):
            pass

    srv2 = http.server.HTTPServer(("127.0.0.1", 0), H2)
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    page5 = b.new_page()
    job5 = dict(JOB)
    job5["url"] = f"http://127.0.0.1:{srv2.server_port}/"
    outcome5 = N.apply_to_job(page5, store, job5, auto_submit=True)
    check("silent background-submit caught via the 'Applied' page-state fallback",
          outcome5 == "submitted", f"(got {outcome5!r})")
    srv2.shutdown()

    # 6) Already-applied pre-check: a job page that already shows "Applied"
    # must be recognized before any Apply click is attempted, so a re-run
    # never wastes an attempt (or worse, double-applies) on it.
    applied_html = "<html><body><span>Applied</span></body></html>"

    class H3(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(applied_html.encode())

        def log_message(self, *a):
            pass

    srv3 = http.server.HTTPServer(("127.0.0.1", 0), H3)
    threading.Thread(target=srv3.serve_forever, daemon=True).start()
    page6 = b.new_page()
    job6 = dict(JOB)
    job6["url"] = f"http://127.0.0.1:{srv3.server_port}/"
    outcome6 = N.apply_to_job(page6, store, job6, auto_submit=True)
    check("already-applied job recognized before any click", outcome6 == "already_applied", f"(got {outcome6!r})")
    srv3.shutdown()

    # 7) 2026-12 resume-upload step, markup captured live: 'Upload Resume' /
    # "I'll do it later" div chips above a hidden input.chatbot_Uploader.
    # Variant A: the upload enables Save, Save submits. Variant B: the upload
    # moves the chat on to a new question by itself. Variant C: the chip opens
    # no file chooser, so the hidden input is set directly.
    resume = os.path.join(tempfile.mkdtemp(), "resume.pdf")
    open(resume, "wb").write(b"%PDF-1.4 test")

    def upload_html(on_change, chip_opens_chooser=True):
        click = "document.getElementById('_u1Uploader').click()" if chip_opens_chooser else ""
        return f"""<html><body>
        <button id="apply-button">Apply</button>
        <div class="chatbot_DrawerContentWrapper">
          <div class="chatbot_Nav"><div class="crossIcon chatBot chatBot-ic-cross"></div></div>
          <div class="chatbot_MessageContainer">
            <ul class="list" id="chatList">
              <li class="botItem chatbot_ListItem"><div class="botMsg msg"><div><span>Hi! Alex, The recruiter needs some profile information also.</span></div></div></li>
              <li class="botItem chatbot_ListItem"><div class="botMsg msg"><div><span>Please upload your resume.</span></div></div></li>
            </ul>
            <div class="footerInputBoxWrapper"><div id="_u1InputBox" class="d-none chatbot_SendMessageContainer">
              <div id="userInput__u1InputBox" class="textArea" contenteditable="true"></div></div></div>
            <div class="chipsContainer"><div class="chips"><div class="chatbot_Chips chatbot_ChipsInRow">
              <div id="up" class="chatbot_Chip chipInRow chipItem"><span>Upload Resume</span></div>
              <div id="later" class="chatbot_Chip chipInRow chipItem"><span>I'll do it later</span></div>
            </div></div></div>
          </div>
          <div class="sendMsgbtn_container"><div id="send" class="send disabled"><div class="sendMsg" tabindex="0">Save</div></div></div>
          <form><input class="chatbot_Uploader" type="file" id="_u1Uploader" accept=""></form>
        </div>
        <script>
          window.uploaded = null;
          document.getElementById('up').addEventListener('click', () => {{ {click} }});
          document.getElementById('later').addEventListener('click', () => window.clickedLater = true);
          const inp = document.getElementById('_u1Uploader');
          inp.addEventListener('change', () => {{
            window.uploaded = inp.files[0] && inp.files[0].name;
            setTimeout(() => {{ {on_change} }}, 1500);  // upload takes a moment
          }});
          const send = document.getElementById('send');
          const box = document.getElementById('userInput__u1InputBox');
          new MutationObserver(() => {{
            if (box.innerText.trim()) send.classList.remove('disabled');
          }}).observe(box, {{childList: true, characterData: true, subtree: true}});
          send.addEventListener('click', () => {{
            if (send.classList.contains('disabled')) return;
            history.pushState({{}}, '', '/myapply/saveApply?strJobsarr=[12345]&applytype=single'
              + '&multiApplyResp=%7B%2212345%22%3A200%7D');
          }});
        </script></body></html>"""

    enable_save = "send.classList.remove('disabled')"
    next_question = """
      document.querySelector('.chipsContainer').remove();
      document.getElementById('_u1InputBox').classList.remove('d-none');
      document.getElementById('chatList').insertAdjacentHTML('beforeend',
        '<li class="botItem chatbot_ListItem"><div class="botMsg msg"><div><span>How many years of experience do you have in SQL?</span></div></div></li>');
    """

    def serve(html):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(html.encode())

            def log_message(self, *a):
                pass

        s = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        return s

    for label, html, path, want in [
        ("A: upload enables Save, Save submits", upload_html(enable_save), resume, "submitted"),
        ("B: upload moves on to a new question", upload_html(next_question), resume, "submitted"),
        ("C: no file chooser -> hidden input set", upload_html(enable_save, False), resume, "submitted"),
        ("D: missing resume file -> left for review", upload_html(enable_save), "/nope/resume.pdf",
         "awaiting_review"),
    ]:
        s = serve(html)
        pg = b.new_page()
        job7 = dict(JOB)
        job7["url"] = f"http://127.0.0.1:{s.server_port}/"
        outcome7 = N.apply_to_job(pg, store, job7, auto_submit=True, resume_path=path)
        uploaded = pg.evaluate("window.uploaded") if outcome7 != "awaiting_review" else None
        later = pg.evaluate("window.clickedLater || false") if not pg.is_closed() else None
        check(f"resume upload {label}",
              outcome7 == want and (want != "submitted" or uploaded == "resume.pdf") and not later,
              f"(got {outcome7!r}, uploaded={uploaded!r}, clicked later={later})")
        s.shutdown()

    # 8) Late 'Applied' (confirmed live 2026-12-15): the last Save leaves the chat
    # open, no saveApply URL, and the page shows 'Applied' only ~3s later.
    rid = "late1"
    late_html = f"""<html><body>
    <button id="apply-button">Apply</button>
    {chat_html(rid=rid, question="How many years of experience do you have in SQL?")}
    <script>
      const box = document.getElementById('userInput_{rid}InputBox');
      new MutationObserver(() => {{
        if (box.innerText.trim()) document.querySelector('.sendMsg').classList.remove('disabled');
      }}).observe(box, {{childList: true, characterData: true, subtree: true}});
      document.querySelector('.sendMsg').addEventListener('click', () => setTimeout(() =>
        document.getElementById('apply-button').outerHTML = '<span>Applied</span>', 3000));
    </script></body></html>"""
    s = serve(late_html)
    pg = b.new_page()
    job8 = dict(JOB)
    job8["url"] = f"http://127.0.0.1:{s.server_port}/"
    outcome8 = N.apply_to_job(pg, store, job8, auto_submit=True)
    check("late 'Applied' after the last Save counts as submitted", outcome8 == "submitted",
          f"(got {outcome8!r})")
    s.shutdown()

    b.close()

store.close()
print("ALL PASS" if ok else "SOME FAILED")
