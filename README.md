# Calman

Calman (calendar manager) lets an AI assistant like Claude read your McMaster accounts for you: **Avenue to Learn**, **Mosaic** and **Childsmath**. Ask it what's due, what changed, or what your grades are, and have it keep your Google Calendar up to date with every class, deadline and test.

It is **read-only**. It can look things up; it cannot submit, post, enrol or pay.

> Unofficial. Not made or endorsed by McMaster University. It signs in as you and only reads what you can already see.

## What you can ask once it's set up

- "What's due on Avenue and Childsmath this week?"
- "Did any of my profs post an announcement that changes a due date or a room?"
- "Put my classes, deadlines and tests for the next two weeks on my Google Calendar."
- "What are my grades so far in each course?"

## Setup (about 10 minutes)

You need a **Mac**, the **Claude desktop app** ([claude.ai/download](https://claude.ai/download)) and your MacID.

1. Download this folder (green **Code** button > **Download ZIP**, then unzip) and put it somewhere it can stay, like Documents.
2. Double-click **`setup.command`**.
   If macOS says it can't be opened, right-click it, choose **Open**, then **Open** again.
3. Follow the prompts.

The setup walks you through six steps and checks each one before moving on:

| Step | What it does |
|---|---|
| 1 | Checks you're on a Mac with a new enough Python (offers to install one if not) |
| 2 | Makes a private Python environment in this folder |
| 3 | Installs the libraries and a private copy of Chromium |
| 4 | Saves your MacID, password and authenticator key in the macOS Keychain |
| 5 | Signs in to Avenue to prove it works, and prints your courses |
| 6 | Adds the tools to the Claude app's config (keeps a backup of the old one) |

If anything fails (Wi-Fi drops, a typo in your password, the Claude app isn't installed yet) it tells you what happened in plain words, retries what can be retried, and stops without leaving anything half-done. **Run it again any time**: it skips what's finished and continues from where it stopped. Details of every run are in `setup.log`.

Then quit the Claude app (Cmd+Q), open it again, and ask "What's due on Avenue this week?"

### The authenticator step

Microsoft asks for a 6-digit code when you sign in. So that Claude can sign in without you, this tool generates those codes itself, which means it needs the secret key behind them. Setup shows you where to get it (you add a second "authenticator app" to your McMaster account; your phone keeps working).

Be aware of the trade-off: with your password and that key both in your Mac's Keychain, anyone who can unlock your Mac can sign in as you. Keep your Mac locked with a password.

## Keeping your Google Calendar up to date

1. In the Claude app, turn on the **Google Calendar** connector.
2. Open [`prompts/daily-calendar-sync.md`](prompts/daily-calendar-sync.md), fill in the few blanks at the top, and paste it into a chat.
3. Ask Claude to run it now, then to run it every morning as a scheduled task.

Each run reads Avenue, Mosaic and Childsmath, adds what's new, moves what changed and marks what you've finished. It tags every event it makes, so it never creates duplicates and never touches events you made yourself.

The daily run needs your Mac on and the Claude app open.

## How it works

```
Claude app  <-->  mcp/avenue_mcp.py (on your Mac)  <-->  Avenue / Mosaic / Childsmath
                         |
                  login.py + creds.py  -->  macOS Keychain
```

- `mcp/avenue_mcp.py` is a small program the Claude app starts by itself (an MCP server). It gives Claude a set of tools, listed below.
- When a tool is called it opens a hidden Chromium, signs in the way you would (MacID, password, 6-digit code), and reads the page or Avenue's own data feed.
- Your password and key stay in the Keychain. No tool ever returns them, and they are only typed into McMaster's and Microsoft's sign-in pages.
- The session is kept in `mcp/.profile-mcp/` so it doesn't sign in from scratch every time.

### Tools

| Tool | What it reads |
|---|---|
| `avenue_status`, `avenue_courses` | Who's signed in; your courses |
| `avenue_due`, `avenue_calendar` | What's due; Avenue's calendar over any dates |
| `avenue_updates` | Announcements from the last N days, all courses |
| `avenue_course` | One course: announcements, content, grades, assignments, quizzes, discussions, calendar |
| `avenue_grades_all` | Every course's grade items and final grade |
| `avenue_read_page`, `avenue_api_get`, `avenue_download` | Any Avenue page, any read in Avenue's API, any file |
| `mosaic_classes`, `mosaic_schedule` | Your timetable: sections, times, rooms; every class meeting by date |
| `mosaic_exams`, `mosaic_grades` | Exam schedule; official grades |
| `mosaic_account`, `mosaic_student_center`, `mosaic_read_page` | Fees and balance; holds and to-dos; other Mosaic pages (enrolment and payment pages are refused) |
| `childsmath_due`, `childsmath_courses`, `childsmath_course` | Open assignments and labs with progress; course pages and announcements |
| `childsmath_assignment`, `childsmath_image`, `childsmath_marks`, `childsmath_read_page` | An assignment's questions and your attempts; graphs; marks; other pages |

### What keeps it read-only

- Avenue: page loads and GET requests only; sign-out links are refused; it won't leave Avenue's own sites.
- Mosaic: enrolment, cart and payment pages are refused outright.
- Childsmath: every request that would save or submit an answer is blocked before it leaves your Mac.

## Outlook

This repo does not read Outlook. For McMaster email, use Claude's own Microsoft 365 connector, or let Claude open outlook.office.com in its browser where you're signed in.

## Troubleshooting

| Problem | What to do |
|---|---|
| Sign-in fails | Run `setup.command` again and pick "Re-enter my password" or "Set up the authenticator key again". A screenshot of where it stopped is saved in `.debug/`. |
| Claude doesn't show the tools | Quit the Claude app fully (Cmd+Q) and reopen it. In a chat that runs in the cloud, give it a minute after the app opens. |
| "browser profile is in use" | Two chats are using it at once. Wait a few minutes and ask again. |
| You moved the folder | Run `setup.command` again; it rebuilds what the move broke and fixes Claude's config. |
| You changed your MacID password | In Terminal, from this folder, run `./setup.command --redo-credentials`. |

## Removing it

1. Claude app > Settings > Developer > Edit Config: delete the `"avenue"` entry.
2. In Terminal: `security delete-generic-password -s mcmaster-macid` and `security delete-generic-password -s mcmaster-totp`.
3. Remove the extra authenticator at [mysignins.microsoft.com/security-info](https://mysignins.microsoft.com/security-info).
4. Delete this folder.

## Limits

- Mac only for now (it relies on the macOS Keychain).
- Your Mac has to be on, with the Claude app open, for Claude to reach it.
- Opening a content page can mark it "viewed" in Avenue, same as in a browser.
- Not covered: tools launched from Avenue that live elsewhere (Crowdmark, publisher sites, lecture video hosts).
- `mosaic_schedule` builds dates from your weekly timetable: holidays and reading week are not removed (the calendar prompt handles that).
- If McMaster changes its sign-in pages, sign-in can break until this is updated.

How this was built, and why it's shaped the way it is: [`docs/how-it-was-built.md`](docs/how-it-was-built.md).
