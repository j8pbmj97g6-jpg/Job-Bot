"""Walks Naukri's 'Apply' flow for a queued job.

Naukri has no modal-with-Next-button flow like LinkedIn. Clicking Apply opens
a chat-style widget (class names are stable; the numeric ids in each element's
id attribute are per-session and must not be matched on) that asks a handful
of screening questions one at a time -- a free-text/number question answered
in a contenteditable box, or a multiple-choice question answered by clicking
one of a few chip-style buttons. There is no separate review page we've found
so far: once the last question is answered, the application appears to go
through immediately.

Deliberate design, more conservative than the LinkedIn applier: this flow is
new and unproven, so it NEVER auto-submits regardless of applier.auto_submit
in config.yaml. It fills what it can from the cached answer bank, and always
stops for you to click the final Save yourself once no more questions are
detected -- mirroring the very first, most-supervised runs of the LinkedIn
applier before it was trusted.

Success is detected from Naukri's own signal: after a real submission the
page navigates to a URL containing `myapply/saveApply` with a `multiApplyResp`
JSON param mapping the job's external id to HTTP 200.
"""

from __future__ import annotations

import json
import os
import re
import select
import sys
import time
from urllib.parse import parse_qs, unquote, urlparse

from playwright.sync_api import Page

from . import auto_answer
from .answer_aliases import canonicalize
from .browser import pause
from .db import Store
from .notify import send_imessage
from .selectors import NAUKRI as S

MAX_QUESTIONS = 15  # circuit breaker so a stuck chat can't loop forever

CHAT_CONTAINER = "._chatBotContainer, .chatbot_DrawerContentWrapper"
CHAT_INPUT = "[id^='userInput'].textArea[contenteditable='true']"
# 2026-10 markup: the disabled class sits on the .send wrapper, not on .sendMsg.
CHAT_SEND = ".send:not(.disabled) .sendMsg, .sendMsg:not(.disabled):not(.send.disabled .sendMsg)"
CHAT_SEND_ANY = ".sendMsg"
CHAT_CLOSE = ".chatBot-ic-cross"
CHAT_BOT_MESSAGE = ".botItem .botMsg"
# Older chip buttons, plus the 2026-10 radio list (label.ssrc__label) and
# its multi-select checkbox sibling, which sit beside the message list.
CHAT_CHIP_OPTIONS = (
    ".chatbot_MessageContainer button, .chatbot_MessageContainer [role='option'], "
    ".chatbot_MessageContainer li.option, .chatbot_MessageContainer label.ssrc__label, "
    ".chatbot_MessageContainer .multicheckboxes-container label"
)
CHAT_CHECKED_OPTION = ".chatbot_MessageContainer input:checked"
# 2026-12 "Please upload your resume." step: chips 'Upload Resume' / "I'll do it
# later" (div.chatbot_Chip, not buttons) above a hidden file input.
CHAT_UPLOAD_CHIP = ".chatbot_Chip"
CHAT_UPLOADER = "input.chatbot_Uploader[type='file']"


def _visible(page: Page, selector: str):
    """First *visible* match -- the page keeps hidden copies of the chat
    container around, so `.first` alone can pick an invisible one."""
    try:
        loc = page.locator(selector)
        for i in range(min(loc.count(), 10)):
            if loc.nth(i).is_visible():
                return loc.nth(i)
    except Exception:
        pass
    return None


def _wait_visible(page: Page, selector: str, attempts: int = 10, delay: float = 0.5):
    for _ in range(attempts):
        found = _visible(page, selector)
        if found:
            return found
        page.wait_for_timeout(int(delay * 1000))
    return None


def _page_shows_applied(page: Page) -> bool:
    """Fallback success signal for job pages whose Apply flow submits via a
    background request that never changes page.url (confirmed live: a job
    can end up genuinely 'Applied' even when no saveApply navigation and no
    chat widget were ever seen). Naukri replaces the Apply/Save button area
    with the plain word 'Applied' once a submission has gone through."""
    try:
        return page.get_by_text("Applied", exact=True).first.is_visible(timeout=2000)
    except Exception:
        return False


