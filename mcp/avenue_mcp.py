"""Avenue to Learn as read-only MCP tools, so Claude (or any MCP client) can look
things up in Avenue for the student who runs it.

Signs in the way login.py does (Microsoft SSO: MacID password + authenticator
code, both from the computer's password store via creds.py: the macOS Keychain
or Windows Credential Manager) in a headless Chromium whose profile
lives in .profile-mcp/ - separate from login.py's .profile/ so the two never
fight over Chromium's profile lock. Credentials never leave this computer and no
tool ever returns them.

Read-only by design: every tool is an HTTP GET or a page load, and logout URLs
are refused. Nothing submits, posts or enrols. (Like any browser, opening a
content topic may count as "viewed" in Avenue's completion tracking.)

  .venv/bin/python mcp/avenue_mcp.py --check   # sign in and print courses + what's due (from the repo folder;
                                               #   on Windows: .venv/Scripts/python)
  (the Claude desktop app runs it with no arguments, as an MCP server over stdio)
"""
import asyncio
import atexit
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional
from urllib.parse import unquote, urlencode, urlparse
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))               # mcp/: this server's profile and downloads
sys.path.insert(0, os.path.dirname(ROOT))                       # the folder above: login.py, creds.py

from mcp.server.fastmcp import FastMCP, Image  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

import login  # noqa: E402  - login.microsoft(), login.shot(), login.MS

BASE = "https://avenue.cllmcmaster.ca"   # where D2L actually lives
ENTRY = "https://avenue.mcmaster.ca/"    # the MacID sign-in button
HOSTS = {"avenue.cllmcmaster.ca", "avenue.mcmaster.ca"}
PROFILE = os.path.join(ROOT, ".profile-mcp")
DOWNLOADS = os.path.join(ROOT, "downloads")
LIMIT = 60_000      # default max characters a tool returns
RECHECK = 300       # seconds between "still signed in?" checks
MAX_PAGES = 25      # cap when following paged API results
IDLE = 180          # seconds idle before the browser is closed (frees the profile)
LOCK_WAIT = 60      # seconds to wait for another copy to free the profile
CHUNK_DAYS = 31     # calendar requests are split into windows this long
TZ = ZoneInfo("America/Toronto")
MOSAIC = "https://mosaic.mcmaster.ca"
MOSAIC_C = MOSAIC + "/psc/prcsprd/EMPLOYEE/SA/c/"   # Mosaic (PeopleSoft) components
STUDENT_CENTER = "SA_LEARNER_SERVICES.SSS_STUDENT_CENTER.GBL"
CHILDSMATH = "https://www.childsmath.ca"
CM_FORMS = CHILDSMATH + "/childsa/forms/"
# components that change things (enrol, drop, swap, cart, pay): never opened
MOSAIC_REFUSE = re.compile(r"SSENRL_(ADD|DROP|SWAP|EDIT)|SSR_SSENRL_CART|ENRL_CART|PAYMENT|MAKE_PMT|SSF_SS_PAY", re.I)


for _stream in (sys.stdout, sys.stderr):
    # a Windows console can't print every character in a course name: don't crash on one
    # (the MCP channel itself is always UTF-8; the library sets that up)
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


def log(*a):
    # stdout is the MCP channel: anything human-readable goes to stderr
    print("[avenue]", *a, file=sys.stderr, flush=True)


# --- the browser (Playwright's sync API, all on one dedicated thread) ---------

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="avenue-browser")
_s = {"pw": None, "ctx": None, "versions": None, "checked": 0.0}


def _reset():
    try:
        if _s["ctx"] is not None:
            _s["ctx"].close()
    except Exception:
        pass
    try:
        if _s["pw"] is not None:
            _s["pw"].stop()
    except Exception:
        pass
    _s.update(pw=None, ctx=None, checked=0.0, mpage=None, cmpage=None, cm_courses=None)


def _ctx():
    if _s["ctx"] is None:
        _s["pw"] = sync_playwright().start()
        os.makedirs(PROFILE, mode=0o700, exist_ok=True)  # it holds the session cookies
        # The Claude app runs one copy of this server per mode (chat, Cowork), all on
        # this profile, and only one Chromium can hold it: a copy closes its browser
        # after IDLE seconds unused, and the other waits for that here.
        deadline = time.time() + LOCK_WAIT
        while True:
            try:
                _s["ctx"] = _s["pw"].chromium.launch_persistent_context(
                    PROFILE, headless=True, viewport={"width": 1280, "height": 900}
                )
                break
            except PlaywrightError as e:
                if time.time() > deadline:
                    _reset()
                    raise RuntimeError("the browser profile is in use by another copy of this "
                                       "server (Claude chat and Cowork each run one); try again "
                                       f"in a few minutes. ({str(e)[:200]})") from None
                log("browser profile busy, waiting:", str(e)[:120])
                time.sleep(3)
    return _s["ctx"]


def _signed_in():
    lp = (_s["versions"] or {}).get("lp", "1.30")
    r = _ctx().request.get(f"{BASE}/d2l/api/lp/{lp}/users/whoami",
                           fail_on_status_code=False, max_redirects=0)
    return r.status == 200 and "json" in r.headers.get("content-type", "")


def _sign_in():
    page = _ctx().new_page()
    try:
        page.goto(ENTRY, wait_until="domcontentloaded")
        if page.locator("#login_button").count():
            page.click("#login_button")
        page.wait_for_timeout(1500)
        if login.MS in page.url:
            login.microsoft(page)  # password, authenticator code, "stay signed in"
        for _ in range(30):
            if _signed_in():
                return
            page.wait_for_timeout(1000)
        raise RuntimeError(f"sign-in did not finish: ended on {page.url[:100]} "
                           f"(screenshot {login.shot(page, 'mcp-signin')})")
    finally:
        page.close()


def _ensure(force=False):
    if not force and time.time() - _s["checked"] < RECHECK:
        return
    if not _signed_in():
        log("not signed in; signing in")
        _sign_in()
    _s["checked"] = time.time()


def _versions():
    if _s["versions"] is None:
        r = _ctx().request.get(f"{BASE}/d2l/api/versions/", fail_on_status_code=False)
        if not r.ok:
            raise RuntimeError(f"could not read Avenue's API versions (HTTP {r.status})")
        _s["versions"] = {x["ProductCode"]: x["LatestVersion"] for x in r.json()}
    return _s["versions"]


def _url(path, params=None):
    """An Avenue URL from a path or full URL; {lp}, {le}, ... become API versions."""
    if path.startswith(("http://", "https://")):
        host = urlparse(path).hostname
        if host not in HOSTS:
            raise ValueError(f"only Avenue URLs ({', '.join(sorted(HOSTS))}), not {host}")
        url = path
    else:
        url = BASE + ("" if path.startswith("/") else "/") + path
    if "logout" in url.lower():
        raise ValueError("refusing a logout URL: it would end the session")
    if "{" in url:
        ver = _versions()
        url = re.sub(r"\{(\w+)\}", lambda m: ver.get(m.group(1), m.group(0)), url)
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        url += ("&" if "?" in url else "?") + urlencode(clean)
    return url


