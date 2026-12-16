"""Run apply_indeed on given job ids. Dry run by default (stops before Submit);
pass --submit to really submit (uses applier.auto_submit from config).

    .venv/bin/python dev_tools/try_indeed_apply.py <job_id> [<job_id> ...] [--submit]
"""
import os
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

import yaml

from jobbot import apply_indeed
from jobbot.browser import session
from jobbot.db import Store

submit = "--submit" in sys.argv
ids = [int(a) for a in sys.argv[1:] if a.isdigit()]
cfg = yaml.safe_load(open("/Users/rooney/Documents/jobbot/config.yaml"))
prof = cfg.get("profile", {})
store = Store("/Users/rooney/Documents/jobbot/" + cfg.get("database", "jobs.db"))
with session(profile_dir=cfg.get("profile_dir", "~/.jobbot/chrome-profile")) as ctx:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    for jid in ids:
        job = store.conn.execute("SELECT * FROM jobs WHERE id = ?", (jid,)).fetchone()
        out = apply_indeed.apply_to_job(
            page, store, job, auto_submit=submit and cfg.get("applier", {}).get("auto_submit", False),
            resume_name=os.path.basename(prof.get("resume_path", "")) or None, resume_path=prof.get("resume_path"), dry_run=not submit)
        print("OUTCOME:", jid, out, flush=True)
        if submit:
            store.log_application(jid, mode="auto", outcome=out)
