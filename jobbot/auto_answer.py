"""Best-guess answers for questions with no saved answer.

The user's instruction (2026-10-15): instead of stopping to ask, fill unknown
questions with the answer most likely to get shortlisted; any experience
question gets an answer above 8 years. Rules only -- no API call. Returns
None when there's no safe rule (salary / CTC / notice period, free-text
essays, other-country work authorization, unrecognised dropdowns), and the
bot falls back to asking in the browser as before.
"""
from __future__ import annotations

import re

from .profile_data import work_history

# The user's own employers (config.yaml profile.work_history) -- 'Have you worked
# for <one of these>?' is Yes, not the usual No.
OWN_EMPLOYERS = list(work_history())
TOTAL_YEARS = 12   # overall professional experience (matches config naukri experience_years)
SKILL_YEARS = 10   # any specific skill / tool / domain -- user asked for > 8
HOME_CITY = "Bangalore"

# Never auto-answer these: a wrong value is costly or the user must decide.
_NEVER = re.compile(
    r"\b(ctc|salary|compensation|package|lpa|pay|stipend|notice|joining date|"
    r"date of birth|dob|aadhaar|pan\b|passport|address|street|zip|postal|pin ?code|"
    r"phone|mobile|email|e-mail|linkedin profile|website|portfolio|github|"
    r"reference|referr|cover letter|why |describe|tell us|explain|summary)\b",
    re.I,
)
# "experince", "experiance", "exp." -- forms misspell it often
_EXPERIENCE = re.compile(r"\b(years?|yrs?|exp[ei]r[ie]?[ae]?nce?s?|exp\.?|how long)(?=\W|$)", re.I)
_TOTAL = re.compile(r"\b(total|overall|professional|work experience|relevant experience|it experience|industry)\b", re.I)

# Yes/No questions where "No" is the right/favourable answer.
_NO = re.compile(
    # "visa" only as immigration -- a bare \bvisa\b also hit Visa Inc. questions.
    r"(sponsor|(work|employment) visa|visa (sponsorship|status|support|requirement)|"
    r"(need|require) (a )?visa|h-?1b|criminal|convicted|felony|terminated|dismissed|"
    r"non-?compete|related to (any|an) employee|relative|night shift|veteran|armed forces|disabilit|"
    # Past / present employment at the hiring company, however it's named:
    # "Have you ever worked at Applied Materials", "presently employed by ... Booking
    # Holdings". (Not "worked with" -- that's tools / skills.)
    r"(ever|previously|currently|presently|formerly|before) (been )?(worked|employed|work|been an? employee)"
    r"( as \w+( \w+)?)? (at|for|by)\b|former (employee|intern|contractor) (of|at)|"
    # "employed with Freshworks" (2026-12-16 got Yes) -- unlike "worked with", always an employer.
    r"(ever|previously|currently|presently|formerly|before) (been )?employed with\b|"
    r"(are|were) you an? (former |current |ex-)?(employee|intern|contractor) (of|at))",
    re.I,
)
_WORK_AUTH = re.compile(r"(authori[sz]ed|legally|eligible|right) to work", re.I)
_DECLINE = re.compile(r"(prefer not|decline|don.?t wish|do not wish|not to (say|disclose|answer))", re.I)
_DEMOGRAPHIC = re.compile(r"\b(gender|race|ethnic|sexual orientation|pronoun|religion|caste)\b", re.I)
_PROFICIENCY_ORDER = ["native or bilingual", "native", "bilingual", "fluent", "full professional",
                      "professional", "expert", "advanced", "proficient"]


_WORD_NUMS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split())}


def _num_range(opt: str) -> tuple[float, float] | None:
    """'5-8 years' -> (5, 8); '10+ years' / 'More than 10' -> (10, inf); '3' -> (3, 3)."""
    o = opt.lower()
    # Options spelled out as words ('two', 'three' on Naukri, 2026-12-16).
    o = re.sub(r"\b(" + "|".join(_WORD_NUMS) + r")\b", lambda m: str(_WORD_NUMS[m.group(1)]), o)
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", o)]
    if not nums:
        return None
    if len(nums) >= 2:
        return nums[0], nums[1]
    if "+" in o or "more" in o or "above" in o or "over" in o or "greater" in o or "or more" in o:
        return nums[0], float("inf")
    if "less" in o or "under" in o or "below" in o or "up to" in o:
        return 0, nums[0]
    return nums[0], nums[0]


def _pick_years_option(options: list[str], years: int) -> str | None:
    ranged = [(o, _num_range(o)) for o in options]
    ranged = [(o, r) for o, r in ranged if r]
    if not ranged:
        return None
    for o, (lo, hi) in ranged:
        if lo <= years <= hi:
            return o
    # No bucket contains it: take the highest one that's still >= 8.
    best = max(ranged, key=lambda x: x[1][0])
    return best[0] if best[1][0] >= 8 else None


def _yes_no(options: list[str]) -> tuple[str | None, str | None]:
    yes = next((o for o in options if o.strip().lower() in ("yes", "y")), None)
    no = next((o for o in options if o.strip().lower() in ("no", "n")), None)
    return yes, no


