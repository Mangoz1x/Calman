# How this was built

This started as one student's fix for his own problem and was built in conversation with Claude over a few sessions in fall 2026. This page is the short version of those conversations: what was tried, what was decided and why. Personal details, course-specific notes and anything account-related have been left out.

## The problem

Five courses, each using Avenue differently. Due dates lived in three places (Avenue's calendar, dropbox folders that the calendar doesn't show, and Childsmath for math). Room changes, moved deadlines and midterm times arrived as announcements. Staying on top of it meant checking every course by hand.

## Step 1: a sign-in script

The first piece was `login.py`: a Playwright script that signs in to Avenue the way a person does, including Microsoft's sign-in pages and the 6-digit code. `creds.py` reads the MacID password and authenticator key from the macOS Keychain and generates the code (standard TOTP), so nothing sensitive sits in a file.

Lessons from this stage, all still visible in the code:

- Microsoft's sign-in page redraws just after it loads and wipes anything typed too early, so fields are filled only after the page settles and then checked.
- The sign-in pages appear in different orders, so the script loops and handles whichever page is showing.
- A code with only a few seconds left can expire on the way, so it waits for a fresh one.
- Mosaic signs in on its own form, not through Microsoft, and its pages never go quiet on the network.

## Step 2: giving Claude access

The question was how Claude could use that sign-in when the password lives on the Mac. Three options were considered:

1. A daily snapshot of due dates saved somewhere Claude can read. Simple, but always stale.
2. Signing in by hand in Claude's browser whenever needed. Works, but it's manual every time.
3. A small local program that Claude's app plugs in as tools (an MCP server). Claude calls a tool, the program signs in on the Mac and returns the data.

Option 3 won: the data is always fresh, the credentials never leave the Mac, and any MCP client can use it. That became `mcp/avenue_mcp.py`.

## Step 3: read-only on purpose

The server was built so it cannot change anything:

- Avenue tools are page loads and GET requests; sign-out links are refused and it stays on Avenue's own sites.
- Mosaic was added next (timetable, exams, grades, account). Enrolment, cart and payment pages are refused by pattern.
- Childsmath was added last. Its page blocks every non-GET request, so nothing can be saved or submitted even by accident.

## Step 4: the calendar sync

With live data available, Claude took over a daily calendar job. Things learned while writing its prompt (now `prompts/daily-calendar-sync.md`):

- Avenue's "Work To Do" list is unreliable; the calendar plus each course's dropbox folders is the real source.
- Avenue returns due dates in UTC, so 11:59 PM deadlines show up as the next day unless converted.
- Mosaic's timetable doesn't know about holidays or reading week.
- Every synced event carries a `sync-key` line, which is how the job avoids duplicates and never touches events the student made himself.
- A new chat can start before the Mac's tools are announced, so the prompt tells Claude to look again for a few minutes before concluding they're missing.

It paid off on the first run: it caught a Childsmath assignment whose due date had moved three days, filled in a midterm room that had only been posted as an announcement, and added two deadlines that were missing.

## Practical details

- The server keeps its own browser profile (`mcp/.profile-mcp/`) so it never fights with `login.py` over Chromium's lock.
- The Claude app can run more than one copy of the server; a copy closes its browser after three idle minutes and the other waits for it.
- The MCP library is pinned below version 2, which renamed the API this code uses.
- A failed sign-in saves a screenshot in `.debug/`, which is usually enough to see what went wrong.

## What this repo adds

The original lived in one person's folder with hand-run commands. This repo adds the guided `setup.command`, so someone else can get from a download to a working setup without typing commands.