def _get(path, params=None):
    """GET with the session's cookies, signing in again once if Avenue bounces us."""
    _ensure()
    url = _url(path, params)
    r = _ctx().request.get(url, fail_on_status_code=False)
    bounced = r.status == 401 or "/d2l/login" in r.url or login.MS in r.url
    if bounced or (r.status == 403 and not _signed_in()):  # 403 can also just mean "not yours"
        _ensure(force=True)
        r = _ctx().request.get(url, fail_on_status_code=False)
    return r


def _all_pages(path, params, data):
    pages = 1
    if isinstance(data, dict) and "PagingInfo" in data and "Items" in data:  # PagedResultSet
        items = list(data["Items"])
        while data["PagingInfo"].get("HasMoreItems") and pages < MAX_PAGES:
            data = _get(path, {**params, "bookmark": data["PagingInfo"]["Bookmark"]}).json()
            items += data.get("Items", [])
            pages += 1
        return {"Items": items, "pages": pages}
    if isinstance(data, dict) and "Objects" in data and "Next" in data:  # ObjectListPage
        objs = list(data["Objects"])
        while data.get("Next") and pages < MAX_PAGES:
            data = _get(data["Next"]).json()
            objs += data.get("Objects", [])
            pages += 1
        return {"Objects": objs, "pages": pages}
    return data


def _fetch(path, params=None, all_pages=False):
    r = _get(path, params)
    ctype = r.headers.get("content-type", "")
    if not r.ok:
        return {"error": f"HTTP {r.status}", "url": r.url, "body": r.text()[:2000]}
    if "json" not in ctype:
        return {"url": r.url, "content_type": ctype, "text": r.text()}
    data = r.json()
    return _all_pages(path, params or {}, data) if all_pages else data


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# --- what the tools do ---------------------------------------------------------

def _status():
    _ensure(force=True)
    return {"signed_in_as": _fetch("/d2l/api/lp/{lp}/users/whoami"), "api_versions": _versions()}


def _courses(include_inactive=False):
    data = _fetch("/d2l/api/lp/{lp}/enrollments/myenrollments/", {"orgUnitTypeId": 3}, all_pages=True)
    if "error" in data:
        return data
    out = []
    for it in data.get("Items", []):
        ou, acc = it["OrgUnit"], it.get("Access", {})
        if include_inactive or acc.get("IsActive"):
            out.append({"id": ou["Id"], "code": ou.get("Code"), "name": ou["Name"],
                        "active": acc.get("IsActive"), "start": acc.get("StartDate"),
                        "end": acc.get("EndDate"), "last_accessed": acc.get("LastAccessed")})
    return out


def _due(days_ahead=14, days_back=0):
    now = datetime.now(timezone.utc)
    start, end = _iso(now - timedelta(days=days_back)), _iso(now + timedelta(days=days_ahead))
    courses = _courses()
    if isinstance(courses, dict):
        return courses
    ids = ",".join(str(c["id"]) for c in courses)
    out = {"from": start, "to": end,
           "courses": {str(c["id"]): c["code"] or c["name"] for c in courses}}
    window = {"startDateTime": start, "endDateTime": end, "orgUnitIdsCSV": ids}
    for key, path in (("work_to_do", "/d2l/api/le/{le}/content/myItems/due/"),
                      ("calendar", "/d2l/api/le/{le}/calendar/events/myEvents/")):
        try:
            out[key] = _fetch(path, window, all_pages=True)
        except Exception as e:  # one failing source shouldn't hide the other
            out[key] = {"error": str(e)}
    return out


SECTIONS = {
    "announcements": "/d2l/api/le/{le}/{ou}/news/",
    "content": "/d2l/api/le/{le}/{ou}/content/toc",
    "grades": "/d2l/api/le/{le}/{ou}/grades/values/myGradeValues/",
    "final_grade": "/d2l/api/le/{le}/{ou}/grades/final/values/myGradeValue",
    "assignments": "/d2l/api/le/{le}/{ou}/dropbox/folders/",
    "quizzes": "/d2l/api/le/{le}/{ou}/quizzes/",
    "discussions": "/d2l/api/le/{le}/{ou}/discussions/forums/",
    "calendar": "/d2l/api/le/{le}/{ou}/calendar/events/",
    "classlist": "/d2l/api/le/{le}/{ou}/classlist/",
}


def _course(org_unit_id, section):
    return _fetch(SECTIONS[section].replace("{ou}", str(int(org_unit_id))), all_pages=True)


def _day(value, default, end=False):
    """A date ("2026-11-03", "today", "+14" days from today, "-7") as a Toronto-local
    datetime: midnight, or the end of that day."""
    today = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    v = str(value).strip().lower() if value not in (None, "") else default
    if v == "today":
        d = today
    elif re.fullmatch(r"[+-]\d+", v):
        d = today + timedelta(days=int(v))
    else:
        d = datetime.strptime(v[:10], "%Y-%m-%d").replace(tzinfo=TZ)
    return d + timedelta(days=1, microseconds=-1) if end else d


def _local(iso):
    """D2L's UTC times as Toronto-local "YYYY-MM-DD HH:MM"."""
    if not iso:
        return None
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return t.astimezone(TZ).strftime("%Y-%m-%d %H:%M")


def _items(data):
    return data.get("Objects", data.get("Items", [])) if isinstance(data, dict) else (data or [])


def _calendar(start_date=None, end_date=None, course_ids=None, include_description=False):
    start, end = _day(start_date, "today"), _day(end_date, "+14", end=True)
    if end < start:
        raise ValueError("end_date is before start_date")
    courses = _courses()
    if isinstance(courses, dict):
        return courses
    names = {c["id"]: c["code"] or c["name"] for c in courses}
    ids = [int(i) for i in course_ids] if course_ids else list(names)
    events, seen, t = [], set(), start
    while t <= end:  # in windows: Avenue limits how far one request may reach
        u = min(end, t + timedelta(days=CHUNK_DAYS))
        data = _fetch("/d2l/api/le/{le}/calendar/events/myEvents/",
                      {"startDateTime": _iso(t), "endDateTime": _iso(u),
                       "orgUnitIdsCSV": ",".join(map(str, ids))}, all_pages=True)
        if isinstance(data, dict) and "error" in data:
            return data
        for ev in _items(data):
            key = ev.get("CalendarEventId") or (ev.get("Title"), ev.get("StartDateTime"))
            if key in seen:
                continue
            seen.add(key)
            assoc = ev.get("AssociatedEntity") or {}
            item = {"start": _local(ev.get("StartDateTime")), "end": _local(ev.get("EndDateTime")),
                    "all_day": ev.get("IsAllDayEvent"), "title": ev.get("Title"),
                    "course": names.get(ev.get("OrgUnitId"), ev.get("OrgUnitName") or ev.get("OrgUnitId")),
                    "org_unit_id": ev.get("OrgUnitId"), "location": ev.get("LocationName") or None,
                    "type": assoc.get("AssociatedEntityType"), "link": assoc.get("Link")}
            if include_description:
                item["description"] = ev.get("Description")
            events.append(item)
        t = u + timedelta(microseconds=1)
    events.sort(key=lambda e: e["start"] or "")
    return {"from": start.strftime("%Y-%m-%d"), "to": end.strftime("%Y-%m-%d"),
            "count": len(events), "events": events}