def guess(question: str, field_type: str, options: list[str] | None = None) -> str | None:
    q = " ".join(question.split())
    # Bare date parts of a work-history entry ("Year", "Month", "From") are not
    # experience questions -- "Year" got "10" on Workday (2026-10-22).
    if re.fullmatch(r"(year|month|day|from|to|start|end|start date|end date|date)\*?", q, re.I):
        return None
    opts = [o.strip() for o in (options or []) if o and o.strip()]
    real_opts = [o for o in opts if not re.match(r"(select|choose|--)", o, re.I)]
    yes, no = _yes_no(real_opts)

    # US EEO veteran / disability lists with sentence-style options.
    if re.search(r"\b(veteran|disabilit)", q, re.I) and real_opts and not (yes and no):
        pick = next((o for o in real_opts if re.search(r"\bnot\b|\bno\b|don.?t have", o, re.I)
                     and not _DECLINE.search(o)), None)
        return pick or next((o for o in real_opts if _DECLINE.search(o)), None)

    # "How did you hear about this job?" -- these jobs come from LinkedIn.
    # Must name the job / company: "How did you learn from it?" is part of an essay.
    if re.search(r"how did you (hear|find out|learn|come across|come to know) (about |of )?"
                 r"(this|the|our|us\b|[A-Z]\w+)( (job|role|position|opening|opportunity|vacancy|company))?\b"
                 r"|source of (this )?(application|job)", q, re.I) \
            and not re.search(r"\b(describe|decision|mistake|explain|tell us about)\b", q, re.I):
        if real_opts:
            return next((o for o in real_opts if re.search(r"linkedin", o, re.I)),
                        next((o for o in real_opts if re.search(r"social|job (board|site|portal)", o, re.I)), None))
        if field_type == "text":
            return "LinkedIn"

    # Demographic / EEO questions: decline if the form allows it, else ask.
    if _DEMOGRAPHIC.search(q):
        return next((o for o in real_opts if _DECLINE.search(o)), None)

    if yes and no:
        if _WORK_AUTH.search(q):
            # Only India is safe to assume; other countries -> ask.
            return yes if re.search(r"\bindia\b", q, re.I) else None
        if _NO.search(q):
            # ...unless it names one of the user's own employers (config work_history).
            if OWN_EMPLOYERS and re.search(r"\b(" + "|".join(map(re.escape, OWN_EMPLOYERS)) + r")\b", q, re.I) \
                    and re.search(r"\b(work|employ)", q, re.I):
                return yes
            return no
        # A fact, not a preference: "currently based in Chennai?" is only Yes
        # for the home city. ("Open to / willing to relocate to" stays Yes.)
        if re.search(r"\b(currently|presently)\s+(based|located|living|residing|reside|live|staying)\b|\b(do you|you) (live|reside)\b", q, re.I):
            if re.search(r"bangalore|bengaluru", q, re.I):
                return yes
            # City not in the question ("this role's required location") -- ask.
            if re.search(r"\b(this|the) (role|job|position)'?s?\b.*\blocation\b|\brequired location\b", q, re.I):
                return None
            return no
        if re.search(r"\b(ctc|salary|notice)\b", q, re.I):
            return None  # pay / notice terms: the user decides
        # Falls through to Yes for "can you join next day / immediately?" --
        # user's explicit choice (2026-10-20), despite a 60-day notice period.
        return yes  # experience with X, certified, comfortable/willing, can you ...

    if _NEVER.search(q):
        return None

    # "Total years of experience" -> 12; "years of experience with Jira" -> 10.
    # "Total experience in Enterprise SaaS" is about one area -> per-skill.
    total = _TOTAL.search(q) and not re.search(r"\b(with|in|using|on|as)\b", q, re.I)
    # Bare "Years of experience?" (no area named) also means the total.
    total = total or re.fullmatch(
        r"(how many\s+)?(years?|yrs?)( of)?( your)?( work| professional)? exp\w*\??\*?( do you have\??)?", q.strip(), re.I)
    years = TOTAL_YEARS if total else SKILL_YEARS

    if field_type in ("select", "radio") and real_opts:
        if _EXPERIENCE.search(q):
            return _pick_years_option(real_opts, years)
        if re.search(r"proficien|level|fluen|english", q, re.I):
            for want in _PROFICIENCY_ORDER:
                hit = next((o for o in real_opts if want in o.lower()), None)
                if hit:
                    return hit
        return None

    if field_type == "text":
        # Only a years question gets a years number -- "How many Salesforce
        # Clouds have you worked on (experience)?" is a count, not years.
        if re.search(r"\b(years?|yrs?)\b", q, re.I):
            return str(years)
        if re.search(r"\bhow many\b", q, re.I):
            return None
        if _EXPERIENCE.search(q):
            # "Do you have experience managing vendors...?" in a text box is a
            # yes/no question -- it got "10" on Naukri (2026-12-16).
            if re.match(r"(do|have|are|did)\s+you\b", q, re.I):
                return "Yes"
            return str(years)
        if re.search(r"1\s*-\s*5|1 to 5|out of 5", q, re.I):
            return "5"
        if re.search(r"\b(rate|rating|scale of|out of 10|1-10|1 to 10)\b", q, re.I):
            return "9"
        if re.search(r"\b(city|location|where are you (based|located))\b", q, re.I):
            return HOME_CITY
        return None

    if field_type == "combobox" and re.search(r"\b(city|location)\b", q, re.I):
        return HOME_CITY
    return None