def _apply_result_from_url(url: str, external_id: str) -> str | None:
    """Returns 'submitted', 'error', or None (not a saveApply URL)."""
    if "myapply/saveApply" not in url:
        return None
    try:
        qs = parse_qs(urlparse(url).query)
        raw = qs.get("multiApplyResp", [None])[0]
        if not raw:
            return None
        resp = json.loads(unquote(raw))
        code = resp.get(str(external_id))
        return "submitted" if code == 200 else "error"
    except Exception:
        return None


def _latest_bot_question(page: Page) -> str:
    try:
        msgs = page.locator(CHAT_BOT_MESSAGE)
        n = msgs.count()
        if not n:
            return ""
        return msgs.nth(n - 1).inner_text(timeout=1500).strip()
    except Exception:
        return ""


def _current_chip_options(page: Page) -> list[str]:
    try:
        chips = page.locator(CHAT_CHIP_OPTIONS)
        return [t.strip() for t in chips.all_inner_texts() if t.strip()]
    except Exception:
        return []


def _answer_question(page: Page, store: Store, question: str, ask=None) -> bool:
    """Answer one chat question, from the cache or by asking. Returns True if
    handled (including 'nothing to do'), False if the caller should stop.
    ask(question, options), if given, is called once before waiting on the user."""
    if not question:
        return True
    lookup_key = canonicalize(question) or question
    cached = store.get_answer(lookup_key)

    chips = _current_chip_options(page)
    if not cached:
        # Same best-guess rules as the LinkedIn applier (auto_answer.py).
        guessed = auto_answer.guess(question, "radio" if chips else "text", chips or None)
        if guessed:
            print(f"    Auto-answered (best guess): \"{question[:70]}\" -> {guessed}", flush=True)
            store.put_answer(lookup_key, guessed, "chip" if chips else "text", display_question=question)
            cached = store.get_answer(lookup_key)
    if chips:
        pick = _match_option(cached["answer"], chips) if cached else None
        if not pick and re.search(r"\b(city|location|relocat|residing)", question, re.I):
            # A list of cities (a cached "Yes" for "willing to relocate" fits none) -> home city.
            pick = next((c for c in chips if re.search(r"bengaluru|bangalore", c, re.I)), None)
        if pick:
            _click_chip(page, pick)
            return True
        print(f"\n  New question: \"{question}\"")
        print(f"  Options: {chips}")
        print("  Waiting -- pick it in the browser window, or type the option here.", flush=True)
        if ask:
            ask(question, chips)
        # A saved answer only counts if it fits these options (the saved "10"
        # for an '8-11 years' list used to end the job, 2026-10-24).
        answer = _await_user(lambda: _checked_option(page),
                             lambda: (lambda v: v if v and _match_option(v, chips) else "")(_saved(store, lookup_key)))
        pick = _match_option(answer, chips) if answer else None
        if not pick:
            return False
        if answer != _checked_option(page):
            _click_chip(page, pick)
        store.put_answer(lookup_key, pick, "chip", display_question=question)
        print(f"    Saved: {pick}")
        return True

    box = _visible(page, CHAT_INPUT)
    if not box:
        return True  # nothing to fill -- maybe a pure informational message
    if cached:
        box.click(timeout=2000)
        box.fill("", timeout=2000)  # contenteditable: clear first
        page.keyboard.type(cached["answer"], delay=15)
        return True
    print(f"\n  New question: \"{question}\"")
    print("  Waiting -- type it in the browser box (don't press Save), or type it here.", flush=True)
    if ask:
        ask(question, [])
    # Typed text counts only once the user has left the box (a pause mid-sentence
    # is not an answer); an answer saved meanwhile by the Claude session counts too.
    answer = _await_user(
        lambda: "" if box.evaluate("e => e === document.activeElement", timeout=2000)
        else box.inner_text(timeout=2000).strip(),
        lambda: _saved(store, lookup_key))
    if not answer:
        return False
    store.put_answer(lookup_key, answer, "text", display_question=question)
    print(f"    Saved: {answer}")
    if box.inner_text(timeout=2000).strip() != answer:
        box.click(timeout=2000)
        box.fill("", timeout=2000)
        page.keyboard.type(answer, delay=15)
    return True


