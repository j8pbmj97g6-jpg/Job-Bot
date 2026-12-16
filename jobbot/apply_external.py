"""Fill application forms on external career sites (any ATS).

Generic, label-driven: on every page it lists the visible form controls with
the text that labels them, fills each one from (in order) the user's contact
details, the `answers` table (same keys/aliases the LinkedIn applier uses),
question_matcher, and auto_answer's best-guess rules. Resume upload boxes get
profile.resume_path. Anything still unknown waits for the user to answer it in
the browser (read back and saved, as on LinkedIn).

Then: Next/Continue is clicked when the page is complete; Submit is clicked
only when external_auto_submit is on, every required field is filled and no
CAPTCHA is visible. Sign-up / sign-in pages get the shared email + password
(external_credentials) filled in, but the user clicks Create Account / Sign
In. A "thank you for applying" page records the job as applied.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import BrowserContext, Page

from . import auto_answer, question_matcher
from .answer_aliases import canonicalize
from .apply_linkedin import _await_answer
from .browser import pause
from .db import Store
from .resolve_external import classify

# ---------- page reading ----------

# Tags every visible control with data-jb (a stable handle for Python) and
# returns one record per question: text inputs/selects/files individually,
# radio and checkbox groups once per group.
FIELDS_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)
                   && getComputedStyle(e).visibility !== 'hidden';
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const chrome = e => !!e.closest('header, footer, nav, [role=navigation], [role=search], [role=banner]');
  // SmartRecruiters (and other web-component forms) put fields inside shadow
  // roots, which document.querySelectorAll doesn't enter -- search them too.
  const deep = (sel, root = document) => {
    const found = [...root.querySelectorAll(sel)];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) found.push(...deep(sel, el.shadowRoot));
    return found;
  };
  let curRoot = document;  // the (shadow) root of the control being labelled
  const textOf = id => { const n = curRoot.getElementById ? curRoot.getElementById(id) : null; return n ? n.innerText : ''; };
  function labelFor(e) {
    curRoot = e.getRootNode();
    if (e.getAttribute('aria-labelledby'))
      return clean(e.getAttribute('aria-labelledby').split(/\s+/).map(textOf).join(' '));
    if (e.id) { const l = curRoot.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l && clean(l.innerText)) return clean(l.innerText); }
    const wrap = e.closest('label'); if (wrap && clean(wrap.innerText)) return clean(wrap.innerText);
    if (e.getAttribute('aria-label')) return clean(e.getAttribute('aria-label'));
    // Nearest ancestor (up to 4 levels) that has its own text besides this control.
    let n = e.parentElement;
    for (let i = 0; i < 4 && n; i++, n = n.parentElement) {
      const l = n.querySelector('label, legend');
      if (l && clean(l.innerText) && !l.contains(e)) return clean(l.innerText);
      const t = clean(n.innerText);
      if (t && t.length < 300 && !/^select\.*$/i.test(t)) return t;
    }
    return clean(e.getAttribute('placeholder') || e.getAttribute('name') || '');
  }
  function groupLabel(e) {
    curRoot = e.getRootNode();
    const fs = e.closest('fieldset'); if (fs) { const lg = fs.querySelector('legend'); if (lg) return clean(lg.innerText); }
    const rg = e.closest('[role=radiogroup], [role=group]');
    if (rg) { const t = rg.getAttribute('aria-label') || (rg.getAttribute('aria-labelledby') ? textOf(rg.getAttribute('aria-labelledby')) : ''); if (t) return clean(t); }
    let n = e.parentElement;
    for (let i = 0; i < 5 && n; i++, n = n.parentElement) {
      const sib = n.previousElementSibling;
      if (sib && clean(sib.innerText) && clean(sib.innerText).length < 300) return clean(sib.innerText);
    }
    return '';
  }
  const out = [], groups = {};
  let k = 0;
  for (const e of deep('input, select, textarea, [role=combobox], button[aria-haspopup=listbox]')) {
    if (e.matches('button[aria-haspopup=listbox]')) {
      // Workday dropdown ("State", "Phone Device Type"): a button that opens a listbox.
      if (e.disabled || chrome(e) || !vis(e)) continue;
      const id = 'f' + (k++);
      e.setAttribute('data-jb', id);
      const shown = clean(e.innerText);
      // Its aria-labelledby includes the button's own text ("Select One Required"),
      // which hid the real question and got a blind "Yes" (Northern Trust, 2026-10-22).
      const strip = t => clean(t).replace(/\s*(select one|select)\s*(required)?\s*$/i, '').replace(/\s*\*\s*$/, '');
      let lab = strip(e.getAttribute('aria-label') || '');
      if (!lab) {
        const ff = e.closest('[data-automation-id^="formField"], fieldset, [role=group]');
        const l = ff && ff.querySelector('label, legend');
        lab = l ? strip(l.innerText) : '';
      }
      // No generic labelFor() fallback: its ancestor-text walk can pick up a
      // neighbouring question. Unlabelled -> left to the user.
      out.push({kind: 'combobox', inputType: 'listbox', handle: id, label: lab,
                required: e.getAttribute('aria-required') === 'true' || /required|\*/i.test(e.getAttribute('aria-label') || ''),
                value: /^select( one)?$/i.test(shown) ? '' : shown, name: e.name || '', elid: e.id || ''});
      continue;
    }
    const type = (e.getAttribute('type') || e.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (e.disabled || chrome(e) || e.classList.contains('iti__search-input')) continue;
    if (type !== 'file' && !vis(e)) continue;          // file inputs are often visually hidden
    const id = 'f' + (k++);
    e.setAttribute('data-jb', id);
    const required = e.required || e.getAttribute('aria-required') === 'true';
    if (type === 'radio' || type === 'checkbox') {
      const gname = e.name || id;
      const optLabel = labelFor(e);
      if (!groups[gname]) {
        groups[gname] = {kind: type, name: gname, label: groupLabel(e), options: [], handles: [], checked: [], required};
        out.push(groups[gname]);
      }
      const g = groups[gname];
      g.options.push(optLabel); g.handles.push(id); g.checked.push(e.checked);
      g.required = g.required || required;
      continue;
    }
    const rec = {kind: type === 'select' ? 'select' : type === 'textarea' ? 'textarea'
                       : type === 'file' ? 'file' : e.getAttribute('role') === 'combobox' ? 'combobox' : 'text',
                 inputType: type, handle: id, label: labelFor(e), required,
                 value: e.value || '', name: e.name || '', elid: e.id || '',
                 iti: !!e.closest('.iti')};
    if (e.tagName === 'SELECT') {
      rec.options = [...e.options].map(o => clean(o.text));
      rec.value = e.selectedIndex > 0 ? clean(e.options[e.selectedIndex].text) : '';
    }
    out.push(rec);
  }
  return out;
}
"""

