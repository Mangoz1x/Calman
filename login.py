"""Sign in to McMaster (Microsoft SSO: MacID password + authenticator code) with
Playwright, from the computer's password store (creds.py), and keep the browser profile in
.profile/ so a session lasts as long as McMaster lets it.

  .venv/bin/python login.py avenue      # sign in (if needed), print your courses
  .venv/bin/python login.py mosaic      # sign in (if needed), print the landing page title
  add --show to watch it in a window   (on Windows: .venv/Scripts/python)

Read-only by design: nothing here submits, enrols or posts. On a failure it
saves a screenshot to .debug/ and says which step it was on.
"""
import os
import re
import sys
import time

from playwright.sync_api import TimeoutError as Timeout
from playwright.sync_api import sync_playwright

import creds

ROOT = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(ROOT, ".profile")
DEBUG = os.path.join(ROOT, ".debug")
SITES = {
    "avenue": ("https://avenue.mcmaster.ca/", "/d2l/home"),  # D2L itself is at avenue.cllmcmaster.ca
    "mosaic": ("https://mosaic.mcmaster.ca/", "/prcsprd/EMPLOYEE/"),  # the student landing page, under /psp/ or /psc/
}
MS = "login.microsoftonline.com"


def shot(page, step):
    os.makedirs(DEBUG, exist_ok=True)
    path = os.path.join(DEBUG, f"{int(time.time())}-{step}.png")
    page.screenshot(path=path)
    return path


def enter(page, selector, value):
    """Type into a field once the page has settled, and check it took: Microsoft's
    page redraws just after loading and wipes anything filled before that."""
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except Timeout:
        pass  # some pages (Mosaic) poll forever and never go quiet
    box = page.locator(selector)
    for _ in range(3):
        box.focus()  # not a click: the footer overlaps the field on small windows
        box.fill("")
        box.press_sequentially(value, delay=25)
        if box.input_value() == value:
            return
        page.wait_for_timeout(800)
    raise SystemExit(f"could not fill {selector} (screenshot {shot(page, 'fill')})")


def microsoft(page):
    """Get through Microsoft's sign-in pages, whichever of them appear."""
    for _ in range(12):
        page.wait_for_load_state("domcontentloaded")
        if MS not in page.url:
            return
        # the password step first: the email box lingers while the pages slide over
        if page.locator("input[name=passwd]:not(.moveOffScreen):visible").count():
            enter(page, "input[name=passwd]:not(.moveOffScreen)", creds.password())
            page.click("#idSIButton9")
        elif page.locator("input[name=loginfmt]:not(.moveOffScreen):visible").count():
            enter(page, "input[name=loginfmt]:not(.moveOffScreen)", creds.account())
            page.click("#idSIButton9")
            page.locator("input[name=passwd]:not(.moveOffScreen):visible").wait_for(timeout=10000)
        elif page.locator("input[name=otc]:visible").count():
            enter(page, "input[name=otc]", creds.fresh_code())
            page.click("input[type=submit]:visible")
        elif page.locator("[data-value=PhoneAppOTP]:visible").count():
            # the list of ways to verify: the authenticator's code
            page.click("[data-value=PhoneAppOTP]")
        elif page.locator("#signInAnotherWay:visible").count():
            # it went for the default (a text or a push): ask for another way
            page.click("#signInAnotherWay")
        elif page.locator("#KmsiCheckboxField:visible, #idBtn_Back:visible").count() and "stay signed in" in page.content().lower():
            page.click("#idSIButton9")  # stay signed in: yes
        else:
            err = page.locator("#passwordError, #idSpan_SAOTCC_Error_OTC, #usernameError").all_inner_texts()
            if any(t.strip() for t in err):
                raise SystemExit(f"Microsoft said: {' '.join(err).strip()} (screenshot {shot(page, 'error')})")
        page.wait_for_timeout(1500)
    raise SystemExit(f"stuck on Microsoft's sign-in (screenshot {shot(page, 'stuck')})")


def mosaic(page):
    """Mosaic signs in on its own PeopleSoft form (MacID without the domain, and
    the password), not through Microsoft."""
    # the front page reaches either the form or (signed in) the home page through
    # a scripted redirect: wait for whichever comes
    for _ in range(30):
        if page.locator("#userid:visible").count():
            break
        if "/prcsprd/EMPLOYEE/" in page.url:
            return  # already signed in
        page.wait_for_timeout(500)
    enter(page, "#userid", creds.account().split("@")[0])
    enter(page, "#pwd", creds.password())
    page.click("input[name=Submit]:visible")
    # PeopleSoft polls the server, so the network never goes quiet: wait to leave the form
    try:
        page.wait_for_url(lambda u: "cmd=login" not in u, timeout=30000)
    except Timeout:
        pass  # still on the form: the error check below says why
    err = page.locator("#login_error, .PSERRORTEXT, #errorMsg").all_inner_texts()
    if any(t.strip() for t in err):
        raise SystemExit(f"Mosaic said: {' '.join(err).strip()} (screenshot {shot(page, 'mosaic-error')})")


def open_site(p, site, show=False):
    url, signed_in = SITES[site]
    os.makedirs(PROFILE, mode=0o700, exist_ok=True)  # it holds the session cookies
    ctx = p.chromium.launch_persistent_context(PROFILE, headless=not show, viewport={"width": 1280, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(url, wait_until="domcontentloaded")
    if site == "avenue" and page.locator("#login_button").count():
        page.click("#login_button")
    elif site == "mosaic":
        mosaic(page)
    page.wait_for_timeout(1500)
    if MS in page.url:
        microsoft(page)
    try:
        page.wait_for_url(lambda u: signed_in in u and MS not in u, timeout=30000)
    except Timeout:
        raise SystemExit(f"not signed in to {site}: ended on {page.url[:100]} (screenshot {shot(page, site)})")
    return ctx, page


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # a Windows console can't print every character
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    site = args[0] if args else "avenue"
    with sync_playwright() as p:
        ctx, page = open_site(p, site, show="--show" in sys.argv)
        try:
            page.wait_for_load_state("networkidle", timeout=3000)
        except Timeout:
            pass  # Mosaic never goes quiet
        print(f"signed in to {site}: {page.title()} ({page.url[:80]})")
        if site == "avenue":
            # the course list from D2L's own API, with the session's cookies, at
            # the newest LP API version this Avenue offers
            base = re.match(r"https://[^/]+", page.url).group(0)
            v = page.request.get(f"{base}/d2l/api/versions/")
            lp = next((x["LatestVersion"] for x in v.json() if x["ProductCode"] == "lp"), "1.30") if v.ok else "1.30"
            print(f"  api: {base} (versions {v.status}, lp {lp})")
            r = page.request.get(f"{base}/d2l/api/lp/{lp}/enrollments/myenrollments/?orgUnitTypeId=3")
            if r.ok:
                for item in r.json().get("Items", []):
                    ou = item["OrgUnit"]
                    if item.get("Access", {}).get("IsActive"):
                        print(f"  {ou['Code'] or '':<28} {ou['Name']}")
            else:
                print("  (course list: HTTP", r.status, ")")
        ctx.close()


if __name__ == "__main__":
    main()