def _html_text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def _updates(days=7, max_body=1500):
    """Announcements across active courses posted in the last N days, newest first."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    courses = _courses()
    if isinstance(courses, dict):
        return courses
    out = []
    for c in courses:
        data = _fetch(f"/d2l/api/le/{{le}}/{c['id']}/news/")
        if isinstance(data, dict) and "error" in data:
            continue  # a course with announcements turned off
        for n in _items(data):
            when = n.get("StartDate") or n.get("CreatedDate")
            if not when or datetime.fromisoformat(when.replace("Z", "+00:00")) < since:
                continue
            body = (n.get("Body") or {})
            text = body.get("Text") or _html_text(body.get("Html"))
            out.append({"date": _local(when), "course": c["code"] or c["name"], "org_unit_id": c["id"],
                        "title": n.get("Title"), "text": text[:max_body]})
    out.sort(key=lambda x: x["date"], reverse=True)
    return {"since": _local(_iso(since)), "count": len(out), "announcements": out}


def _grades_all():
    """Every active course's grade items and final grade (where released)."""
    courses = _courses()
    if isinstance(courses, dict):
        return courses
    out = []
    for c in courses:
        vals = _fetch(f"/d2l/api/le/{{le}}/{c['id']}/grades/values/myGradeValues/")
        final = _fetch(f"/d2l/api/le/{{le}}/{c['id']}/grades/final/values/myGradeValue")
        items = [] if isinstance(vals, dict) and "error" in vals else [
            {"item": v.get("GradeObjectName"), "grade": v.get("DisplayedGrade"),
             "points": v.get("PointsNumerator"), "out_of": v.get("PointsDenominator"),
             "weighted": v.get("WeightedNumerator"), "weight": v.get("WeightedDenominator")}
            for v in _items(vals)]
        out.append({"course": c["code"] or c["name"], "org_unit_id": c["id"], "items": items,
                    "final": None if isinstance(final, dict) and "error" in final else
                    (final or {}).get("DisplayedGrade")})
    return out


# --- Mosaic (PeopleSoft): its own sign-in (MacID + password, no 2FA), read-only ----

def _settle(page, ms=12000):
    """PeopleSoft posts back behind its own spinner: wait for it to go."""
    page.wait_for_timeout(600)
    try:
        page.wait_for_function(
            "() => { const w = document.querySelector('#WAIT_win0');"
            " return !w || getComputedStyle(w).display === 'none' || getComputedStyle(w).visibility === 'hidden'; }",
            timeout=ms)
    except PlaywrightError:
        pass
    page.wait_for_timeout(300)


def _mosaic_text(page):
    t = page.evaluate("() => document.body.innerText")
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t\xa0]+", " ", t)).strip()


def _mosaic_home(page):
    """After signing in, let Mosaic finish landing on the student home page: a
    component opened before that is refused. (Never go back through the front door
    or its ?cmd=login page while signed in: that starts a new, empty session.)"""
    try:
        page.wait_for_url(lambda u: "/prcsprd/EMPLOYEE/" in u, timeout=30000)
    except PlaywrightError:
        pass
    _settle(page)
    page.wait_for_timeout(2500)


def _mosaic_open(component):
    """Open a Mosaic component (or a full Mosaic URL), signing in if needed."""
    url = component if component.startswith("http") else MOSAIC_C + component
    if urlparse(url).hostname != "mosaic.mcmaster.ca":
        raise ValueError("only Mosaic URLs (mosaic.mcmaster.ca)")
    if MOSAIC_REFUSE.search(url) or "logout" in url.lower() or "cmd=logout" in url.lower():
        raise ValueError("refusing a Mosaic page that changes things (enrolment, payment) or signs out")
    page = _s.get("mpage")
    if page is None or page.is_closed():
        page = _s["mpage"] = _ctx().new_page()
    for attempt in (1, 2, 3):
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        _settle(page)
        if "cmd=login" in page.url or page.locator("#userid:visible").count():
            if attempt == 3:
                raise RuntimeError(f"Mosaic sign-in failed (screenshot {login.shot(page, 'mcp-mosaic')})")
            # sign in from the front page: a sign-in reached by bouncing off a deep
            # link leaves a session that is refused every component
            log("Mosaic: signing in")
            page.goto(MOSAIC + "/", wait_until="domcontentloaded", timeout=45000)
            login.mosaic(page)
            _mosaic_home(page)
            continue
        if "not authorized to access this component" in _mosaic_text(page):
            # what Mosaic shows a stale session (expired cookies left in the profile)
            # instead of its sign-in form: sign in from the front page
            if attempt == 3:
                raise RuntimeError(f"Mosaic does not allow this page from here: {url}")
            log("Mosaic: session not valid; signing in")
            page.goto(MOSAIC + "/", wait_until="domcontentloaded", timeout=45000)
            login.mosaic(page)  # signs in if the form appears, else returns
            _mosaic_home(page)
            continue
        return page


def _mosaic_terms(page):
    return page.evaluate(
        "() => [...document.querySelectorAll('input[type=radio][id^=\"SSR_DUMMY_RECV1$sels$\"]')]"
        ".map(r => ({id: r.id, term: r.closest('tr').innerText.replace(/\\s+/g, ' ').trim()}))")


def _mosaic_pick_term(page, term):
    """On a 'Select a term' page: choose the term (by name, e.g. "2026 Fall";
    default the first, the current one) and continue."""
    terms = _mosaic_terms(page)
    if not terms:
        return None  # one term only: PeopleSoft goes straight in
    if not term:  # the term we're in: Fall Sep-Dec, Winter Jan-Apr, else Spring/Summer
        now = datetime.now(TZ)
        season = "Fall" if now.month >= 9 else "Winter" if now.month <= 4 else "S"
        term = next((t["term"] for t in terms if t["term"].startswith(f"{now.year} {season}")), terms[0]["term"])
    pick = next((t for t in terms if term.lower() in t["term"].lower()), None)
    if pick is None:
        raise ValueError(f"no term matching {term!r}; Mosaic has: {', '.join(t['term'] for t in terms)}")
    page.click(f"[id='{pick['id']}']")
    page.click("#DERIVED_SSS_SCT_SSR_PB_GO")
    _settle(page)
    return pick["term"]


_CLASS_ROWS_JS = r"""
() => {
  const out = [], g = (p, i) => { const x = document.getElementById(p + '$' + i); return x ? x.innerText.trim() : ''; };
  let course = null, k = -1, last = {};
  for (const e of document.querySelectorAll('td.PAGROUPDIVIDER, [id^="MTG_SCHED$"]')) {
    if (e.matches('td.PAGROUPDIVIDER')) { course = e.innerText.trim(); k += 1; last = {}; continue; }
    const i = e.id.split('$')[1];
    const row = {course, status: g('STATUS', k), units: g('DERIVED_REGFRM1_UNT_TAKEN', k),
      grade: g('DERIVED_REGFRM1_CRSE_GRADE_OFF', k),
      class_nbr: g('DERIVED_CLS_DTL_CLASS_NBR', i) || last.class_nbr, section: g('MTG_SECTION', i) || last.section,
      component: g('MTG_COMP', i) || last.component, days_times: g('MTG_SCHED', i), room: g('MTG_LOC', i),
      instructor: g('DERIVED_CLS_DTL_SSR_INSTR_LONG', i), dates: g('MTG_DATES', i)};
    last = row; out.push(row);
  }
  return out;
}
"""


