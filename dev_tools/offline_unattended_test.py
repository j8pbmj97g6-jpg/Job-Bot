"""Offline test: apply --unattended. An unknown question must NOT pause and
wait -- it should be logged to review_queue and raise _NeedsReview
immediately, so the caller can abandon this job and move to the next one
without ever blocking. A question that DOES have a cached/aliased answer
must still be answered normally, not skipped."""
import os
import sys
import tempfile
import time

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from playwright.sync_api import sync_playwright

from jobbot import apply_linkedin as A
from jobbot.db import Store

ok = True


def check(label, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("PASS" if cond else "FAIL") + f": {label} {detail}")


def page_with(b, html):
    p = b.new_page()
    p.set_content(html)
    return p


store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
# review_queue_items() joins against jobs, so a real row must exist first --
# in the live app job_id always refers to an actual job; this just mirrors
# that for the test.
JOB_ID, _ = store.upsert_job({
    "source": "linkedin", "external_id": "test-42", "url": "https://example.com/job/42",
    "title": "Test Job", "company": "Test Co", "collected_at": int(time.time()),
})
QT = "Do you own a personal jetpack?"  # deliberately unaliasable -- not a known pattern

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)

    # 1) Unknown text question, unattended=True -- must return almost
    #    instantly (not wait up to 900s), raise _NeedsReview, and log it.
    pg = page_with(b, f'<div id="w"><input id="t" type="text" aria-label="{QT}" required></div>')
    t0 = time.time()
    raised = False
    try:
        A._fill_field(None, pg.locator("#w"), QT, store, JOB_ID, True)
    except A._NeedsReview as e:
        raised = True
        caught_q = e.question
    elapsed = time.time() - t0
    check("unattended unknown question raises _NeedsReview immediately",
          raised and elapsed < 3, f"(elapsed={elapsed:.1f}s)")
    check("_NeedsReview carries the question text", raised and caught_q == QT)

    logged = store.review_queue_items()
    check("question logged to review_queue", len(logged) == 1 and logged[0]["question_raw"] == QT)
    check("review_queue entry is linked to the right job", logged[0]["job_id"] == JOB_ID)
    check("field_type recorded", logged[0]["field_type"] == "text")

    # 2) Same question again, unattended=True, but NOW it has a cached
    #    answer -- must be answered normally, NOT skipped/logged again.
    store.put_answer(QT, "5", "text", display_question=QT)
    pg2 = page_with(b, f'<div id="w"><input id="t" type="text" aria-label="{QT}" required></div>')
    r2 = A._fill_field(None, pg2.locator("#w"), QT, store, JOB_ID, True)
    val2 = pg2.locator("#t").input_value()
    check("cached answer used even in unattended mode (not skipped)",
          r2 is True and val2 == "5", f"(got value={val2!r})")
    check("no second review_queue entry for the now-cached question", len(store.review_queue_items()) == 1)

    # 3) _handle_step must let _NeedsReview propagate (not swallow it like a
    #    normal per-field exception) so the caller can abandon the whole job.
    QT2 = "Another brand-new unanswerable question?"
    pg3 = page_with(
        b,
        f'<div><label for="t2">{QT2}</label><input id="t2" type="text" aria-label="{QT2}" required></div>',
    )
    propagated = False
    try:
        A._handle_step(pg3, store, JOB_ID, True)
    except A._NeedsReview:
        propagated = True
    check("_handle_step lets _NeedsReview propagate out (doesn't swallow it)", propagated)

    # 4) Unattended=False (default) must behave exactly as before -- this is
    #    a regression guard, not exercising the new code path at all.
    QT3 = "Yet another never-seen question?"
    pg4 = page_with(b, f'<div id="w"><input id="t3" type="text" aria-label="{QT3}" required></div>'
                        "<script>setTimeout(()=>{document.getElementById('t3').value='answered'},1500)</script>")
    r4 = A._fill_field(None, pg4.locator("#w"), QT3, store, JOB_ID, False)
    check("unattended=False still waits and accepts a browser answer (unchanged default behavior)",
          r4 is True and store.get_answer(QT3) is not None)

    b.close()

print("ALL PASS" if ok else "SOME FAILED")
