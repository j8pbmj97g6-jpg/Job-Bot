"""Walks Indeed Apply (smartapply.indeed.com) for a collected Indeed job.

The job page's "Apply with Indeed" link ([data-testid=viewjob-indeed-apply],
2026-12) opens a multi-step form on smartapply.indeed.com, one module per
page, with the module in the URL path (.../resume-selection-module/...,
.../questions-module/questions/1, ...) and a "Continue" button. Employer
questions are form fields whose name starts with "q_"; labels end with "*"
when required. Hashed css-* classes change every build, so only names, ids,
roles and visible text are used.

Answers come from the same bank and rules as the other appliers: a saved
answer (answers table, via canonicalize), else auto_answer.guess. Optional
questions are skipped (user's choice). A required question with no answer
is noted in review_queue and the job is abandoned -- scheduled runs never
wait. dry_run fills everything but stops before Submit.
"""

from __future__ import annotations

import re
import time

from playwright.sync_api import Page

from . import auto_answer
from .answer_aliases import canonicalize
from .apply_naukri import _match_option
from .browser import pause
from .db import Store

APPLY_LINK = "[data-testid='viewjob-indeed-apply']"
CONTINUE = re.compile(r"^\s*(Continue|Review your application)\s*$", re.I)
SUBMIT = re.compile(r"^\s*Submit( your application)?\s*$", re.I)
SUCCESS_TEXT = re.compile(r"application has been submitted|you.ve applied|application submitted", re.I)
MAX_STEPS = 15