def _mosaic_classes(term=None):
    """The class list for a term: every meeting pattern of every enrolled class."""
    cache = _s.setdefault("mcache", {})
    hit = cache.get(term or "")
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    page = _mosaic_open("SA_LEARNER_SERVICES.SSR_SSENRL_LIST.GBL")
    chosen = _mosaic_pick_term(page, term)
    rows = page.evaluate(_CLASS_ROWS_JS)
    result = {"term": chosen, "classes": rows}
    cache[term or ""] = (time.time(), result)
    return result


_DAY = {"Mo": 0, "Tu": 1, "We": 2, "Th": 3, "Fr": 4, "Sa": 5, "Su": 6}


def _mosaic_schedule(start_date=None, end_date=None, term=None):
    """Class meetings on each date in a range, from the term class lists' weekly
    patterns and start/end dates (every term unless one is named)."""
    start, end = _day(start_date, "today"), _day(end_date, "+7", end=True)
    if end < start:
        raise ValueError("end_date is before start_date")
    if term:
        lists = [_mosaic_classes(term)]
    else:
        page = _mosaic_open("SA_LEARNER_SERVICES.SSR_SSENRL_LIST.GBL")
        lists = [_mosaic_classes(t["term"]) for t in (_mosaic_terms(page) or [{"term": None}])]
    meetings, unscheduled = [], []
    for lst in lists:
        for r in lst["classes"]:
            m = re.match(r"((?:Mo|Tu|We|Th|Fr|Sa|Su)+)\s+(\d{1,2}:\d{2}[AP]M)\s*-\s*(\d{1,2}:\d{2}[AP]M)", r["days_times"])
            d = re.match(r"(\d{4}/\d{2}/\d{2})\s*-\s*(\d{4}/\d{2}/\d{2})", r["dates"])
            if not m or not d:
                unscheduled.append({k: r[k] for k in ("course", "section", "component", "days_times", "room", "dates")})
                continue
            days = {_DAY[x] for x in re.findall(r"Mo|Tu|We|Th|Fr|Sa|Su", m.group(1))}
            first = max(start.date(), datetime.strptime(d.group(1), "%Y/%m/%d").date())
            last = min(end.date(), datetime.strptime(d.group(2), "%Y/%m/%d").date())
            day = first
            while day <= last:
                if day.weekday() in days:
                    meetings.append({"date": day.isoformat(), "weekday": day.strftime("%a"),
                                     "start": datetime.strptime(m.group(2), "%I:%M%p").strftime("%H:%M"),
                                     "end": datetime.strptime(m.group(3), "%I:%M%p").strftime("%H:%M"),
                                     "course": r["course"], "component": r["component"], "section": r["section"],
                                     "room": r["room"], "instructor": r["instructor"], "term": lst["term"]})
                day += timedelta(days=1)
    meetings.sort(key=lambda x: (x["date"], x["start"]))
    seen, unique = set(), []
    for x in meetings:  # the same meeting can be listed twice (a combined section)
        key = (x["date"], x["start"], x["course"], x["section"])
        if key not in seen:
            seen.add(key)
            unique.append(x)
    return {"from": start.strftime("%Y-%m-%d"), "to": end.strftime("%Y-%m-%d"), "count": len(unique),
            "meetings": unique, "not_on_a_schedule": unscheduled,
            "note": "Built from each class's weekly pattern and start/end dates: holidays, reading "
                    "week and one-off cancellations are not removed."}


def _mosaic_grades(term=None):
    page = _mosaic_open("SA_LEARNER_SERVICES.SSR_SSENRL_GRADE.GBL")
    chosen = _mosaic_pick_term(page, term)
    text = _mosaic_text(page)
    i = text.find("View My Grades")
    return {"term": chosen, "text": text[i:] if i >= 0 else text}


def _mosaic_student_center_go(option_text):
    """Student Center's "other academic..." menu: pick an entry and press Go."""
    page = _mosaic_open(STUDENT_CENTER)
    sel = "#DERIVED_SSS_SCL_SSS_MORE_ACADEMICS"
    value = page.evaluate(f"(t) => {{ const o = [...document.querySelector('{sel}').options]"
                          ".find(o => o.text.trim().toLowerCase() === t.toLowerCase()); return o ? o.value : null; }",
                          option_text)
    if value is None:
        raise ValueError(f"Student Center has no '{option_text}' entry")
    page.select_option(sel, value)
    _settle(page, 4000)
    page.click("#DERIVED_SSS_SCL_SSS_GO_1")
    _settle(page)
    return page


def _mosaic_exams(event=None):
    page = _mosaic_student_center_go("Exam Schedule")
    events = [t.strip() for t in page.locator("a").all_inner_texts() if re.search(r"exam", t, re.I)
              and re.search(r"\d{4}", t)]
    if event:
        link = page.locator("a", has_text=re.compile(re.escape(event), re.I)).first
        if not link.count():
            raise ValueError(f"no exam event matching {event!r}; Mosaic has: {', '.join(events)}")
        link.click()
        _settle(page)
    text = _mosaic_text(page)
    if event:  # the event's table follows the policy text: start at its heading
        hits = [m.start() for m in re.finditer(re.escape(event), text, re.I)]
        i = hits[-1] if hits else text.find("Student Exams")
    else:
        i = text.find("Exam Events")
    return {"events": events, "text": text[i:] if i >= 0 else text}


def _mosaic_account(year=None):
    page = _mosaic_open(STUDENT_CENTER)
    page.locator("a", has_text=re.compile(r"^\s*Account Summary\s*$")).first.click()
    _settle(page)
    # the statement shows nothing until an academic year is chosen (default the latest)
    sel = "#MCM_NETBILL_WRK_ACAD_YEAR"
    years = page.evaluate(f"() => {{ const s = document.querySelector('{sel}'); return s ? [...s.options]"
                          ".filter(o => o.value.trim()).map(o => ({value: o.value, text: o.text.trim()})) : []; }")
    chosen = None
    if years:
        chosen = years[-1] if not year else next((y for y in years if str(year) in y["text"]), None)
        if chosen is None:
            raise ValueError(f"no academic year matching {year!r}; Mosaic has: {', '.join(y['text'] for y in years)}")
        page.select_option(sel, chosen["value"])
        _settle(page, 4000)
        page.click("#MCM_NETBILL_WRK_MCM_NET_BILL_LINK")
        _settle(page)
    return {"academic_year": chosen and chosen["text"], "years": [y["text"] for y in years],
            "text": _mosaic_text(page)}


def _mosaic_page_text(url_or_component):
    page = _mosaic_open(url_or_component)
    links = page.evaluate("() => [...document.querySelectorAll('a[href]')].map(a => ({text: a.innerText.trim(), href: a.href}))"
                          ".filter(l => l.text && l.href.startsWith('http')).slice(0, 300)")
    return {"title": page.title(), "url": page.url, "text": _mosaic_text(page), "links": links}


# --- Childsmath (McMaster math assignments): the same Microsoft MacID sign-in -----
# Its PHP session lives only as long as the browser, so each new browser signs in
# again (a few seconds: Microsoft's cookies in the profile skip the password).
# Read-only: the page only ever loads pages, and every non-GET request to
# childsmath from it is blocked, so nothing can save or submit an answer.

