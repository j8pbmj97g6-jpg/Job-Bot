"""Command line interface.

    python -m jobbot.cli collect --source linkedin
    python -m jobbot.cli collect --source naukri --max 30
    python -m jobbot.cli list --status new
    python -m jobbot.cli stats
    python -m jobbot.cli apply --unattended --limit 100   # never blocks; see 'review' after
    python -m jobbot.cli review
    python -m jobbot.cli export --out jobs.csv
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

import yaml

from . import (
    apply_external, apply_indeed, apply_linkedin, apply_naukri, collect_indeed, collect_linkedin,
    collect_naukri,
    resolve_external,
    scorer,
    tailor_resume,
)
from .browser import ensure_logged_in, session
from .db import Store
from .notify import send_imessage
from .resume import extract_resume_text


def load_config(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        sys.exit(f"Config not found: {p}. Copy config.example.yaml to config.yaml.")
    return yaml.safe_load(p.read_text())


def cmd_collect(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    sources = [args.source] if args.source != "all" else ["linkedin", "naukri", "indeed"]

    with session(
        profile_dir=cfg.get("profile_dir", "~/.jobbot/chrome-profile"),
        headless=False,
    ) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        for source in sources:
            searches = cfg.get("searches", {}).get(source, [])
            if not searches:
                print(f"No searches configured for {source}, skipping.")
                continue

            print(f"\n=== {source.upper()} ===")
            if source == "linkedin":
                ensure_logged_in(
                    page, "https://www.linkedin.com/jobs/", "/login", "LinkedIn"
                )
            elif source == "naukri":
                ensure_logged_in(
                    page, "https://www.naukri.com/mnjuser/homepage", "/nlogin", "Naukri"
                )
            # Indeed: no login check -- search works logged out (page 1 only),
            # and collect_indeed stops cleanly at the sign-in wall.

            for search in searches:
                mod = {"linkedin": collect_linkedin, "naukri": collect_naukri,
                       "indeed": collect_indeed}[source]
                if args.include_external and source == "linkedin":
                    search = {**search, "easy_apply_only": False}
                try:
                    result = mod.collect(page, store, search, max_jobs=args.max)
                    print(
                        f"  -> {result['new']} new, {result['duplicates']} already seen"
                    )
                except Exception as e:  # keep going across searches
                    print(f"  !! {search.get('name', '?')} failed: {e}")

    print("\n", store.stats())
    store.close()


def cmd_list(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    rows = store.jobs(status=args.status, limit=args.limit)
    for r in rows:
        score = f"{r['fit_score']:>3}" if r["fit_score"] is not None else "  -"
        print(
            f"{r['id']:>5} {score} {r['source'][:2]} "
            f"{(r['title'] or '')[:42]:42} | {(r['company'] or '')[:24]:24} | {r['status']}"
        )
    print(f"\n{len(rows)} rows")
    store.close()


def cmd_score(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    profile = cfg.get("profile", {})

    resume_path = profile.get("resume_path")
    if not resume_path:
        sys.exit("Set profile.resume_path in config.yaml first.")
    resume_text = extract_resume_text(resume_path)
    print(f"Loaded resume: {len(resume_text)} characters from {resume_path}\n")

    threshold = profile.get("auto_apply_threshold", 75)
    result = scorer.score_pending(
        store, resume_text, profile, limit=args.limit, threshold=threshold, rescore=args.rescore
    )
    print(
        f"\nScored {result['scored']}, queued {result['queued']} "
        f"(threshold {threshold}), {result['errors']} errors."
    )
    store.close()


# Cities to attempt before anything else. Matches "Bengaluru East",
# "Greater Chennai Area", "Bangalore Urban", etc. -- substring match on the
# lowercased location string, not an exact-equality check.
PRIORITY_CITIES = ("bengaluru", "bangalore", "chennai", "hyderabad")


def _location_priority(job) -> int:
    """0 = location mentions a priority city, 1 = everything else (broad
    'India', 'APAC', other cities). Lower sorts first; Python's sort is
    stable, so jobs within each group keep their original (most-recent-
    first) relative order."""
    loc = (job["location"] or "").lower()
    return 0 if any(city in loc for city in PRIORITY_CITIES) else 1


def _posted_age_days(job) -> float | None:
    """Days since the job was posted: time since collection plus the age the
    listing showed then ("3 days ago", "1 week ago", "Few hours ago", "Today").
    None if the posted text can't be read."""
    import re
    import time as _t

    since_collected = (_t.time() - job["collected_at"]) / 86400
    posted = (job["posted"] or "").lower()
    if not posted and job["source"] == "indeed":
        # Indeed cards carry no posted date; the searches themselves only return
        # the last 7 days (fromage=7), newest first -- count from collection.
        return since_collected
    if re.search(r"just now|few hours|hours? ago|minutes? ago|today", posted):
        return since_collected
    m = re.search(r"(\d+)\+?\s*(day|week|month)s?\s+ago", posted)
    if not m:
        return None
    n = int(m.group(1)) * {"day": 1, "week": 7, "month": 30}[m.group(2)]
    return since_collected + n