# One entry per question ("q_" field name): type, label, options, required, current value.
QUESTIONS_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const text = e => e ? (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim() : '';
  const labelFor = e => e.id ? text(document.querySelector(`label[for="${CSS.escape(e.id)}"]`)) : '';
  const groups = new Map();
  for (const e of document.querySelectorAll("input[name^='q_'], select[name^='q_'], textarea[name^='q_']")) {
    if (!groups.has(e.name)) groups.set(e.name, []);
    groups.get(e.name).push(e);
  }
  const out = [];
  for (const [name, els] of groups) {
    const e = els[0];
    const kind = e.tagName === 'SELECT' ? 'select' : e.tagName === 'TEXTAREA' ? 'text'
               : (e.type === 'radio' || e.type === 'checkbox') ? e.type : 'text';
    if (!els.some(vis) && !els.some(x => vis(x.closest('label') || x.parentElement || x))) continue;
    let label = '', options = [], value = '';
    if (kind === 'radio' || kind === 'checkbox') {
      const box = e.closest('fieldset') || e.closest('[role=radiogroup],[role=group]');
      const lab = box && (box.querySelector('legend') ||
                  (box.getAttribute('aria-labelledby') && document.getElementById(box.getAttribute('aria-labelledby'))));
      label = text(lab);
      options = els.map(x => labelFor(x) || text(x.closest('label')) || x.value);
      value = els.filter(x => x.checked).map(x => labelFor(x) || x.value).join(', ');
    } else {
      label = labelFor(e) || e.getAttribute('aria-label') || '';
      if (kind === 'select') {
        options = [...e.options].map(o => o.text.trim()).filter(t => t && !/^(select|choose|--)/i.test(t));
        value = e.selectedIndex > 0 ? e.options[e.selectedIndex].text.trim() : '';
      } else value = (e.value || '').trim();
    }
    const required = els.some(x => x.required || x.getAttribute('aria-required') === 'true') || /\*\s*$/.test(label);
    out.push({name, kind, label, options, value, required, ids: els.map(x => x.id)});
  }
  return out;
}
"""


class _NeedsReview(Exception):
    pass


def _clean(label: str) -> str:
    return re.sub(r"[\s ]*\*\s*$", "", label.replace(" ", " ")).strip()


def _answer(store: Store, question: str, kind: str, options: list[str]) -> str | None:
    """Saved answer (if it fits the options), else a rule-based guess (saved for next time)."""
    key = canonicalize(question) or question
    row = store.get_answer(key)
    if row:
        ans = row["answer"]
        if not options or _match_option(ans, options):
            return ans
    guess_kind = {"radio": "radio", "checkbox": "radio", "select": "select"}.get(kind, "text")
    guessed = auto_answer.guess(question, guess_kind, options or None)
    if guessed:
        print(f"    Auto-answered (best guess): \"{question[:70]}\" -> {guessed}", flush=True)
        store.put_answer(key, guessed, "chip" if options else "text", display_question=question)
    return guessed


def _fill_questions(page: Page, store: Store, job_id: int | None) -> None:
    for q in page.evaluate(QUESTIONS_JS):
        question = _clean(q["label"])
        if not question or q["value"]:
            continue  # nothing to read, or Indeed pre-filled it (e.g. current location)
        if not q["required"]:
            print(f"    Optional, skipped: \"{question[:70]}\"")
            continue
        ans = _answer(store, question, q["kind"], q["options"])
        if not ans:
            if job_id is not None:
                store.note_unanswered_question(job_id, question, q["kind"])
            print(f"    No saved answer for \"{question[:70]}\" -- noted for review, skipping this job.")
            raise _NeedsReview(question)
        field = page.locator(f"[name='{q['name']}']")
        if q["kind"] == "text":
            field.first.fill(ans, timeout=5000)
        elif q["kind"] == "select":
            field.first.select_option(label=_match_option(ans, q["options"]) or ans, timeout=5000)
        else:
            pick = _match_option(ans, q["options"])
            if not pick:
                raise _NeedsReview(question)
            i = q["options"].index(pick)
            page.locator(f"label[for='{q['ids'][i]}']").first.click(timeout=5000)
        pause(0.3, 0.8)


def _pick_resume(page: Page, resume_name: str | None, resume_path: str | None) -> None:
    """Resume step: keep/choose the uploaded file named resume_name."""
    if not resume_name:
        return
    label = page.locator("label").filter(has_text=re.compile(re.escape(resume_name)))
    if label.count():
        radio = page.locator(f"#{label.first.get_attribute('for')}") if label.first.get_attribute("for") else None
        if not (radio and radio.count() and radio.is_checked()):
            label.first.click(timeout=5000)
        print(f"    Selected resume: {resume_name}")
    elif resume_path:
        page.locator("input[type=file]").first.set_input_files(resume_path, timeout=8000)
        print(f"    Uploaded resume: {resume_path}")
        pause(3, 4)


def _signature(page: Page) -> str:
    try:
        heads = page.locator("h1, h2, legend").all_inner_texts()
    except Exception:
        heads = []
    return page.url + "|" + "|".join(h.strip() for h in heads)


def _button(page: Page, name: re.Pattern):
    btn = page.get_by_role("button", name=name)
    for i in range(min(btn.count(), 5)):
        if btn.nth(i).is_visible():
            return btn.nth(i)
    return None


def _submitted(page: Page) -> bool:
    if "post-apply" in page.url:
        return True
    try:
        return bool(SUCCESS_TEXT.search(page.inner_text("body", timeout=3000)))
    except Exception:
        return False


def _header_text(page: Page) -> str:
    """Job page text above the description (title, company, pay, job type, buttons)."""
    try:
        body = page.inner_text("body", timeout=5000)
    except Exception:
        return ""
    i = body.find("Full job description")
    return body[:i] if i > 0 else body[:3000]


def apply_to_job(page: Page, store: Store, job, auto_submit: bool = False,
                 resume_name: str | None = None, resume_path: str | None = None,
                 dry_run: bool = False) -> str:
    """Returns 'submitted', 'already_applied', 'skipped', 'needs_review',
    'awaiting_review', 'dry_run' or 'error'."""
    print(f"\n--- {job['title']} | {job['company']} ---")
    page.goto(job["url"], wait_until="domcontentloaded", timeout=60_000)
    pause(3, 5)
    header = _header_text(page)
    if any(ln.strip() == "Applied" for ln in header.splitlines()):
        print("  Already applied -- the job page shows 'Applied'.")
        return "already_applied"
    # User: no contract roles (2026-12-16).
    if re.search(r"\bContractual\b", header) and not re.search(r"\bPermanent\b", header):
        print("  Contract / temporary role -- skipping (you said no contract roles).")
        return "skipped"
    link = page.locator(APPLY_LINK)
    if not link.count():
        print("  No 'Apply with Indeed' button (company-site only, or expired) -- skipping.")
        return "skipped"

    pages_before = len(page.context.pages)
    link.first.click(timeout=8000)
    pause(4, 6)
    if len(page.context.pages) > pages_before:
        page = page.context.pages[-1]
        page.wait_for_load_state("domcontentloaded")
        pause(2, 3)

    try:
        for _ in range(MAX_STEPS):
            if _submitted(page):
                print("  Submitted.")
                return "submitted"
            # Each module renders a moment after its URL changes -- wait for its buttons.
            for _ in range(20):
                if _button(page, SUBMIT) or _button(page, CONTINUE):
                    break
                page.wait_for_timeout(500)
            submit = _button(page, SUBMIT)
            if submit:
                if dry_run or not auto_submit:
                    print("  Reached the review step -- stopping before Submit (dry run).")
                    return "dry_run" if dry_run else "awaiting_review"
                submit.click(timeout=8000)
                for _ in range(20):
                    page.wait_for_timeout(750)
                    if _submitted(page):
                        print("  Submitted.")
                        return "submitted"
                print("  Clicked Submit but saw no confirmation -- please check this one.")
                return "awaiting_review"

            if "resume-selection" in page.url:
                _pick_resume(page, resume_name, resume_path)
            _fill_questions(page, store, job["id"] if "id" in job.keys() else None)

            cont = _button(page, CONTINUE)
            if not cont:
                names = [b.strip() for b in page.get_by_role("button").all_inner_texts() if b.strip()][:12]
                print(f"  No Continue or Submit button on {page.url[:80]} -- leaving this one. "
                      f"Buttons: {names}")
                return "awaiting_review"
            before = _signature(page)
            cont.click(timeout=8000)
            moved = False
            for _ in range(16):
                page.wait_for_timeout(500)
                if _signature(page) != before:
                    moved = True
                    break
            if not moved:
                errors = [t.strip() for t in page.locator("[role=alert], [id*='error'], [class*='rror']")
                          .all_inner_texts() if t.strip()][:3]
                print(f"  Indeed didn't accept this step ({'; '.join(errors) or 'no message'}) -- skipping.")
                return "needs_review"
            pause(1, 2)
        print(f"  Hit the {MAX_STEPS}-step safety limit -- stopping.")
        return "awaiting_review"
    except _NeedsReview:
        return "needs_review"
    finally:
        if page is not page.context.pages[0]:
            try:
                page.close()
            except Exception:
                pass