def _cm_block_writes(route):
    if route.request.method != "GET" and "childsmath.ca" in route.request.url:
        log("childsmath: blocked", route.request.method, route.request.url[:120])
        return route.abort()
    return route.continue_()


def _cm_page():
    page = _s.get("cmpage")
    if page is None or page.is_closed():
        page = _s["cmpage"] = _ctx().new_page()
        page.route("**/*", _cm_block_writes)
        page.on("dialog", lambda d: d.dismiss())
    return page


def _cm_signed_out(page):
    u = page.url
    return ("disconnect=1" in u or "main_login.php" in u or login.MS in u
            or urlparse(u).path in ("", "/"))


def _cm_sign_in(page):
    log("childsmath: signing in")
    page.goto(CM_FORMS + "main_login.php", wait_until="domcontentloaded", timeout=45000)
    page.locator("a:has-text('MacID Login'), #submit").filter(visible=True).first.click()
    page.wait_for_timeout(2000)
    if login.MS in page.url:
        login.microsoft(page)
    try:
        page.wait_for_url("**/childsa/forms/**", timeout=30000)
    except PlaywrightError:
        pass
    if _cm_signed_out(page):
        raise RuntimeError(f"Childsmath sign-in did not finish: ended on {page.url[:100]} "
                           f"(screenshot {login.shot(page, 'mcp-childsmath')})")


def _cm_open(url):
    """Load a Childsmath page (path under /childsa/forms/ or a full URL), signing in if needed."""
    url = url if url.startswith("http") else CM_FORMS + url.lstrip("/")
    if urlparse(url).hostname not in ("www.childsmath.ca", "childsmath.ca"):
        raise ValueError("only Childsmath URLs (www.childsmath.ca)")
    if re.search(r"logout|log_out|signout", url, re.I) or re.search(r"[?&](sfg|just_save|ff_submit)=", url):
        raise ValueError("refusing a Childsmath URL that signs out, saves or submits")
    page = _cm_page()
    for attempt in (1, 2):
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1200)  # the attempt history is filled in by script
        if not _cm_signed_out(page):
            return page
        if attempt == 2:
            raise RuntimeError(f"Childsmath sent us back to sign-in for {url}")
        _cm_sign_in(page)


# Childsmath writes math as HTML: superscripts, fractions as two-row tables, roots
# as tables. Rewrite those into plain text (x^2, (a)/(b), sqrt(x)) before reading,
# and show saved answers that sit in form fields.
_CM_TEXT_JS = r"""
() => {
  const wrap = (s) => s.length > 1 ? "(" + s + ")" : s;
  const txt = (el) => el.innerText.replace(/\s+/g, " ").trim();
  document.querySelectorAll("script, style, noscript, .dropdown, .dropdown-content, img.stokes, img.half_stokes").forEach(e => e.remove());
  // inside out: powers and indices, then roots, then fractions
  document.querySelectorAll("sup").forEach(e => e.replaceWith(document.createTextNode("^" + wrap(txt(e)))));
  document.querySelectorAll("sub").forEach(e => e.replaceWith(document.createTextNode("_" + wrap(txt(e)))));
  document.querySelectorAll("table.sq").forEach(t => {
    const r = t.querySelector("td.sq"); t.replaceWith(document.createTextNode("sqrt(" + (r ? txt(r) : txt(t).replace("√", "")) + ")"));
  });
  // innermost fractions first, so nested ones read right
  let fr;
  while ((fr = [...document.querySelectorAll("table.fr")].find(t => !t.querySelector("table.fr")))) {
    const cells = [...fr.querySelectorAll("td")];
    const num = cells[0] ? txt(cells[0]) : "", den = cells[cells.length - 1] ? txt(cells[cells.length - 1]) : "";
    fr.replaceWith(document.createTextNode(" " + wrap(num) + "/" + wrap(den) + " "));
  }
  document.querySelectorAll("select").forEach(e => {
    const v = e.value ? e.options[e.selectedIndex].text : "";
    e.replaceWith(document.createTextNode(v ? " [saved choice: " + v + "] " : " [no choice saved] "));
  });
  document.querySelectorAll("input[type=text], input:not([type]), textarea").forEach(e => {
    if (e.offsetParent === null && !e.value) return;
    e.replaceWith(document.createTextNode(e.value ? " [saved answer: " + e.value + "] " : " [blank] "));
  });
  document.querySelectorAll("input[type=submit], input[type=button], button").forEach(e => e.remove());
  const images = [...document.querySelectorAll("img")]
    .filter(i => i.naturalWidth > 60 && !/logo|account|notifications|gifs\//i.test(i.src))
    .map(i => ({alt: i.alt, src: i.src}));
  const links = [...document.querySelectorAll("a[href]")]
    .map(a => ({text: a.innerText.replace(/\s+/g, " ").trim(), href: a.href}))
    .filter(l => l.text && l.href.startsWith("http"));
  const text = document.body.innerText.replace(/[ \t ]+/g, " ").replace(/\n\s*\n+/g, "\n").trim();
  return {title: document.title, url: location.href, text, links, images};
}
"""


def _cm_read(url):
    return _cm_open(url).evaluate(_CM_TEXT_JS)


def _cm_courses():
    """The courses (and open resources) on the intro page, with their admin pages."""
    page = _cm_open("main_intro.php")
    links = page.evaluate("() => [...document.querySelectorAll('a[href*=\"student_admin.php\"]')]"
                          ".map(a => ({name: a.innerText.trim(), url: a.href}))")
    text = page.evaluate("() => document.body.innerText")
    cut = text.find("Your Courses")
    courses, resources = [], []
    for link in links:
        key = re.search(r"/forms/([^/]+)Stuff/", link["url"])
        item = {"name": link["name"], "key": key.group(1) if key else None, "url": link["url"]}
        # links listed under "Open Resources" come before "Your Courses"
        (resources if cut > 0 and text.find(link["name"]) < cut else courses).append(item)
    _s["cm_courses"] = courses + resources
    return {"courses": courses, "open_resources": resources}


def _cm_course_url(course):
    """A course by name ("1ZA3", "Math 1B03"), key ("1z", "1b") or admin URL."""
    if course.startswith("http"):
        return course
    want = course.lower().replace("math", "").replace(" ", "")
    every = _s.get("cm_courses") or _cm_courses() and _s["cm_courses"]
    for c in every:
        if want == (c["key"] or "").lower() or want in c["name"].lower().replace(" ", ""):
            return c["url"]
    raise ValueError(f"no Childsmath course matching {course!r}; have: " + ", ".join(c["name"] for c in every))


def _cm_due_date(s):
    """'11:59pm on Friday October 30' -> '2026-10-30 23:59' (the year is the one that
    puts it nearest today; Childsmath leaves it out)."""
    m = re.search(r"(\d{1,2}):(\d{2})\s*([ap]m)\s+on\s+\w+\s+([A-Z][a-z]+)\s+(\d{1,2})", s)
    if not m:
        return None
    hh, mm, ap, mon, day = m.groups()
    hh = int(hh) % 12 + (12 if ap == "pm" else 0)
    now = datetime.now(TZ)
    best = None
    for year in (now.year - 1, now.year, now.year + 1):
        try:
            d = datetime.strptime(f"{year} {mon} {day} {hh}:{mm}", "%Y %B %d %H:%M").replace(tzinfo=TZ)
        except ValueError:
            return None
        if best is None or abs(d - now) < abs(best - now):
            best = d
    return best.strftime("%Y-%m-%d %H:%M")