_PM_TITLE = re.compile(r"\bproject manager", re.I)
_OTHER_ROLE = re.compile(r"\b(business analyst|business architect|business systems? analyst|"
                         r"product owner|product manager|BSA)\b", re.I)
_IT_TITLE = re.compile(r"\b(IT|technical|tech|software|SAP|ERP|cloud|AI|data|digital|SaaS|agile|scrum|"
                       r"salesforce|servicenow|oracle|informatica|devops|application|PMO)\b", re.I)
_NON_IT_JD = re.compile(r"\b(construction|fit-?outs?|civil works?|interiors?|MEP|HVAC|site execution|"
                        r"real estate|pharmaceutical|dossier|clinical trials?|EPC|solar|BOQ|substation)\b", re.I)


def _non_it_project_manager(job) -> bool:
    """True for a Project Manager job whose description is about site / fit-out /
    pharma work (the user wants IT/tech PM roles only)."""
    title = job["title"] or ""
    if not _PM_TITLE.search(title) or _OTHER_ROLE.search(title) or _IT_TITLE.search(title):
        return False
    return bool(_NON_IT_JD.search(job["description"] or ""))


def _filter_jobs(jobs: list, cfg: dict, posted_within: int | None) -> list:
    """Jobs posted in the last `posted_within` days (if given) whose title names
    one of the user's roles (profile.title_keywords) -- Naukri's search matches
    loosely and returns sales / legal / finance jobs."""
    if posted_within is not None:
        jobs = [j for j in jobs
                if (age := _posted_age_days(j)) is not None and age <= posted_within]
        print(f"{len(jobs)} job(s) posted in the last {posted_within} day(s).\n")
    title_keywords = cfg.get("profile", {}).get("title_keywords") or []
    if title_keywords:
        title_re = re.compile("|".join(rf"\b{re.escape(k)}\b" for k in title_keywords), re.I)
        before = len(jobs)
        jobs = [j for j in jobs if title_re.search(j["title"] or "")]
        print(f"Title filter: {len(jobs)} of {before} job(s) match {', '.join(title_keywords)}.\n")
    # "Project Manager" also matches construction / solar / real-estate roles
    # (user wants IT/tech PMs only, 2026-10-26).
    title_exclude = cfg.get("profile", {}).get("title_exclude") or []
    if title_exclude:
        exclude_re = re.compile("|".join(rf"\b{re.escape(k)}" for k in title_exclude), re.I)
        before = len(jobs)
        jobs = [j for j in jobs if not exclude_re.search(j["title"] or "")]
        print(f"Title exclude: dropped {before - len(jobs)} non-tech job(s).\n")
    # A plain "Project Manager" title can be a site / fit-out / pharma R&D job
    # (Cushman & Wakefield, Dr. Reddy's, 2026-10-26) -- the description gives it away.
    before = len(jobs)
    jobs = [j for j in jobs if not _non_it_project_manager(j)]
    if before != len(jobs):
        print(f"Non-IT project manager: dropped {before - len(jobs)} job(s).\n")
    # A plain "Project Manager" title at "Flow Interio" is still an interiors job.
    company_exclude = cfg.get("profile", {}).get("company_exclude") or []
    if company_exclude:
        company_re = re.compile("|".join(rf"\b{re.escape(k)}" for k in company_exclude), re.I)
        before = len(jobs)
        jobs = [j for j in jobs if not company_re.search(j["company"] or "")]
        print(f"Company exclude: dropped {before - len(jobs)} non-tech job(s).\n")
    return jobs


