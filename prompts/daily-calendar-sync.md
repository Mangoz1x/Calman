# Daily school calendar sync

Fill in the three blanks, paste everything below the line into a Claude chat, and ask Claude to run it now and then every morning as a scheduled task.

- **Calendar name:** `<the Google Calendar to use, e.g. "School">`
- **Time zone:** `America/Toronto`
- **Term dates and breaks:** `<first and last day of classes, reading week, any no-class days, exam period>`

---

Bring my Google Calendar "<CALENDAR NAME>" up to date from Avenue, Mosaic and Childsmath. Work on your own; nobody is watching.

STARTUP CHECK
- The live sources are the "avenue" MCP tools on my computer (names start with avenue_, mosaic_, childsmath_). They can take a minute to appear in a new chat: search for them, and retry a few times over about three minutes before deciding they are unavailable.
- Confirm with avenue_status. It signs in by itself. Never ask me for credentials.
- If the tools really are unavailable, change nothing and tell me my computer or the Claude app is off.

CALENDAR
- Touch ONLY the calendar named above (<TIME ZONE>). Never add attendees or send notifications.
- Window: classes from today through today+14 days; deadlines and tests from today through today+21 days.

SOURCES (all read-only)
1. Classes: mosaic_schedule(start_date "today", end_date "+14"). It does NOT remove holidays, so skip the no-class dates listed here: <TERM DATES AND BREAKS>. Also skip any class an announcement cancels.
2. Avenue deadlines: avenue_calendar(start_date "today", end_date "+21", include_description true), AND avenue_course(<id>, "assignments") and avenue_course(<id>, "quizzes") for each of my courses (avenue_courses lists the ids), because Avenue's calendar misses some dropboxes. Ignore Avenue's "Work To Do" list; it is unreliable. Due dates come back in UTC: convert them to my time zone.
3. Announcements: avenue_updates(days=7) for new test times and rooms, moved due dates, cancellations and review sessions.
4. Childsmath (if I have math courses there): childsmath_due() for assignments and labs with progress, and childsmath_course(<course>) for announcements and test information.

EVENT FORMATS
- Every event you create or update ends its description with a line "sync-key: <key>". Keys: class-<COURSE>-<LEC|TUT|LAB>-<YYYY-MM-DD>-<HHMM>; due-avenue-dropbox-<folderId>; due-avenue-quiz-<quizId>; due-childsmath-<course>-assign<N>; test-<course>-<name>.
- Classes: timed event, title "<COURSE> — Lecture" (or Tutorial, Lab), location = room, description = section and instructor, source and sync date, then the sync-key. Individual events, not a repeating series.
- Deadlines: all-day event on the local due date, title "DUE <time>: <COURSE> <item>", shown as free, one reminder 12 hours before, description with the due time, my progress if known, a link, the source, the sync date and the sync-key.
- Tests: timed event, title "<COURSE> — <TEST NAME> (<room>)", reminders 1 week, 1 day and 90 minutes before. If the time or room isn't known yet, add "[TENTATIVE]" to the title and remove it once confirmed.

RECONCILE (never create duplicates)
1. List every event on the calendar for the whole window.
2. For each source item, find its event by sync-key. If none has the key, look for an event for the same course, item and date and update that one (adding the key) instead of creating another. Otherwise create it.
3. If a source changed a date, time, room or title, update the event and note "(moved from <old>)" in the description.
4. If an item is done (submitted on Avenue, or all problems submitted on Childsmath), keep the event and put "✅ " in front of the title.
5. Delete a class event only if it has a class sync-key and falls on a no-class date or was cancelled. If two events share a sync-key, keep one.
6. Never change or delete an event that has no sync-key unless step 2 matched it.

REPORT
Finish with a short summary: what was added, what moved, what's due in the next 7 days and anything still marked tentative.
