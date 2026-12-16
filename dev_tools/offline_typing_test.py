"""Offline test: apply-external must not take a half-typed answer. While the
text box has focus the read-back is empty; once the user clicks out of it,
the full text is returned."""
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from playwright.sync_api import sync_playwright

from jobbot import apply_external as X
from jobbot.db import Store

store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
app = X.ExternalApplier(store, {"profile": {"contact": {"name": "T U", "line": "t@e.com"}}})
captured = {}


def fake_await(label, read, options=None, timeout=600, page=None):
    # Poll read() like the real waiter: 1 s ticks, value must hold for 2 reads.
    last, stable, seen = "", 0, []
    for _ in range(20):
        v = read()
        seen.append(v)
        if v and v == last:
            stable += 1
            if stable >= 2:
                captured["seen"] = seen
                return v, "browser"
        else:
            last, stable = v, 0
        page.wait_for_timeout(1000)
    captured["seen"] = seen
    return "", "timeout"


X._await_answer = fake_await
ok = True
with sync_playwright() as p:
    pg = p.chromium.launch(headless=True).new_page()
    pg.set_content('<label for=q>Why are some countries rich?*</label><textarea id=q required></textarea><button id=o>x</button>')
    f = next(f for f in pg.evaluate(X.FIELDS_JS) if f["kind"] == "textarea")
    pg.click("#q")
    pg.keyboard.type("mainly because of")   # user pauses here, still in the box
    # 4 s later the user finishes the sentence and clicks out of the box.
    pg.evaluate("""() => setTimeout(() => {
        const q = document.getElementById('q'); q.value += ' institutions and trade.'; q.blur(); }, 4000)""")
    app._ask_user(pg, f)
    saved = store.get_answer("Why are some countries rich?*") or store.get_answer("Why are some countries rich?")
    got = saved["answer"] if saved else None
    print("saved:", got, "| reads:", captured.get("seen"))
    ok = got == "mainly because of institutions and trade."
print("PASS" if ok else "FAIL", "- half-typed answer is not taken")
print("ALL PASS" if ok else "SOME FAILED")

# 2) While waiting, an answer written into the answers table (drafted by the
#    Claude session) is filled into the box and used.
import sqlite3  # noqa: E402
ok2 = False
with sync_playwright() as p:
    pg = p.chromium.launch(headless=True).new_page()
    pg.set_content('<label for=q>Describe an AI feature you evaluated.*</label><textarea id=q required></textarea>')
    f = next(f for f in pg.evaluate(X.FIELDS_JS) if f["kind"] == "textarea")
    threading.Timer(2.0, lambda: Store(store.path if hasattr(store, "path") else store.conn.execute(
        "PRAGMA database_list").fetchone()[2]).put_answer(
        "Describe an AI feature you evaluated.", "Drafted answer.", "textarea",
        display_question="Describe an AI feature you evaluated.")).start()
    r = app._ask_user(pg, f)
    ok2 = r == "store" and pg.input_value("#q") == "Drafted answer."
    print("PASS" if ok2 else "FAIL", "- drafted answer from the answers table is filled", r, pg.input_value("#q"))
print("ALL PASS" if ok and ok2 else "SOME FAILED")