_CM_ITEMS_JS = r"""
() => [...document.querySelectorAll('a[href*="onlineform"]')].map(a => {
  let block = a.parentElement;  // the row the link sits in: title, due date or answers, progress
  while (block && block.innerText.trim() === a.innerText.trim()) block = block.parentElement;
  return {title: a.innerText.trim(), url: a.href, row: (block ? block.innerText : "").replace(/\s+/g, " ").trim()};
})
"""


def _cm_course(course):
    url = _cm_course_url(course)
    page = _cm_open(url)
    links = page.evaluate(_CM_ITEMS_JS)
    data = page.evaluate(_CM_TEXT_JS)
    text = data["text"]
    items = []
    for it in links:
        # in the text: "Assignment #5 (Due date: 11:59pm on Friday October 30)\n0/11"
        m = re.search(rf"^{re.escape(it['title'])}\s*\(([^)]*)\)[ \t]*(?:\n\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*$)?",
                      text, re.M)
        note = m.group(1) if m else ""
        due = re.search(r"Due date:\s*(.*)", note)
        items.append({
            "title": it["title"], "url": it["url"],
            "due": _cm_due_date(due.group(1)) if due else None,
            "due_text": due.group(1).strip() if due else None,
            "submitted": f"{m.group(2)}/{m.group(3)}" if m and m.group(2) else None,
            "closed_with_answers": "answers" in note,
        })
    open_titles = {i["title"] for i in items}
    # titles with no link (not opened yet) are in the text: list them too
    for t in re.findall(r"^((?:Assignment|Matlab Lab|Lab|Quiz|Test)\s*#\d+)\s*$", text, re.M):
        if t not in open_titles:
            items.append({"title": t, "url": None, "due": None, "not_open_yet": True})
    return {"course_url": url, "items": items, "page_text": text,
            "links": [l for l in data["links"] if "onlineform" not in l["href"]]}


def _cm_due(include_done=False):
    """Open assignments across every Childsmath course, soonest first."""
    out = []
    for c in _cm_courses()["courses"]:
        for it in _cm_course(c["url"])["items"]:
            if it.get("due"):
                done = it.get("submitted") and it["submitted"].split("/")[0] == it["submitted"].split("/")[1]
                if include_done or not done:
                    out.append({"course": c["name"], **{k: it[k] for k in ("title", "due", "submitted", "url")}})
    out.sort(key=lambda x: x["due"])
    return {"now": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), "open": out,
            "note": "submitted = problems submitted for grading / problems (Childsmath's count)"}


def _cm_assignment(course, number=None, url=None):
    if not url:
        page_items = _cm_course(course)["items"]
        n = str(number).lstrip("#").strip()
        want = [i for i in page_items if i.get("url") and re.search(rf"#\s*{re.escape(n)}\b", i["title"])] if not n.isalpha() else []
        if not want:
            want = [i for i in page_items if i.get("url") and n.lower() in i["title"].lower()]
        if not want:
            raise ValueError(f"no open item {number!r} in {course}; have: " + ", ".join(i["title"] for i in page_items if i.get("url")))
        url = want[0]["url"]
    data = _cm_read(url)
    # the instructions block repeats on every assignment: keep it short
    data["text"] = re.sub(r"Instructions:.*?(?=Topics:|Problem #1:)", "Instructions: (standard: save, up to 3 graded submissions per problem)\n",
                          data["text"], count=1, flags=re.S)
    data["links"] = [l for l in data["links"] if "symbolic" not in l["href"].lower()][:40]
    return data


def _cm_image(url):
    """An image from a Childsmath page (a graph, a diagram), fetched with the session."""
    url = url if url.startswith("http") else CHILDSMATH + "/" + url.lstrip("/")
    if urlparse(url).hostname not in ("www.childsmath.ca", "childsmath.ca"):
        raise ValueError("only Childsmath images")
    _cm_page()
    r = _ctx().request.get(url)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status} for {url}")
    kind = r.headers.get("content-type", "image/png").split(";")[0]
    if not kind.startswith("image/"):
        raise RuntimeError(f"not an image ({kind}): {url}")
    return r.body(), kind.split("/")[1].replace("jpeg", "jpg")


def _cm_marks(course=None):
    names = [course] if course else [c["name"] for c in _cm_courses()["courses"]]
    out = {}
    for name in names:
        url = re.sub(r"student_admin\.php.*$", "marks.php", _cm_course_url(name))
        text = _cm_read(url)["text"]
        marks = re.findall(r"^((?:Assignment|Matlab Lab|Lab|Quiz|Test)[^\n:]*?(?: Mark)?):\s*\n?(.+)$", text, re.M)
        out[name] = {"marks": [{"item": k.strip(), "mark": v.strip()} for k, v in marks] or None,
                     "page_text": None if marks else text}
    return out


# Brightspace builds its pages from web components, so plain innerText misses
# most of it: walk shadow roots and same-origin iframes too, and keep the links.
_TEXT_JS = r"""
() => {
  const lines = [], links = [], seen = new Set();
  const skip = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "SVG"]);
  const walk = (node) => {
    if (node.nodeType === 3) {
      const t = node.textContent.replace(/\s+/g, " ").trim();
      if (t) lines.push(t);
      return;
    }
    if (node.nodeType === 1) {
      if (skip.has(node.tagName)) return;
      const cs = getComputedStyle(node);
      if (cs.display === "none" || cs.visibility === "hidden") return;
      if (node.tagName === "A" && node.href && !seen.has(node.href) && links.length < 400) {
        seen.add(node.href);
        links.push({text: (node.innerText || node.getAttribute("aria-label") || "").trim().slice(0, 120), href: node.href});
      }
      if (node.shadowRoot) walk(node.shadowRoot);
      if (node.tagName === "IFRAME") { try { walk(node.contentDocument.body); } catch (e) {} }
    } else if (node.nodeType !== 11) return;
    for (const c of node.childNodes) walk(c);
  };
  walk(document.body);
  const text = lines.filter((l, i) => l !== lines[i - 1]).join("\n");
  return {title: document.title, url: location.href, text, links};
}
"""