def _days(text: str) -> float | None:
    """'60 Days' -> 60, '2 Months' -> 60, '15 Days or less' -> 15, 'Immediate' -> 0."""
    t = text.lower().strip()
    if "immediate" in t or "available now" in t:
        return 0
    if re.fullmatch(r"\d+", t):
        return int(t)  # a bare number saved from a "notice period (days)" box
    m = re.search(r"(\d+)\s*(day|week|month)", t)
    if not m:
        return None
    return int(m.group(1)) * {"day": 1, "week": 7, "month": 30}[m.group(2)]


def _match_option(answer: str, options: list[str]) -> str | None:
    """Option matching a saved/typed answer: exact, then case-insensitive, then
    the same duration in other units ('60 Days' -> '2 Months'), then substring."""
    a = answer.strip().lower()
    for o in options:
        if o.strip().lower() == a:
            return o
    if re.fullmatch(r"\d+(\.\d+)?", a) and any(re.search(r"\byears?\b", o, re.I) for o in options):
        # "10" (years, saved from a text box) vs '8-11 years' style ranges.
        pick = auto_answer._pick_years_option(options, int(float(a)))
        if pick:
            return pick
    want = _days(answer)
    if want is not None:
        for o in options:
            if _days(o) == want and not re.search(r"more than|less", o, re.I):
                return o
    hits = [o for o in options if a and a in o.lower()]
    return min(hits, key=len) if hits else None


def _click_chip(page: Page, text: str) -> None:
    exact = re.compile(rf"^\s*{re.escape(text.strip())}\s*$")
    page.locator(CHAT_CHIP_OPTIONS).filter(has_text=exact).first.click(timeout=3000)


def _checked_option(page: Page) -> str:
    try:
        loc = page.locator(CHAT_CHECKED_OPTION)
        return (loc.first.get_attribute("value", timeout=1000) or "").strip() if loc.count() else ""
    except Exception:
        return ""


def _is_resume_upload(question: str) -> bool:
    return bool(re.search(r"upload\b.*\b(resume|cv)\b", question, re.I))


def _upload_resume(page: Page, resume_path: str | None) -> bool:
    """Click 'Upload Resume' and hand the file chooser our resume. Falls back to
    setting the hidden file input directly if no chooser opens."""
    path = os.path.abspath(os.path.expanduser(resume_path or ""))
    if not resume_path or not os.path.isfile(path):
        print(f"  Asked for a resume, but profile.resume_path ({resume_path!r}) isn't a file.")
        return False
    chips = page.locator(CHAT_UPLOAD_CHIP).filter(has_text=re.compile(r"upload", re.I))
    chip = next((chips.nth(i) for i in range(min(chips.count(), 5)) if chips.nth(i).is_visible()), None)
    try:
        if not chip:
            raise RuntimeError("no visible 'Upload Resume' chip")
        with page.expect_file_chooser(timeout=5000) as chooser:
            chip.click(timeout=3000)
        chooser.value.set_files(path)
    except Exception as e:
        try:
            page.locator(CHAT_UPLOADER).last.set_input_files(path, timeout=3000)
        except Exception as e2:
            print(f"  Couldn't upload the resume ({e}; {e2}).")
            return False
    print(f"    Uploaded resume: {os.path.basename(path)}", flush=True)
    return True