# Tags and returns the index of the first visible button/link matching a regex
# (Python patterns used here are also valid JS regexes; matched case-insensitively).
BUTTON_JS = r"""
(src) => {
  const rx = new RegExp(src, 'i');
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)
                   && getComputedStyle(e).visibility !== 'hidden';
  const deep = (sel, root = document) => {  // also inside shadow roots (see FIELDS_JS)
    const found = [...root.querySelectorAll(sel)];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) found.push(...deep(sel, el.shadowRoot));
    return found;
  };
  window.__jbBtn = (window.__jbBtn || 0) + 1;
  for (const e of deep('button, a, [role=button], [role=link], input[type=submit], input[type=button]')) {
    if (!vis(e) || e.disabled || e.getAttribute('aria-disabled') === 'true') continue;
    const aria = clean(e.getAttribute('aria-label'));
    const texts = [clean(e.innerText), clean(e.value), aria, aria.split(/\.\s/)[0].replace(/\.$/, '')];
    if (texts.some(t => t && rx.test(t))) {
      e.setAttribute('data-jbbtn', window.__jbBtn);
      return window.__jbBtn;
    }
  }
  return null;
}
"""

CONFIRM_RE = re.compile(
    r"thank you for (applying|your (application|interest))|application (has been |was )?"
    r"(submitted|received|sent)|successfully (applied|submitted)|we.ve received your application",
    re.I,
)
SUBMIT_RE = re.compile(r"^(submit( (my |your )?application)?|send application|apply|apply now|finish|complete application)$", re.I)
NEXT_RE = re.compile(r"^(next|continue|save (and|&) continue|proceed|next step|save & next)$", re.I)
APPLY_RE = re.compile(r"^(apply( now| for this job| online| to job)?|i.m interested|(continue|resume) (my |your )?application)$", re.I)
ACCOUNT_RE = re.compile(r"create account|sign up|register|sign in|log ?in", re.I)
CREATE_RE = re.compile(r"^(create (an |my |new )?(account|profile)|sign up|register|new user\??|"
                       r"start (an |your |new )?application|"
                       r"(don.t|do not) have an account\??( sign up| create one| register)?)"
                       r"( now| here| today)?$", re.I)
