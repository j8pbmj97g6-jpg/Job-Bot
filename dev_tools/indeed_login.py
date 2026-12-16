"""Open the bot's persistent Chrome profile at Indeed's sign-in page and wait
(up to 20 min) for the user to sign in by hand. Applies to nothing. Prints
LOGGED_IN or STILL_LOGGED_OUT."""
import sys
import time

sys.path.insert(0, "/Users/rooney/Documents/jobbot")

from jobbot.browser import pause, session

SIGNIN = "https://secure.indeed.com/auth?co=IN&hl=en_IN&continue=https%3A%2F%2Fin.indeed.com%2F"


def signed_in(ctx) -> bool:
    """profile.indeed.com bounces to secure.indeed.com/auth unless signed in
    (the header's 'Sign in' link is not a reliable signal). Checked in a
    separate tab so the user's sign-in page is never navigated away from."""
    tab = ctx.new_page()
    try:
        tab.goto("https://profile.indeed.com/", wait_until="domcontentloaded", timeout=30_000)
        tab.wait_for_timeout(3000)
        return "secure.indeed.com/auth" not in tab.url
    except Exception:
        return False
    finally:
        tab.close()


with session() as ctx:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if signed_in(ctx):
        print("LOGGED_IN (already)", flush=True)
        sys.exit(0)
    page.goto(SIGNIN, wait_until="domcontentloaded", timeout=60_000)
    print("WAITING: sign in to Indeed in the browser window", flush=True)
    deadline = time.time() + 20 * 60
    while time.time() < deadline:
        # A tab can stay on a secure.indeed.com page after signing in, so don't
        # wait for the user to leave it -- just re-check every 10s.
        time.sleep(10)
        try:
            if signed_in(ctx):
                pause(3, 4)  # let the session cookies settle
                print("LOGGED_IN", flush=True)
                sys.exit(0)
        except Exception:
            pass
    print("STILL_LOGGED_OUT", flush=True)