def _page_text(url):
    _ensure()
    target = _url(url)
    for attempt in (1, 2):
        page = _ctx().new_page()
        try:
            page.goto(target, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass  # some pages never go quiet; read what's there
            if attempt == 1 and ("/d2l/login" in page.url or login.MS in page.url):
                _ensure(force=True)
                continue
            return page.evaluate(_TEXT_JS)
        finally:
            page.close()


def _download(path_or_url, filename=None):
    r = _get(path_or_url)
    if not r.ok:
        return {"error": f"HTTP {r.status}", "url": r.url, "body": r.text()[:1000]}
    body = r.body()
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", r.headers.get("content-disposition", ""), re.I)
    name = filename or (unquote(m.group(1)) if m else os.path.basename(urlparse(r.url).path)) or "download"
    name = re.sub(r"[^\w.\-() ]+", "_", name).strip(" .") or "download"
    os.makedirs(DOWNLOADS, exist_ok=True)
    stem, ext = os.path.splitext(name)
    dest, n = os.path.join(DOWNLOADS, name), 1
    while os.path.exists(dest):
        n += 1
        dest = os.path.join(DOWNLOADS, f"{stem} ({n}){ext}")
    with open(dest, "wb") as f:
        f.write(body)
    return {"saved_to": dest, "bytes": len(body), "content_type": r.headers.get("content-type", "")}


# --- plumbing: run on the browser thread, return text ---------------------------

def _guard(fn, args):
    for attempt in (1, 2):
        try:
            return fn(*args)
        except SystemExit as e:  # login.py / creds.py report failures this way
            raise RuntimeError(str(e)) from None
        except PlaywrightError as e:
            msg = str(e).lower()
            if attempt == 1 and ("closed" in msg or "disconnected" in msg):
                log("browser went away; restarting:", e)
                _reset()
                continue
            raise


_idle = {"timer": None}


def _arm_idle():
    """Close the browser IDLE seconds after the last tool call (cookies stay in the
    profile), so the other copy of this server can open it."""
    if _idle["timer"] is not None:
        _idle["timer"].cancel()
    t = threading.Timer(IDLE, lambda: _pool.submit(_reset))
    t.daemon = True
    t.start()
    _idle["timer"] = t


async def _run(fn, *args):
    try:
        return await asyncio.get_running_loop().run_in_executor(_pool, _guard, fn, args)
    finally:
        _arm_idle()


def _out(data, max_chars=LIMIT):
    s = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    if len(s) > max_chars:
        s = s[:max_chars] + f"\n... [truncated: {len(s):,} characters in all; raise max_chars or narrow the request]"
    return s


def _shutdown():
    try:
        _pool.submit(_reset).result(timeout=10)
    except Exception:
        pass  # interpreter already tearing down; Playwright's driver exits with us


atexit.register(_shutdown)


# --- the MCP tools ----------------------------------------------------------------

mcp = FastMCP("avenue", instructions=(
    "Read-only access to the student's own McMaster Avenue to Learn (D2L Brightspace) account. "
    "Start with avenue_courses for org unit ids; avenue_due for what's coming up; "
    "avenue_course for a course's announcements, content, grades, assignments, quizzes or "
    "discussions; avenue_api_get for anything else in the Brightspace API; avenue_read_page "
    "for pages the API doesn't cover; avenue_download for files. Sign-in is automatic. "
    "avenue_calendar for Avenue events over any date range; avenue_updates for recent "
    "announcements; avenue_grades_all for every course's grades. Mosaic (registration): "
    "mosaic_schedule for class meetings over a date range, mosaic_classes for the term's "
    "classes, mosaic_exams, mosaic_grades, mosaic_account, mosaic_student_center, "
    "mosaic_read_page. Childsmath (math assignments, same MacID): childsmath_due, "
    "childsmath_courses, childsmath_course, childsmath_assignment (questions, saved answers, "
    "attempts, marks), childsmath_image for a problem's graph, childsmath_marks, "
    "childsmath_read_page. Everything is read-only."))


@mcp.tool()
async def avenue_status() -> str:
    """Sign in to Avenue if needed; return who is signed in and the API versions
    (usable as {lp}, {le}, ... placeholders in avenue_api_get paths)."""
    return _out(await _run(_status))


@mcp.tool()
async def avenue_courses(include_inactive: bool = False) -> str:
    """The student's Avenue courses: org unit id, code, name, dates. Active ones only unless
    include_inactive is true. The id is what the other tools call org_unit_id."""
    return _out(await _run(_courses, include_inactive))


@mcp.tool()
async def avenue_due(days_ahead: int = 14, days_back: int = 0) -> str:
    """What's due across all active courses in a window around now: Avenue's
    "Work To Do" items and calendar events (assignments, quizzes, discussions...)."""
    return _out(await _run(_due, days_ahead, days_back))


@mcp.tool()
async def avenue_course(
    org_unit_id: int,
    section: Literal["announcements", "content", "grades", "final_grade", "assignments",
                     "quizzes", "discussions", "calendar", "classlist"],
    max_chars: int = LIMIT,
) -> str:
    """One part of one course. content = the full table of contents (modules, topics,
    with topic ids and urls); grades = the student's grade values; assignments = dropbox
    folders with due dates; the rest are what they say."""
    return _out(await _run(_course, org_unit_id, section), max_chars)


@mcp.tool()
async def avenue_api_get(path: str, params: Optional[dict] = None, all_pages: bool = False,
                         max_chars: int = LIMIT) -> str:
    """GET anything in the Brightspace (Valence) API as the signed-in student. path like
    "/d2l/api/le/{le}/12345/dropbox/folders/678/feedback/myFeedback/" - {lp}, {le}
    etc. become the latest versions. all_pages follows bookmarks / Next links.
    Useful paths (ou = org unit id):
      lp: /users/whoami, /enrollments/myenrollments/, /courses/{ou}
      le: /{ou}/content/toc, /{ou}/content/topics/{id}, /{ou}/content/topics/{id}/file,
          /{ou}/news/, /{ou}/grades/, /{ou}/grades/values/myGradeValues/,
          /{ou}/dropbox/folders/, /{ou}/dropbox/folders/{id}/submissions/mysubmissions/,
          /{ou}/dropbox/folders/{id}/feedback/user/{userId}  (userId = whoami Identifier),
          /{ou}/quizzes/, /{ou}/quizzes/{id}/attempts/, /{ou}/discussions/forums/,
          /{ou}/discussions/forums/{f}/topics/, /{ou}/discussions/forums/{f}/topics/{t}/posts/,
          /calendar/events/myEvents/ (startDateTime, endDateTime, orgUnitIdsCSV),
          /content/myItems/due/, /{ou}/classlist/
    Non-JSON responses come back as text; use avenue_download for files."""
    return _out(await _run(_fetch, path, params, all_pages), max_chars)


@mcp.tool()
async def avenue_read_page(url: str, max_chars: int = LIMIT) -> str:
    """Load any Avenue page (path or full URL) in the signed-in browser and return its
    title, text (including Brightspace's shadow DOM and same-origin iframes) and links.
    For things the API doesn't expose. Logout URLs are refused."""
    return _out(await _run(_page_text, url), max_chars)


@mcp.tool()
async def avenue_download(path_or_url: str, filename: Optional[str] = None) -> str:
    """Download a file from Avenue (e.g. /d2l/api/le/{le}/{ou}/content/topics/{id}/file)
    into the downloads/ folder next to this script; returns where it was saved."""
    return _out(await _run(_download, path_or_url, filename))


@mcp.tool()
async def avenue_calendar(start_date: Optional[str] = None, end_date: Optional[str] = None,
                          course_ids: Optional[list[int]] = None, include_description: bool = False,
                          max_chars: int = LIMIT) -> str:
    """Avenue calendar events (assignment and quiz due dates, tests, course events)
    for any date range, across all active courses or just course_ids (org unit ids).
    Dates: "YYYY-MM-DD", "today", or "+N" / "-N" days from today; default today to +14.
    Times are Toronto local. Long ranges are fetched in month-long windows."""
    return _out(await _run(_calendar, start_date, end_date, course_ids, include_description), max_chars)


@mcp.tool()
async def avenue_updates(days: int = 7, max_chars: int = LIMIT) -> str:
    """Announcements posted in the last N days across all active courses, newest first."""
    return _out(await _run(_updates, days), max_chars)


@mcp.tool()
async def avenue_grades_all(max_chars: int = LIMIT) -> str:
    """Every active course's released grade items and final grade, in one call."""
    return _out(await _run(_grades_all), max_chars)


@mcp.tool()
async def mosaic_classes(term: Optional[str] = None, max_chars: int = LIMIT) -> str:
    """The student's enrolled classes for a term from Mosaic: course, status, section,
    lecture/tutorial/lab, days and times, room, instructor, start/end dates.
    term like "2026 Fall" or "Winter" (default: the current term)."""
    return _out(await _run(_mosaic_classes, term), max_chars)


@mcp.tool()
async def mosaic_schedule(start_date: Optional[str] = None, end_date: Optional[str] = None,
                          term: Optional[str] = None, max_chars: int = LIMIT) -> str:
    """Every class meeting on each date in a range (date, start, end, course,
    lecture/tutorial, room, instructor), from Mosaic. Dates: "YYYY-MM-DD", "today",
    "+N"/"-N" days; default today to +7. Covers every term unless one is named.
    Holidays and reading week are NOT removed - check before relying on a date."""
    return _out(await _run(_mosaic_schedule, start_date, end_date, term), max_chars)


@mcp.tool()
async def mosaic_grades(term: Optional[str] = None, max_chars: int = LIMIT) -> str:
    """Official grades from Mosaic for a term ("2026 Fall"; default the current term)."""
    return _out(await _run(_mosaic_grades, term), max_chars)


@mcp.tool()
async def mosaic_exams(event: Optional[str] = None, max_chars: int = LIMIT) -> str:
    """Mosaic's exam schedule. With no event: the exam events listed (e.g. "December
    2026 Final Exams"). With an event name: that event's exams (dates, times, rooms),
    once McMaster has posted them."""
    return _out(await _run(_mosaic_exams, event), max_chars)


@mcp.tool()
async def mosaic_account(year: Optional[str] = None, max_chars: int = LIMIT) -> str:
    """Mosaic account statement for an academic year (e.g. "2026" for 2026 Fall - 2027
    Spring; default the latest): tuition and fees, payments, aid, what's owing and when."""
    return _out(await _run(_mosaic_account, year), max_chars)


@mcp.tool()
async def mosaic_student_center(max_chars: int = LIMIT) -> str:
    """Mosaic's Student Center as text: this week's schedule, holds, to-do items,
    enrolment dates, advisor and the links to everything else."""
    return _out(await _run(_mosaic_page_text, STUDENT_CENTER), max_chars)


@mcp.tool()
async def mosaic_read_page(url_or_component: str, max_chars: int = LIMIT) -> str:
    """Load any Mosaic page (a full mosaic.mcmaster.ca URL, or a component like
    "SA_LEARNER_SERVICES.SSS_STUDENT_CENTER.GBL") and return its text and links.
    Enrolment (add/drop/swap/edit/cart) and payment pages are refused."""
    return _out(await _run(_mosaic_page_text, url_or_component), max_chars)


@mcp.tool()
async def childsmath_courses() -> str:
    """The student's Childsmath courses (McMaster's online math assignments, e.g. Math 1ZA3 and
    1B03) and its open resources, with each one's key and admin page URL."""
    return _out(await _run(_cm_courses))


@mcp.tool()
async def childsmath_due(include_done: bool = False) -> str:
    """Open Childsmath assignments and labs across every course, soonest due first,
    with how many problems have been submitted for grading (e.g. 0/11)."""
    return _out(await _run(_cm_due, include_done))


@mcp.tool()
async def childsmath_course(course: str, max_chars: int = LIMIT) -> str:
    """One Childsmath course page: announcements, every assignment / Matlab lab with
    due date and progress, which are closed (answers posted), and the course links
    (marks, test rooms, course info). course: "1ZA3", "1B03", "1z", "1b" or the URL."""
    return _out(await _run(_cm_course, course), max_chars)


@mcp.tool()
async def childsmath_assignment(course: str, number: str, max_chars: int = LIMIT) -> str:
    """One Childsmath assignment or lab as text: every problem (math written as x^2,
    (a)/(b), sqrt(x)), the student's saved answers and attempts, marks, and the correct
    answers once the assignment has closed. number: "5", "#5", or "Matlab Lab #2".
    Read-only: nothing is saved or submitted. Graphs and diagrams are listed under
    "images": look at one with childsmath_image."""
    return _out(await _run(_cm_assignment, course, number), max_chars)


@mcp.tool()
async def childsmath_image(url: str) -> Image:
    """Show an image from a Childsmath problem (graphs, diagrams, scantron samples):
    pass a src from the "images" list childsmath_assignment returns."""
    body, fmt = await _run(_cm_image, url)
    return Image(data=body, format=fmt)


@mcp.tool()
async def childsmath_marks(course: Optional[str] = None, max_chars: int = LIMIT) -> str:
    """Childsmath marks pages: each assignment's and test's mark, for one course or all."""
    return _out(await _run(_cm_marks, course), max_chars)


@mcp.tool()
async def childsmath_read_page(url: str, max_chars: int = LIMIT) -> str:
    """Load any Childsmath page (a full www.childsmath.ca URL or a path under
    /childsa/forms/, e.g. "1zStuff/announce.php?comp=16") and return its text (math as
    plain text), links and images. Read-only: saving and submitting are blocked."""
    return _out(await _run(_cm_read, url), max_chars)


if __name__ == "__main__":
    if "--check" in sys.argv or "--check-mosaic" in sys.argv or "--check-childsmath" in sys.argv:
        def check():
            st = _status()
            who = st["signed_in_as"]
            print("signed in as", who.get("FirstName"), who.get("LastName"), f"({who.get('UniqueName')})")
            print("api versions: lp", st["api_versions"].get("lp"), "le", st["api_versions"].get("le"))
            for c in _courses():
                print(f"  {c['id']:<8} {c['code'] or '':<28} {c['name']}")
            due = _due(14)
            for key in ("work_to_do", "calendar"):
                d = due[key]
                n = len(d.get("Objects", d.get("Items", []))) if isinstance(d, dict) else "?"
                print(f"{key}: {d['error'] if isinstance(d, dict) and 'error' in d else str(n) + ' items'}")
        if "--check-mosaic" in sys.argv:
            def check():  # noqa: F811 - Mosaic instead
                for c in _mosaic_classes()["classes"]:
                    print(f"  {c['course'][:40]:<40} {c['component']:<9} {c['days_times']:<26} {c['room']}")
                week = _mosaic_schedule("today", "+6")
                print(f"meetings in the next 7 days: {week['count']}")
                for m in week["meetings"][:12]:
                    print(f"  {m['date']} {m['weekday']} {m['start']}-{m['end']} {m['course'][:30]:<30} {m['component']} {m['room']}")
                print("exam events:", _mosaic_exams()["events"])
        if "--check-childsmath" in sys.argv:
            def check():  # noqa: F811 - Childsmath instead
                print(_cm_courses())
                for d in _cm_due(include_done=True)["open"]:
                    print(f"  {d['due']}  {d['course'][:22]:<22} {d['title']:<16} {d['submitted']}")
                print(json.dumps(_cm_marks(), indent=1)[:1500])
        try:
            _pool.submit(_guard, check, ()).result()
        except Exception as e:
            sys.exit(f"check failed: {e}")
    else:
        mcp.run()