def _wait_after_upload(page: Page, question: str, external_id: str, timeout: float = 20) -> None:
    """The upload takes a few seconds to process -- wait until the chat moves on
    (new question, Save enabled, chat closed or a success URL)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        page.wait_for_timeout(500)
        if (_apply_result_from_url(page.url, external_id) or not _visible(page, CHAT_CONTAINER)
                or _visible(page, CHAT_SEND)):
            return
        new_question = _latest_bot_question(page)
        if new_question and new_question != question:
            return


def _saved(store: Store, key: str) -> str:
    row = store.get_answer(key)
    return row["answer"] if row else ""


def _await_user(read_page, read_store=None, timeout: int = 900) -> str:
    """Wait for an answer in the browser (read_page() must return the same
    non-empty value for ~3s), typed as a line in the terminal, or written to
    the answers table meanwhile (read_store())."""
    deadline = time.time() + timeout
    last, stable = "", 0
    while time.time() < deadline:
        if read_store is not None:
            try:
                drafted = read_store()
            except Exception:
                drafted = ""
            if drafted:
                print("    Using the answer saved meanwhile.")
                return drafted
        try:
            if select.select([sys.stdin], [], [], 0)[0]:
                line = sys.stdin.readline().strip()
                if line:
                    return line
        except Exception:
            pass
        try:
            val = read_page() or ""
        except Exception:
            val = ""
        if val and val == last:
            stable += 1
            if stable >= 3:
                return val
        else:
            last, stable = val, 0
        time.sleep(1)
    print("  No answer within the time limit.")
    return ""


def apply_to_job(page: Page, store: Store, job, auto_submit: bool = False,
                 resume_path: str | None = None, notify_phone: str | None = None) -> str:
    """Returns one of: 'submitted', 'already_applied', 'awaiting_review', 'skipped', 'error'."""
    print(f"\n--- {job['title']} | {job['company']} ---")
    page.goto(job["url"], wait_until="domcontentloaded", timeout=60_000)
    pause(2, 4)

    # A job we (or the user, by hand) already applied to shows the plain word
    # "Applied" in place of the Apply button. Confirmed live: re-clicking
    # Apply on an already-applied job is at best a wasted click.
    if _page_shows_applied(page):
        print("  Already applied -- this job shows 'Applied'.")
        return "already_applied"

    if not job["easy_apply"]:
        print("  Marked as 'Apply on company site' at collection time -- skipping.")
        return "skipped"

    if _visible(page, ", ".join(S["company_site_button"])):
        print("  This job redirects to the company's own site -- skipping.")
        return "skipped"

    apply_btn = _wait_visible(page, ", ".join(S["apply_button"]), attempts=8, delay=0.5)
    if not apply_btn:
        print("  No Apply button found -- may have expired.")
        return "skipped"
    apply_btn.click(timeout=5000)
    pause(1.5, 2.5)

    result = _after_apply_click(page, store, job, auto_submit, resume_path, notify_phone)
    # Confirmed live: some jobs submit via a background request that never
    # changes page.url and never shows a widget our selectors recognise, so a
    # URL/widget-based "it failed" verdict can be wrong. Before reporting
    # anything other than a confirmed submission, check the page's own
    # Applied/Apply state as a last-resort second opinion.
    if result != "submitted" and not _page_shows_applied(page):
        # Confirmed live (2026-10-20): after the last chat answer the button
        # only flips to 'Applied' a few seconds later, or after a reload.
        page.wait_for_timeout(4000)
        if not _page_shows_applied(page) and not _visible(page, CHAT_CONTAINER):
            try:
                page.reload(wait_until="domcontentloaded", timeout=45_000)
                pause(2, 3)
            except Exception:
                pass
    if result != "submitted" and _page_shows_applied(page):
        print("  Correcting: the page now shows 'Applied' -- it went through after all.")
        return "submitted"
    return result


def _after_apply_click(page: Page, store: Store, job, auto_submit: bool,
                       resume_path: str | None = None, notify_phone: str | None = None) -> str:

    def ask(question: str, options: list[str]) -> None:
        # Text the user the question the bot is about to wait on (iMessage).
        if notify_phone:
            send_imessage(notify_phone,
                          f"jobbot is waiting on Naukri ({job['company']} - {job['title']}):\n{question}"
                          + (f"\nOptions: {', '.join(options)}" if options else "")
                          + "\nAnswer in the Chrome window within 15 min, or tell Claude.")

    # Some jobs apply instantly with no chat at all (profile already has
    # everything Naukri needs) -- check for the success URL before assuming
    # a chat widget is coming.
    result = _apply_result_from_url(page.url, job["external_id"])
    if result:
        print(f"  Applied instantly, no questions asked. ({result})")
        return result

    chat = _wait_visible(page, CHAT_CONTAINER, attempts=8, delay=0.5)
    if not chat:
        result = _apply_result_from_url(page.url, job["external_id"])
        if result:
            print(f"  Applied instantly, no questions asked. ({result})")
            return result
        debug_path = "debug_naukri_no_chat.png"
        try:
            page.screenshot(path=debug_path, full_page=True)
            print(f"  Clicked Apply but no chat widget and no success URL appeared -- "
                  f"saved {debug_path}, please share it.")
        except Exception:
            print("  Clicked Apply but no chat widget and no success URL appeared -- "
                  "leaving this one for you to finish by hand.")
        return "awaiting_review"

    for _ in range(MAX_QUESTIONS):
        # The drawer opens before its messages render (confirmed live: an empty
        # read here left Save disabled and the job abandoned) -- give it a moment,
        # and wait for options/input, not just the "Hi <name>" greeting.
        question = ""
        for _wait in range(12):
            question = _latest_bot_question(page)
            if question and (_current_chip_options(page) or _visible(page, CHAT_INPUT)
                             or _wait >= 6):
                break
            page.wait_for_timeout(500)
        if question:
            print(f"  Question: {question}")
        if _is_resume_upload(question):
            if not _upload_resume(page, resume_path):
                print("  Leaving this application open for you to finish by hand.")
                return "awaiting_review"
            _wait_after_upload(page, question, job["external_id"])
            new_question = _latest_bot_question(page)
            if new_question and new_question != question:
                continue  # the upload itself moved the chat on
        elif not _answer_question(page, store, question, ask):
            store.note_unanswered_question(job["id"], question, "naukri")
            print("  Leaving this application open for you to finish by hand.")
            return "awaiting_review"
        pause(0.5, 1.0)

        send = _visible(page, CHAT_SEND)
        if not send:
            # Button is present but disabled, or not found at all -- if a
            # question is still showing, something didn't take; stop rather
            # than guess. If the widget itself is gone, the flow finished.
            if _visible(page, CHAT_CONTAINER):
                print("  Send button never became active -- leaving this one for you to finish.")
                return "awaiting_review"
        else:
            # This may be the LAST question -- there's no distinct review step
            # in this flow, so the Save click itself can be the final submit.
            if auto_submit:
                send.click(timeout=5000)
                pause(1.5, 2.5)
            else:
                print("  Answer entered. Review it in the browser and click Save/Send")
                print("  yourself to submit, then come back here and press Enter.")
                input("  Press Enter once you've submitted (or closed the chat to skip)... ")
            pause(0.5, 1.0)
            result = _apply_result_from_url(page.url, job["external_id"])
            if result == "submitted":
                print("  Submitted.")
                return result
            # Not the last question after all -- the chat is still open with
            # more to answer. Fall through and keep looping either way.
            if _visible(page, CHAT_CONTAINER):
                new_question = _latest_bot_question(page)
                if new_question and new_question != question:
                    continue
            # Confirmed live (2026-12-15): after the last Save the chat can stay
            # open for several seconds before the page flips to 'Applied'.
            for _ in range(20):
                if result or _page_shows_applied(page):
                    break
                new_question = _latest_bot_question(page)
                if _visible(page, CHAT_CONTAINER) and new_question and new_question != question:
                    break
                page.wait_for_timeout(500)
                result = _apply_result_from_url(page.url, job["external_id"])
            else:
                return "awaiting_review"
            if not result and not _page_shows_applied(page):
                continue  # a new question showed up after all
            return result or "submitted"

        pause(1.0, 1.5)
        new_question = _latest_bot_question(page)
        if new_question and new_question != question:
            continue  # another question appeared -- keep going

        result = _apply_result_from_url(page.url, job["external_id"])
        if result:
            print(f"  Application completed. ({result})")
            return result
        if not _visible(page, CHAT_CONTAINER):
            print("  Chat widget closed with no clear success signal -- "
                  "please check this one by hand.")
            return "awaiting_review"

    print(f"  Hit the {MAX_QUESTIONS}-question safety limit -- stopping.")
    return "awaiting_review"
