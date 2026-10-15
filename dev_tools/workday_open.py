"""Open one Workday job for a hand-driven application.

    python dev_tools/workday_open.py <job_id>

Opens the job's careers page in the bot's Chrome profile, clicks the careers
site's own "Apply" link through to the Workday tenant, then STOPS and leaves
the window to the user. While it waits it prints a compact outline of every
Workday form field it sees (data-automation-id, label, type) each time the
page changes -- that's what a later pre-filler will be built from. It never
clicks Create Account / Sign In / Submit and never types anything.

Exits when the user closes every tab of the window, or after 45 minutes.
"""
import sys
import time

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from jobbot.browser import session
from jobbot.db import Store

OUTLINE_JS = """
() => {
  const out = [];
  // Workday fields carry data-automation-id; careers-site forms (Phenom,
  // Radancy) don't, so take every visible control on the page.
  const els = document.querySelectorAll('input:not([type=hidden]), select, textarea, '
    + 'button[data-automation-id], [role=combobox], [role=radio], [role=checkbox]');
  for (const e of els) {
    if (!(e.offsetWidth || e.offsetHeight)) continue;
    const box = e.closest('[data-automation-id]');
    const id = e.getAttribute('data-automation-id') || (box && box.getAttribute('data-automation-id')) || '';
    let label = e.getAttribute('aria-label') || '';
    if (!label && e.id) { const l = document.querySelector(`label[for="${e.id}"]`); if (l) label = l.innerText; }
    if (!label && e.tagName === 'BUTTON') label = e.innerText;
    if (!label) label = e.getAttribute('placeholder') || e.getAttribute('name') || '';
    out.push(`${e.tagName.toLowerCase()}${e.type ? '[' + e.type + ']' : ''} id=${id} label=${(label || '').trim().slice(0, 60)}`);
  }
  return out;
}
"""

APPLY_TEXTS = ["Apply now", "Apply Now", "Apply", "APPLY NOW", "APPLY"]


def main(job_id: int) -> None:
    store = Store("/Users/rooney/Documents/jobbot/jobs.db")
    job = store.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not job or not job["apply_url"]:
        sys.exit(f"Job {job_id} has no apply_url -- run `jobbot resolve` first.")
    print(f"{job['company']} -- {job['title']}\n{job['apply_url']}\n", flush=True)

    with session(profile_dir="~/.jobbot/chrome-profile") as ctx:
        page = ctx.new_page()
        page.goto(job["apply_url"], wait_until="domcontentloaded")
        page.wait_for_timeout(5000)

        # Careers sites (Radancy / Phenom / custom) link onward to Workday.
        if "myworkday" not in page.url:
            for text in APPLY_TEXTS:
                link = page.get_by_role("link", name=text, exact=True).or_(
                    page.get_by_role("button", name=text, exact=True)).first
                try:
                    if link.count() and link.is_visible():
                        try:
                            with ctx.expect_page(timeout=8000) as new:
                                link.click()
                            page = new.value
                        except Exception:
                            pass  # opened in the same tab
                        page.bring_to_front()
                        page.wait_for_timeout(6000)
                        break
                except Exception:
                    continue
        print(f"Now at: {page.url}", flush=True)
        if "myworkday" not in page.url:
            print("Not on a Workday page yet -- continue by hand in the window.", flush=True)
        print("Your turn: the window is yours. I'm only watching the form fields.\n", flush=True)

        seen_url, seen = None, set()
        deadline = time.time() + 45 * 60
        while time.time() < deadline:
            # Follow whichever tab is newest: Apply often opens Workday in a
            # new tab, and the user may close the careers-page tab.
            open_pages = [p for p in ctx.pages if not p.is_closed()]
            if not open_pages:
                break
            page = open_pages[-1]
            try:
                lines = page.evaluate(OUTLINE_JS)
            except Exception:
                lines = []
            key = (page.url, tuple(lines))
            if lines and key not in seen:
                seen.add(key)
                if page.url != seen_url:
                    print(f"\n== {page.url[:110]}", flush=True)
                    seen_url = page.url
                for line in lines:
                    print("   " + line, flush=True)
                print("   --", flush=True)
            time.sleep(4)
    print("Window closed -- done.", flush=True)


if __name__ == "__main__":
    main(int(sys.argv[1]))