LINKEDIN_LIMIT_LOG = Path("logs/linkedin_limit.txt")


def _linkedin_limit_today() -> str | None:
    """The 'limit reached' line logged today, if LinkedIn's daily Easy Apply cap was hit."""
    import time as _t

    today = _t.strftime("%Y-%m-%d")
    try:
        lines = LINKEDIN_LIMIT_LOG.read_text().splitlines()
    except OSError:
        return None
    return next((ln for ln in reversed(lines) if ln.startswith(today)), None)


def _log_linkedin_limit(store: Store) -> int:
    """Record that the cap was hit, with how many LinkedIn applications went out today."""
    import time as _t

    n = store.conn.execute(
        "SELECT COUNT(*) FROM applications a JOIN jobs j ON j.id = a.job_id WHERE j.source = 'linkedin' "
        "AND a.outcome = 'submitted' AND date(a.applied_at, 'unixepoch', 'localtime') = date('now', 'localtime')"
    ).fetchone()[0]
    LINKEDIN_LIMIT_LOG.parent.mkdir(exist_ok=True)
    with LINKEDIN_LIMIT_LOG.open("a") as f:
        f.write(f"{_t.strftime('%Y-%m-%d %H:%M')} limit reached after {n} LinkedIn applications today\n")
    return n


def cmd_apply(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    daily_cap = cfg.get("limits", {}).get("applications_per_day", 12)
    auto_submit = cfg.get("applier", {}).get("auto_submit", False)

    # Name of the saved LinkedIn resume to pick on the Easy Apply resume step.
    resume_name = cfg.get("profile", {}).get("linkedin_resume_name")

    already_today = store.applications_today()
    remaining = max(0, daily_cap - already_today)
    if remaining == 0:
        print(f"Daily cap reached ({already_today}/{daily_cap} already applied today). Stopping.")
        store.close()
        return

    # `limit` counts real application attempts. Expired / already-applied
    # postings are skipped without using it up, but MAX_VISITS bounds how many
    # pages one run may open so a queue full of dead jobs can't run unbounded.
    limit = min(args.limit, remaining) if args.limit else remaining
    max_visits = 400
    if args.posted_within is not None:
        # Fresh jobs only -- and include unscored ones (new / scored) too,
        # since scoring needs an API key the user doesn't have set.
        all_queued = [
            j for status in ("queued", "scored", "new")
            for j in store.jobs(status=status, limit=10_000)
        ]
    else:
        all_queued = store.jobs(status="queued", limit=10_000)
    all_queued = _filter_jobs(all_queued, cfg, args.posted_within)
    source = args.source

    # The collector already checked, per job, whether an Easy Apply /
    # direct-apply button exists (jobs.easy_apply) or the posting only offers
    # "Apply on company site". Filter on that saved flag instead of
    # discovering it by opening every posting -- external-ATS jobs aren't
    # handled by this command anyway, so opening them just wastes a visit.
    # --include-external turns this filter off (e.g. to re-survey which
    # queued jobs are external before a manual/hybrid session).
    if not args.include_external:
        external_count = sum(
            1 for j in all_queued if j["source"] == source and not j["easy_apply"]
        )
        all_queued = [j for j in all_queued if j["easy_apply"]]
        if external_count:
            print(f"Filtered out {external_count} queued {source} job(s) that need an external "
                  f"site (jobs.easy_apply=0) -- pass --include-external to visit those too.\n")

    if source == "linkedin" and _linkedin_limit_today():
        print(f"Skipping LinkedIn for the rest of today -- {_linkedin_limit_today()}.")
        store.close()
        return

    if source == "linkedin":
        linkedin_jobs = [j for j in all_queued if j["source"] == "linkedin"]
        linkedin_jobs.sort(key=_location_priority)
        priority_count = sum(1 for j in linkedin_jobs if _location_priority(j) == 0)
        jobs = linkedin_jobs[:max_visits]
        other_count = sum(1 for j in all_queued if j["source"] == "naukri")
        if priority_count:
            print(f"{priority_count} queued LinkedIn job(s) are in a priority city "
                  f"(Bengaluru/Chennai/Hyderabad) and will be attempted first.\n")
        if other_count:
            print(f"Skipping {other_count} queued Naukri job(s) -- pass --source naukri "
                  f"to apply to those instead.\n")
        if not jobs:
            print("No LinkedIn jobs with status='queued'. Run 'score' first -- only jobs at or "
                  "above your auto_apply_threshold get queued.")
            store.close()
            return

        print(f"Going for {limit} application attempt(s), visiting at most {len(jobs)} queued job(s) "
              f"({already_today} already done today, cap {daily_cap}). auto_submit={auto_submit}\n")

        with session(profile_dir=cfg.get("profile_dir", "~/.jobbot/chrome-profile")) as ctx:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            ensure_logged_in(page, "https://www.linkedin.com/jobs/", "/login", "LinkedIn")

            import random
            import time as _t

            attempts = 0
            for job in jobs:
                if attempts >= limit:
                    break
                try:
                    outcome = apply_linkedin.apply_to_job(
                        page, store, job, auto_submit=auto_submit, resume_name=resume_name,
                        unattended=args.unattended,
                    )
                except Exception as e:
                    if "has been closed" in str(e):
                        # The browser window was closed: every later job would fail the
                        # same way and be marked failed. Stop instead.
                        print("  The browser window was closed -- stopping this run.")
                        break
                    print(f"  !! error: {e}")
                    outcome = "error"
                if outcome == "daily_limit":
                    # Not logged against the job -- it stays queued for tomorrow.
                    n = _log_linkedin_limit(store)
                    print(f"  Stopping LinkedIn until tomorrow (limit hit after {n} applications today).")
                    break
                store.log_application(job["id"], mode="auto" if auto_submit else "manual", outcome=outcome)
                if outcome in ("skipped", "already_applied", "needs_review"):
                    _t.sleep(random.uniform(3, 6))  # nothing was filled in; short human-ish gap
                    continue
                attempts += 1
                _t.sleep(20)  # deliberate gap between real applications
            print(f"\nDone: {attempts} application attempt(s) this run.")

    elif source == "naukri":
        naukri_jobs = [j for j in all_queued if j["source"] == "naukri"]
        naukri_jobs.sort(key=_location_priority)
        priority_count = sum(1 for j in naukri_jobs if _location_priority(j) == 0)
        jobs = naukri_jobs[:max_visits]
        other_count = sum(1 for j in all_queued if j["source"] == "linkedin")
        if priority_count:
            print(f"{priority_count} queued Naukri job(s) are in a priority city "
                  f"(Bengaluru/Chennai/Hyderabad) and will be attempted first.\n")
        if other_count:
            print(f"Skipping {other_count} queued LinkedIn job(s) -- pass --source linkedin "
                  f"(or omit --source) to apply to those instead.\n")
        if not jobs:
            print("No Naukri jobs with status='queued'.")
            store.close()
            return

        print(f"Going for {limit} application attempt(s), visiting at most {len(jobs)} queued job(s). "
              f"auto_submit={auto_submit}\n")

        with session(profile_dir=cfg.get("profile_dir", "~/.jobbot/chrome-profile")) as ctx:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            ensure_logged_in(page, "https://www.naukri.com/mnjuser/homepage", "/nlogin", "Naukri")

            import random
            import time as _t

            attempts = 0
            for job in jobs:
                if attempts >= limit:
                    break
                try:
                    outcome = apply_naukri.apply_to_job(
                        page, store, job, auto_submit=auto_submit,
                        resume_path=cfg.get("profile", {}).get("resume_path"),
                        notify_phone=cfg.get("notify", {}).get("phone"),
                    )
                except Exception as e:
                    if "has been closed" in str(e):
                        # The browser window was closed: every later job would fail the
                        # same way and be marked failed. Stop instead.
                        print("  The browser window was closed -- stopping this run.")
                        break
                    print(f"  !! error: {e}")
                    outcome = "error"
                store.log_application(job["id"], mode="auto" if auto_submit else "manual", outcome=outcome)
                if outcome == "skipped":
                    _t.sleep(random.uniform(3, 6))
                    continue
                attempts += 1
                _t.sleep(15)
            print(f"\nDone: {attempts} application attempt(s) this run.")

    elif source == "indeed":
        indeed_jobs = [j for j in all_queued if j["source"] == "indeed"]
        indeed_jobs.sort(key=_location_priority)
        jobs = indeed_jobs[:max_visits]
        if not jobs:
            print("No Indeed jobs to apply to.")
            store.close()
            return
        print(f"Going for {limit} application attempt(s), visiting at most {len(jobs)} Indeed job(s). "
              f"auto_submit={auto_submit}\n")

        with session(profile_dir=cfg.get("profile_dir", "~/.jobbot/chrome-profile")) as ctx:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            import random
            import time as _t

            attempts = 0
            for job in jobs:
                if attempts >= limit:
                    break
                try:
                    outcome = apply_indeed.apply_to_job(
                        page, store, job, auto_submit=auto_submit,
                        resume_name=Path(cfg.get("profile", {}).get("resume_path", "")).name or None,
                        resume_path=cfg.get("profile", {}).get("resume_path"),
                    )
                except Exception as e:
                    if "has been closed" in str(e):
                        print("  The browser window was closed -- stopping this run.")
                        break
                    print(f"  !! error: {e}")
                    outcome = "error"
                store.log_application(job["id"], mode="auto" if auto_submit else "manual", outcome=outcome)
                if outcome in ("skipped", "already_applied", "needs_review"):
                    _t.sleep(random.uniform(3, 6))
                    continue
                attempts += 1
                _t.sleep(15)
            print(f"\nDone: {attempts} application attempt(s) this run.")

    store.close()


def cmd_tailor(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    profile = cfg.get("profile", {})

    resume_path = profile.get("resume_path")
    if not resume_path:
        sys.exit("Set profile.resume_path in config.yaml first.")
    resume_text = extract_resume_text(resume_path)

    contact = profile.get("contact")
    if not contact or not contact.get("name"):
        sys.exit(
            "Add a profile.contact block to config.yaml first, e.g.:\n"
            "  contact:\n"
            "    name: Your Name\n"
            '    line: "you@email.com | +91-XXXXXXXXXX | Bangalore | linkedin.com/in/you"'
        )

    result = tailor_resume.tailor_pending(store, resume_text, contact, limit=args.limit)
    print(f"\nTailored {result['done']} resumes, {result['errors']} errors.")
    store.close()


def cmd_stats(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    for k, v in sorted(store.stats().items()):
        print(f"  {k:12} {v}")
    store.close()


def cmd_resolve(args: argparse.Namespace) -> None:
    """Record where external (non-Easy-Apply) LinkedIn jobs apply, and which ATS."""
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    statuses = ("new", "scored", "queued") if args.status == "any" else (args.status,)
    marks = ",".join("?" * len(statuses))
    jobs = store.conn.execute(
        f"SELECT * FROM jobs WHERE source = 'linkedin' AND easy_apply = 0 AND ats IS NULL "
        f"AND status IN ({marks}) ORDER BY collected_at DESC",
        statuses,
    ).fetchall()
    print(f"{len(jobs)} external job(s) not yet resolved; doing {min(len(jobs), args.limit or len(jobs))}.\n")
    if not jobs:
        return
    with session(profile_dir=cfg.get("profile_dir", "~/.jobbot/chrome-profile")) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        ensure_logged_in(page, "https://www.linkedin.com/jobs/", "/login", "LinkedIn")
        counts = resolve_external.resolve_pending(ctx, store, jobs, args.limit)
    print("\n " + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    store.close()


def cmd_apply_external(args: argparse.Namespace) -> None:
    """Fill (and where possible submit) applications on external career sites."""
    import random
    import time as _t

    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    if args.job:
        jobs = store.conn.execute("SELECT * FROM jobs WHERE id = ?", (args.job,)).fetchall()
    else:
        ats_filter = ""
        params: list = []
        if args.ats:
            names = [a.strip() for a in args.ats.split(",") if a.strip()]
            ats_filter = f" AND ats IN ({','.join('?' * len(names))})"
            params = names
        sources = ("linkedin", "naukri") if args.source == "all" else (args.source,)
        jobs = store.conn.execute(
            f"SELECT * FROM jobs WHERE source IN ({','.join('?' * len(sources))}) AND easy_apply = 0 "
            "AND status IN ('new', 'scored', 'queued') "
            "AND COALESCE(ats, '') NOT IN ('dead_link', 'expired', 'naukri')" + ats_filter +
            " ORDER BY collected_at DESC",
            (*sources, *params),
        ).fetchall()
        jobs = _filter_jobs(jobs, cfg, args.posted_within)
    limit = args.limit or len(jobs)
    applier = apply_external.ExternalApplier(store, cfg)
    print(f"{len(jobs)} external job(s) eligible; going for {min(limit, len(jobs))}. "
          f"auto-submit={applier.auto_submit}\n")
    if not applier.password:
        print("No shared account saved in external_credentials -- sign-up pages will be left to you.\n")

    done = 0
    with session(profile_dir=cfg.get("profile_dir", "~/.jobbot/chrome-profile")) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if any(j["source"] == "linkedin" for j in jobs):
            ensure_logged_in(page, "https://www.linkedin.com/jobs/", "/login", "LinkedIn")
        if any(j["source"] == "naukri" for j in jobs):
            ensure_logged_in(page, "https://www.naukri.com/mnjuser/homepage", "/nlogin", "Naukri")
        for job in jobs:
            if done >= limit:
                break
            print(f"--- {job['title']} | {job['company']} ({job['source']}) ---")
            if not job["apply_url"]:
                try:
                    url, ats, note = resolve_external.resolve_one(ctx, page, job)
                except Exception as e:  # e.g. net::ERR_NETWORK_CHANGED -- try this job next run
                    print(f"    Couldn't open the posting ({str(e)[:80]}) -- skipping for now.\n")
                    continue
                store.set_apply_url(job["id"], url, ats)
                print(f"    Resolved: [{ats}] {(url or note)[:90]}")
                if not url or ats in ("dead_link", "expired", "naukri"):
                    continue
                job = store.conn.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone()
            done += 1
            try:
                outcome = applier.apply(ctx, job)
            except Exception as e:
                print(f"  !! error: {str(e)[:160]}")
                outcome = "error"
            store.log_application(job["id"], f"external:{job['ats']}", outcome)
            print(f"  -> {outcome}\n")
            # Close this job's tabs; keep the LinkedIn tab.
            for p in ctx.pages[1:]:
                try:
                    p.close()
                except Exception:
                    pass
            _t.sleep(random.uniform(8, 15))
    store.close()


def cmd_review(args: argparse.Namespace) -> None:
    """Questions apply --unattended hit with no cached/aliased answer."""
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    rows = store.review_queue_items(limit=args.limit)
    if not rows:
        print("Review queue is empty.")
        store.close()
        return
    for r in rows:
        print(f"[{r['field_type'] or '?'}] {r['question_raw'][:100]}")
        print(f"    {r['title']} | {r['company']} -- {r['url']}")
    print(f"\n{len(rows)} item(s). Answer any of these live (apply without --unattended on "
          f"that job) and it's cached for every future job with the same question.")
    store.close()


def cmd_export(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    rows = store.jobs(status=args.status, limit=10_000)
    fields = [
        "id", "source", "title", "company", "location", "salary",
        "experience", "easy_apply", "fit_score", "status", "url",
    ]
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in fields})
    print(f"Wrote {len(rows)} rows to {args.out}")
    store.close()


def _run_status(store: Store, since: int, daily_cap: int) -> str:
    """One short text summarising the applications made since `since` (epoch secs)."""
    import time as _t

    rows = store.conn.execute(
        "SELECT j.source, a.outcome, COUNT(*) AS n FROM applications a JOIN jobs j ON j.id = a.job_id "
        "WHERE a.applied_at >= ? GROUP BY 1, 2", (since,),
    ).fetchall()
    sent = {r["source"]: r["n"] for r in rows if r["outcome"] == "submitted"}
    stuck = sum(r["n"] for r in rows if r["outcome"] in ("awaiting_review", "needs_review", "error"))
    # Real questions only -- "[validation error] ..." notes aren't something the user can answer.
    questions, seen = [], set()
    for r in store.conn.execute(
            "SELECT rq.question_raw, j.company, j.source FROM review_queue rq JOIN jobs j ON j.id = rq.job_id "
            "WHERE rq.noted_at >= ? ORDER BY rq.noted_at", (since,)):
        q = r["question_raw"].strip()
        if q.startswith("[") or q.lower() in seen:
            continue
        seen.add(q.lower())
        site = {"linkedin": "LinkedIn"}.get(r["source"], r["source"].title())
        questions.append(f"{q[:110]} ({site}, {r['company']})")
    now = _t.localtime()
    next_run = f"{(now.tm_hour // 2 * 2 + 2) % 24:02d}:00"
    names = {"naukri": "Naukri", "indeed": "Indeed", "linkedin": "LinkedIn"}
    by_site = ", ".join(f"{names[s]} {sent[s]}" for s in names if s in sent)
    lines = [f"jobbot run {_t.strftime('%H:%M', now)}: {sum(sent.values())} applied"
             + (f" ({by_site})" if by_site else "")]
    if stuck:
        lines.append(f"{stuck} left unfinished/skipped")
    if questions:
        lines.append(f"{len(questions)} question(s) I got stuck on -- reply to Claude with answers:")
        lines += [f"{i}. {q}" for i, q in enumerate(questions, 1)]
    if _linkedin_limit_today():
        lines.append("LinkedIn: " + _linkedin_limit_today().split(" ", 2)[2] + " -- paused until tomorrow.")
    lines.append(f"Today: {store.applications_today()}/{daily_cap}. Next run {next_run}.")
    return "\n".join(lines)


def cmd_notify(args: argparse.Namespace) -> None:
    """Text the status of the run that started at --since (default: last 2 hours)."""
    import time as _t

    cfg = load_config(args.config)
    store = Store(cfg.get("database", "jobs.db"))
    since = args.since or int(_t.time()) - 2 * 3600
    text = _run_status(store, since, cfg.get("limits", {}).get("applications_per_day", 12))
    store.close()
    print(text)
    phone = cfg.get("notify", {}).get("phone")
    if args.dry_run or not phone:
        if not phone:
            print("(notify.phone isn't set in config.yaml -- not sent)")
        return
    if send_imessage(phone, text):
        print(f"Sent to {phone}.")


def main() -> None:
    ap = argparse.ArgumentParser(prog="jobbot")
    ap.add_argument("--config", default="config.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="run configured searches")
    c.add_argument("--source", choices=["linkedin", "naukri", "indeed", "all"], default="all")
    c.add_argument("--max", type=int, default=50, help="max jobs per search")
    c.add_argument("--include-external", action="store_true",
                   help="LinkedIn: ignore easy_apply_only and also collect company-site jobs")
    c.set_defaults(func=cmd_collect)

    l = sub.add_parser("list", help="show stored jobs")
    l.add_argument("--status", default=None)
    l.add_argument("--limit", type=int, default=50)
    l.set_defaults(func=cmd_list)

    sc = sub.add_parser("score", help="score jobs against your resume via Claude")
    sc.add_argument("--limit", type=int, default=None, help="max jobs to score this run")
    sc.add_argument(
        "--rescore", action="store_true",
        help="also re-score jobs already marked 'scored' (e.g. after fixing config)"
    )
    sc.set_defaults(func=cmd_score)

    ap_ = sub.add_parser("apply", help="apply to queued (high-fit) jobs")
    ap_.add_argument("--limit", type=int, default=None, help="max applications this run")
    ap_.add_argument("--source", choices=["linkedin", "naukri", "indeed"], default="linkedin")
    ap_.add_argument(
        "--include-external", action="store_true",
        help="also visit jobs flagged easy_apply=0 (external ATS) instead of skipping them for free"
    )
    ap_.add_argument(
        "--unattended", action="store_true",
        help="never pause to ask an unknown question -- log it to the review queue "
             "(see 'jobbot review') and skip straight to the next job instead"
    )
    ap_.add_argument(
        "--posted-within", type=int, default=None, metavar="DAYS",
        help="only jobs posted in the last DAYS days; also takes unscored (new) jobs, not just queued"
    )
    ap_.set_defaults(func=cmd_apply)

    t = sub.add_parser("tailor", help="generate a tailored resume per queued job")
    t.add_argument("--limit", type=int, default=None)
    t.set_defaults(func=cmd_tailor)

    s = sub.add_parser("stats")
    s.set_defaults(func=cmd_stats)

    r = sub.add_parser("review", help="show questions apply --unattended couldn't answer")
    r.add_argument("--limit", type=int, default=200)
    r.set_defaults(func=cmd_review)

    rs = sub.add_parser("resolve", help="find which site (Workday, iCIMS, ...) external jobs apply on")
    rs.add_argument("--limit", type=int, default=None)
    rs.add_argument("--status", default="queued", choices=["new", "scored", "queued", "any"])
    rs.set_defaults(func=cmd_resolve)

    ax = sub.add_parser("apply-external", help="fill applications on external career sites (any ATS)")
    ax.add_argument("--limit", type=int, default=None)
    ax.add_argument("--ats", default=None, help="comma list, e.g. greenhouse,workday")
    ax.add_argument("--job", type=int, default=None, help="one job id")
    ax.add_argument("--source", choices=["linkedin", "naukri", "all"], default="all")
    ax.add_argument("--posted-within", type=int, default=None, metavar="DAYS",
                    help="only jobs posted in the last DAYS days")
    ax.set_defaults(func=cmd_apply_external)

    e = sub.add_parser("export")
    e.add_argument("--out", default="jobs.csv")
    e.add_argument("--status", default=None)
    e.set_defaults(func=cmd_export)

    nt = sub.add_parser("notify", help="text a status summary of the last run (iMessage)")
    nt.add_argument("--since", type=int, default=None, metavar="EPOCH",
                    help="summarise applications made since this time (default: last 2 hours)")
    nt.add_argument("--dry-run", action="store_true", help="print the text, don't send it")
    nt.set_defaults(func=cmd_notify)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