# User's choice (2026-10-22): let the site read the resume rather than typing work history.
START_AUTOFILL_RE = re.compile(r"^(autofill (with|from) (my )?(resume|cv)|apply with (resume|cv)|upload (your |my )?(resume|cv))$", re.I)
START_LAST_RE = re.compile(r"^use my last application$", re.I)
START_MANUAL_RE = re.compile(r"^apply manually$", re.I)
SIGNIN_RE = re.compile(r"^(sign ?in|log ?in|login|continue|next|submit)$", re.I)
VERIFY_RE = re.compile(r"verif(y|ication) (code|email|your email|link)|check your (e-?mail|inbox)|"
                       r"we.ve sent (you )?(an? )?(e-?mail|code|link)|enter the code", re.I)
PW_RULES_RE = re.compile(r"password (must|should|does not meet|requirements?|is too)", re.I)
BAD_LOGIN_RE = re.compile(r"(invalid|incorrect|wrong) (e-?mail|user ?name|password|credentials)|"
                          r"(e-?mail|user ?name|password) (is )?(invalid|incorrect)|account (is )?locked", re.I)
SEARCH_RE = re.compile(r"\b(search|keyword|newsletter|subscribe|job alert)\b", re.I)
CONSENT_RE = re.compile(r"\b(agree|consent|acknowledge|privacy|terms|accept|certify|confirm that)\b", re.I)
RESUME_RE = re.compile(r"\b(resume|cv|curriculum)\b", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[\s*:]+$", "", re.sub(r"\s+", " ", s or "")).strip()


class ExternalApplier:
    def __init__(self, store: Store, cfg: dict):
        self.store = store
        prof = cfg.get("profile", {})
        self.resume = str(Path(prof.get("resume_path", "./resume.pdf")).resolve())
        self.auto_submit = bool(cfg.get("applier", {}).get("external_auto_submit", True))
        self.job_source = "linkedin"
        self.uploaded_on: set[str] = set()
        contact = prof.get("contact", {}) or {}
        name = (contact.get("name") or "").split()
        line = contact.get("line", "")
        cred = store.conn.execute(
            "SELECT email, password FROM external_credentials ORDER BY id LIMIT 1").fetchone()
        email_m = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", line)
        phone_m = re.search(r"\+?\d[\d -]{8,}\d", line)
        li_m = re.search(r"linkedin\.com/in/[\w-]+", line)
        self.email = (cred["email"] if cred else None) or (email_m.group(0) if email_m else "")
        self.password = cred["password"] if cred else None
        digits = re.sub(r"\D", "", phone_m.group(0)) if phone_m else ""
        self.profile = {
            "first_name": name[0] if name else "",
            "last_name": " ".join(name[1:]) if len(name) > 1 else "",
            "full_name": " ".join(name),
            "email": self.email,
            "phone": digits[-10:],
            "linkedin": f"https://www.{li_m.group(0)}" if li_m else "",
            "city": auto_answer.HOME_CITY,
            "country": "India",
        }

    # ---------- answers ----------

    def _profile_value(self, label: str, input_type: str) -> str | None:
        l = label.lower()
        if input_type == "password" or "password" in l:
            return self.password
        if input_type == "email" or re.search(r"\be-?mail\b", l):
            return self.profile["email"]
        if re.search(r"\bfirst\s*name|given name|forename", l):
            return self.profile["first_name"]
        if re.search(r"\b(last|family)\s*name|surname", l):
            return self.profile["last_name"]
        if re.search(r"^(full\s*)?name\*?$|your name|legal name", l):
            return self.profile["full_name"]
        if input_type == "tel" or re.search(r"\b(phone|mobile|contact number)\b", l):
            return self.profile["phone"]
        if "linkedin" in l:
            return self.profile["linkedin"]
        if re.fullmatch(r"(country|country of residence|current country|location \(country\))\*?", l):
            return self.profile["country"]
        return None

    def _known_answer(self, label: str, kind: str, input_type: str, options: list[str] | None):
        """(answer, lookup_key, source) or (None, key, None)."""
        v = self._profile_value(label, input_type)
        if v:
            return v, None, "profile"
        canon = canonicalize(label)
        key = canon or label
        cached = self.store.get_answer(key)
        if not cached and canon is None:
            matched = question_matcher.find_matching_question(self.store, label)
            if matched:
                key, cached = matched, self.store.get_answer(matched)
        if cached:
            return cached["answer"], key, "saved"
        ftype = "text" if kind in ("text", "textarea", "combobox") else kind
        guess = auto_answer.guess(label, ftype, options)
        if guess and self.job_source == "naukri" and re.search(r"how did you (hear|find|learn)", label, re.I):
            # auto_answer assumes LinkedIn; this job came from Naukri.
            naukri = [o for o in options or [] if re.search(r"naukri", o, re.I)]
            boards = [o for o in options or [] if re.search(r"job (board|site|portal)|other", o, re.I)]
            guess = (naukri or boards or [None])[0] if options else "Naukri"
            if guess is None:
                return None, key, None
            return guess, None, "guess"  # don't save: the answer depends on the job's source
        if guess:
            return guess, key, "guess"
        return None, key, None

    # ---------- filling ----------

    @staticmethod
    def _pick_option(options: list[str], answer: str) -> int | None:
        a = answer.strip().lower()
        for i, o in enumerate(options):
            if o.strip().lower() == a:
                return i
        for i, o in enumerate(options):
            if a and (a in o.lower() or o.strip().lower() in a) and o.strip():
                return i
        m = re.fullmatch(r"(\d+(?:\.\d+)?)", a)
        if m:  # numeric answer vs. range options ("8-10 years")
            pick = auto_answer._pick_years_option(options, int(float(m.group(1))))
            if pick:
                return options.index(pick)
        return None

    def _fill_text(self, page: Page, f: dict, value: str) -> bool:
        el = page.locator(f'[data-jb="{f["handle"]}"]')
        if f["inputType"] == "number":  # "60 Days" -> 60
            num = re.match(r"\s*(\d+(?:\.\d+)?)", value)
            if num:
                value = num.group(1)
        try:
            el.fill(value, timeout=5000)
            if f["kind"] == "combobox":
                pause(1.2, 2.0)
                el.press("ArrowDown")
                el.press("Enter")
            return True
        except Exception:
            return False

    def _menu_options(self, page: Page, el) -> list:
        try:
            el.click(timeout=5000, force=True)
        except Exception:
            return []
        page.wait_for_timeout(700)
        opts = page.locator("[role=listbox] [role=option], .select__option")
        return [opts.nth(i) for i in range(min(opts.count(), 60))]

    def _fill_combobox(self, page: Page, f: dict, label: str, key, ans, src) -> str:
        el = page.locator(f'[data-jb="{f["handle"]}"]')
        opts = self._menu_options(page, el)
        texts = [o.inner_text().strip() for o in opts]
        if texts:
            # Fixed list (e.g. Yes/No): re-resolve the answer against the real choices.
            if src not in ("profile", "saved"):
                ans2, key2, src2 = self._known_answer(label, "select", "", texts)
                if ans2:
                    ans, key, src = ans2, key2, src2
            idx = self._pick_option(texts, ans) if ans else None
            if idx is not None:
                opts[idx].click(timeout=5000)
                self._remember(key, texts[idx], "select", label, src)
                return "filled"
        if not ans or f.get("inputType") == "listbox":  # a button can't be typed into
            page.keyboard.press("Escape")
            return "unknown"
        # Async search list (country, city): type it and take the first match.
        try:
            el.fill("")
            el.type(ans, delay=60)
            page.wait_for_timeout(1500)
            el.press("Enter")
            self._remember(key, ans, "text", label, src)
            return "filled"
        except Exception:
            return "unknown"

    def _fill_one(self, page: Page, f: dict) -> str:
        """Returns 'filled', 'skip' (nothing to do) or 'unknown'."""
        label = _norm(f.get("label", ""))
        kind = f["kind"]
        if not label and kind in ("radio", "checkbox"):
            label = " / ".join(f.get("options") or [])  # e.g. a lone "I agree to the terms" box
        if not label and f.get("inputType") == "listbox":
            return "unknown"  # a dropdown whose question we can't read: never guess it
        if not label or SEARCH_RE.search(label):
            return "skip"

        if kind == "file":
            ident = f"{f.get('elid', '')} {f.get('name', '')}"
            if "cover" in ident.lower() or "cover" in label.lower():
                return "skip"
            # Workday's autofill step labels its box "Upload a file" -- the page
            # heading ("Autofill with Resume") is what says it's for the resume.
            generic = re.search(r"upload|select (a )?file|drop|attach|browse", label, re.I)
            if RESUME_RE.search(label) or RESUME_RE.search(ident) or (
                    generic and self._page_says(page, RESUME_RE)):
                # Once per page: the form is re-read whenever it changes (e.g. while
                # the user edits it), and Workday adds a new copy on every upload.
                where = page.url.split("?")[0]
                if where in self.uploaded_on:
                    return "skip"
                try:
                    page.locator(f'[data-jb="{f["handle"]}"]').set_input_files(self.resume, timeout=8000)
                    self.uploaded_on.add(where)
                    print(f"    Uploaded resume -> {label[:50]}")
                    return "filled"
                except Exception as e:
                    print(f"    Resume upload failed ({e.__class__.__name__}) -- please attach it by hand.")
            return "skip"

        if kind in ("radio", "checkbox"):
            if any(f["checked"]):
                return "skip"
            if kind == "checkbox" and len(f["options"]) == 1:
                opt = f["options"][0]
                if CONSENT_RE.search(opt) or CONSENT_RE.search(label):
                    page.locator(f'[data-jb="{f["handles"][0]}"]').check(force=True, timeout=5000)
                    print(f"    Ticked: {opt[:70]}")
                    return "filled"
                return "skip" if not f["required"] else "unknown"
            question = label or " / ".join(f["options"])
            ans, key, src = self._known_answer(question, "radio", "radio", f["options"])
            idx = self._pick_option(f["options"], ans) if ans else None
            if idx is None:
                return "unknown" if f["required"] or kind == "radio" else "skip"
            page.locator(f'[data-jb="{f["handles"][idx]}"]').check(force=True, timeout=5000)
            self._remember(key, f["options"][idx], "radio", question, src)
            return "filled"

        if f.get("value"):
            return "skip"  # already filled (by the site, autofill, or an earlier pass)

        options = [o for o in f.get("options") or [] if o]
        ans, key, src = self._known_answer(label, kind, f.get("inputType", ""), options or None)
        if not ans and kind != "combobox":
            return "unknown"
        if kind == "select":
            idx = self._pick_option(f["options"], ans)
            if idx is None:
                return "unknown"
            page.locator(f'[data-jb="{f["handle"]}"]').select_option(index=idx, timeout=5000)
            self._remember(key, f["options"][idx], "select", label, src)
            return "filled"
        if f.get("iti") and src == "profile" and f.get("inputType") == "tel":
            ans = "+91" + ans
        if kind == "combobox":
            return self._fill_combobox(page, f, label, key, ans, src)
        if self._fill_text(page, f, ans):
            self._remember(key, ans, "text", label, src)
            return "filled"
        return "unknown"

    def _remember(self, key, answer, field_type, label, src):
        if src == "guess":
            print(f"    Auto-answered (best guess): \"{label[:70]}\" -> {answer}")
        if src in ("guess", "saved") and key:
            self.store.put_answer(key, answer, field_type, display_question=label)

    def _ask_user(self, page: Page, f: dict) -> None:
        """Wait for the user to fill one field in the browser, then save it."""
        label = _norm(f.get("label", "")) or " / ".join(f.get("options", []))
        handle = f.get("handle") or (f.get("handles") or [None])[0]
        key = canonicalize(label) or label
        from_store = {}

        def read() -> str:
            # An answer written into the answers table while we wait (the user's
            # 2026-10-22 instruction: essay answers are drafted from the resume by
            # the Claude session running the bot) is taken as if typed here.
            saved = self.store.get_answer(key)
            if saved and f["kind"] in ("text", "textarea"):
                from_store["answer"] = saved["answer"]
                return saved["answer"]
            if f["kind"] in ("radio", "checkbox"):
                for h, opt in zip(f["handles"], f["options"]):
                    if page.locator(f'[data-jb="{h}"]').is_checked(timeout=2000):
                        return opt
                return ""
            el = page.locator(f'[data-jb="{handle}"]')
            if f["kind"] == "select":
                return el.evaluate("e => e.selectedIndex > 0 ? e.options[e.selectedIndex].text : ''", timeout=2000)
            # Typed answers count only once the user has left the box: a pause
            # mid-sentence ("mainly because of") was read as the final answer and
            # the form got submitted half-written (confirmed live, 2026-10-22).
            if el.evaluate("e => e === document.activeElement", timeout=2000):
                return ""
            return el.input_value(timeout=2000)

        answer, source = _await_answer(label, read, options=f.get("options"), timeout=600, page=page)
        if source in ("closed", "timeout"):
            return source
        if answer and answer == from_store.get("answer"):
            page.locator(f'[data-jb="{handle}"]').fill(answer)
            print(f"    Filled the drafted answer: {answer.strip()[:80]}")
            return "store"
        if answer and f.get("inputType") != "password":
            self.store.put_answer(key, answer.strip(), f["kind"], display_question=label)
            print(f"    Saved your answer: {answer.strip()[:80]}")
        if answer and source == "terminal" and f["kind"] in ("text", "textarea"):
            page.locator(f'[data-jb="{handle}"]').fill(answer)
        return source

    def fill_page(self, page: Page) -> dict:
        fields = page.evaluate(FIELDS_JS)
        stats = {"filled": 0, "unknown": [], "fields": len(fields),
                 "password": any(f.get("inputType") == "password" for f in fields)}
        for f in fields:
            try:
                r = self._fill_one(page, f)
            except Exception as e:
                print(f"    Could not fill \"{_norm(f.get('label',''))[:50]}\": {e.__class__.__name__}")
                r = "unknown"
            if r == "filled":
                stats["filled"] += 1
            elif r == "unknown":
                stats["unknown"].append(f)
        return stats

    # ---------- navigation ----------

    @staticmethod
    def _button(page: Page, rx: re.Pattern):
        """First visible, enabled button/link whose visible text -- or the first
        sentence of its aria-label / value -- matches `rx`. (Accenture's link reads
        'Apply for this job' but its aria-label appends 'This will open ... tab.',
        so matching the accessible name alone missed it.)"""
        try:
            n = page.evaluate(BUTTON_JS, rx.pattern)
        except Exception:
            return None
        return page.locator(f'[data-jbbtn="{n}"]') if n is not None else None

    # ---------- accounts ----------

    def _handle_account(self, page: Page) -> str:
        """Sign in with the account saved for this site, or create one with the
        shared email + password and save it. Returns 'signed_in', 'created',
        'to_signup' (clicked through to the sign-up form), 'verify' (the site
        wants an emailed code/link) or 'manual'."""
        if not self.password:
            return "manual"
        if self._has_captcha(page):
            return "manual"
        host = urlparse(page.url).hostname or ""
        platform = classify(page.url)
        fields = page.evaluate(FIELDS_JS)
        pw = [f for f in fields if f.get("inputType") == "password"]
        emails = [f for f in fields if f.get("inputType") == "email"
                  or re.search(r"e-?mail|user ?name|login id", f.get("label", ""), re.I)]
        cred = self.store.get_external_credential(platform, host)

        def fill(fs, value):
            for f in fs:
                try:
                    page.locator(f'[data-jb="{f["handle"]}"]').fill(value, timeout=5000)
                except Exception:
                    pass

        if len(pw) >= 2:  # password + confirm password: a sign-up form
            fill(emails, self.email)
            fill(pw, self.password)
            self.fill_page(page)  # name / consent boxes on the same form
            btn = self._button(page, CREATE_RE) or self._button(page, SUBMIT_RE)
            if btn is None:
                return "manual"
            print(f"    Creating an account on {host} with {self.email}.")
            self._click(btn)
            page.wait_for_timeout(6000)
            if self._page_says(page, PW_RULES_RE):
                print("    The site rejected the shared password (its rules differ).")
                return "manual"
            self.store.save_external_credential(platform, host, self.email, self.password,
                                                notes="created by apply-external")
            return "verify" if self._page_says(page, VERIFY_RE) else "created"

        # One password box: a sign-in form.
        if cred is None:
            to_signup = self._button(page, CREATE_RE)
            if to_signup is not None:
                print(f"    No account saved for {host} -- opening its sign-up form.")
                self._click(to_signup)
                return "to_signup"
        fill(emails, cred["email"] if cred else self.email)
        fill(pw, cred["password"] if cred else self.password)
        btn = self._button(page, SIGNIN_RE)
        if btn is None:
            return "manual"
        print(f"    Signing in to {host}" + ("" if cred else " (trying the shared password)") + ".")
        self._click(btn)
        page.wait_for_timeout(6000)
        if self._page_says(page, VERIFY_RE):
            return "verify"
        still_signin = any(f.get("inputType") == "password" for f in page.evaluate(FIELDS_JS))
        if still_signin or self._page_says(page, BAD_LOGIN_RE):
            return "manual"
        if cred is None:
            self.store.save_external_credential(platform, host, self.email, self.password,
                                                notes="sign-in worked with shared password")
        return "signed_in"

    @staticmethod
    def _click(el) -> None:
        try:
            el.click(timeout=8000)
        except Exception:
            el.click(timeout=8000, force=True)  # Workday's click_filter overlay intercepts clicks

    @staticmethod
    def _page_says(page: Page, rx: re.Pattern) -> bool:
        try:
            return bool(rx.search(page.inner_text("body", timeout=3000)))
        except Exception:
            return False

    @staticmethod
    def _has_captcha(page: Page) -> bool:
        return page.locator("iframe[src*='recaptcha/api2/anchor'], iframe[src*='hcaptcha'], "
                            "iframe[title*='challenge'], .cf-turnstile").count() > 0

    @staticmethod
    def _confirmed(page: Page) -> bool:
        if re.search(r"/(confirmation|thank-?you|thanks|application-submitted)\b", page.url, re.I):
            return True
        try:
            return bool(CONFIRM_RE.search(page.inner_text("body", timeout=3000)))
        except Exception:
            return False

    def _real_form(self, page: Page) -> bool:
        try:
            fields = page.evaluate(FIELDS_JS)
        except Exception:
            return False
        return sum(1 for f in fields if not SEARCH_RE.search(f.get("label", ""))) >= 2

    def _reach_form(self, ctx: BrowserContext, page: Page) -> Page:
        """Careers page -> ATS job page -> application form: click Apply up to 3 times."""
        for _ in range(3):
            if self._real_form(page):
                return page
            btn = self._button(page, APPLY_RE)
            if btn is None:
                return page
            before = len(ctx.pages)
            try:
                btn.click(timeout=8000)
            except Exception:
                return page
            page.wait_for_timeout(5000)
            if len(ctx.pages) > before:
                page = ctx.pages[-1]
                page.bring_to_front()
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=20000)
                except Exception:
                    pass
                page.wait_for_timeout(3000)
        return page

    def apply(self, ctx: BrowserContext, job) -> str:
        """Returns 'submitted', 'left_open' (user didn't finish), or 'error'."""
        self.job_source = job["source"] if "source" in job.keys() else "linkedin"
        self.uploaded_on = set()
        page = ctx.new_page()
        page.goto(job["apply_url"], wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)
        page = self._reach_form(ctx, page)
        print(f"    Form at: {page.url[:100]}")

        deadline = time.time() + 25 * 60
        last_sig = None
        tries: dict = {}
        empty_waits = 0
        while time.time() < deadline:
            open_pages = [p for p in ctx.pages if not p.is_closed()]
            if not open_pages:
                return "left_open"
            if page.is_closed() or page is not open_pages[-1]:
                # Apply / Next often opens the form in a new tab -- follow it.
                page = open_pages[-1]
                page.bring_to_front()
                last_sig = None
            if self._confirmed(page):
                print("    Application confirmed by the site.")
                return "submitted"
            try:
                fields = page.evaluate(FIELDS_JS)
            except Exception:
                page.wait_for_timeout(2000)
                continue
            sig = (page.url, tuple(sorted(_norm(f.get("label", "")) for f in fields)))
            if sig == last_sig:
                page.wait_for_timeout(2500)  # user is working on this page
                continue
            last_sig = sig
            tries[sig] = tries.get(sig, 0) + 1
            if tries[sig] > 2:
                # Same page after two passes: a validation error or a widget
                # we can't drive. Don't loop on Submit -- hand over.
                print("    This page didn't move on after two tries -- over to you in the window.")
                self._wait_for_change(page, sig)
                last_sig = None
                continue

            if not fields and empty_waits < 4:
                # Sign-in / SPA pages often render their form a few seconds late.
                empty_waits += 1
                tries[sig] -= 1
                last_sig = None
                page.wait_for_timeout(4000)
                continue
            stats = self.fill_page(page)
            print(f"    Page: {stats['fields']} field(s), filled {stats['filled']}, "
                  f"{len(stats['unknown'])} need you.")
            for f in stats["unknown"]:
                # Many sites mark required fields only with a "*" in the label.
                if f.get("required") or "*" in (f.get("label") or ""):
                    if self._confirmed(page) or self._ask_user(page, f) in ("closed", "timeout"):
                        break  # page changed (user moved on / submitted) -- re-read it

            if stats["password"]:
                result = self._handle_account(page)
                last_sig = None
                if result in ("signed_in", "created", "to_signup"):
                    page.wait_for_timeout(5000)
                    continue
                if result == "verify":
                    print("    The site sent a verification email to "
                          f"{self.email} -- open it and click the link / enter the code in the window.")
                else:
                    print("    Couldn't get past the sign-in / sign-up page -- over to you in the window.")
                self._wait_for_change(page, sig)
                continue

            # Workday (and similar) ask how to start once Apply is clicked.
            start = (self._button(page, START_AUTOFILL_RE) or self._button(page, START_LAST_RE)
                     or self._button(page, START_MANUAL_RE))
            if start is not None:
                print(f"    Choosing \"{(start.inner_text(timeout=2000) or '').strip()}\".")
                self._click(start)
                page.wait_for_timeout(5000)
                last_sig = None
                continue
            nxt = self._button(page, NEXT_RE)
            sub = self._button(page, SUBMIT_RE)
            if nxt is not None:
                self._click(nxt)
                page.wait_for_timeout(4000)
            elif sub is not None and stats["fields"] < 2 and APPLY_RE.search(
                    (sub.inner_text(timeout=2000) or "").strip()):
                print("    Clicking Apply to open the application.")
                self._click(sub)
                page.wait_for_timeout(5000)
            elif sub is not None and self.auto_submit and not self._has_captcha(page):
                print("    Submitting.")
                self._click(sub)
                page.wait_for_timeout(6000)
            else:
                why = "CAPTCHA on the page" if sub is not None and self._has_captcha(page) else \
                      "auto-submit is off" if sub is not None else "no Next/Submit button recognised"
                print(f"    Over to you ({why}) -- click Next/Submit in the window.")
                self._wait_for_change(page, sig)
            last_sig = None
        return "left_open"

    @staticmethod
    def _wait_for_change(page: Page, sig, timeout: int = 15 * 60) -> None:
        end = time.time() + timeout
        while time.time() < end and not page.is_closed():
            page.wait_for_timeout(3000)
            try:
                if CONFIRM_RE.search(page.inner_text("body", timeout=3000)):
                    return
                fields = page.evaluate(FIELDS_JS)
            except Exception:
                return
            if (page.url, tuple(sorted(_norm(f.get("label", "")) for f in fields))) != sig:
                return
