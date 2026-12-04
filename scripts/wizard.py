#!/usr/bin/env python3
"""Guided setup, for macOS and Windows. Run it through setup.command (Mac) or
setup.bat (Windows) by double-clicking, not directly.

Safe to run as many times as you like: every step first checks whether it is
already done, so a second run picks up where the last one stopped.

  --yes                 don't ask questions; use what is already there, stop
                        with a clear message if something needs you
  --skip-claude-config  don't touch Claude's config (desktop app or Claude Code)
  --redo-credentials    ask for the MacID, password and authenticator again
"""
import datetime
import getpass
import glob
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import webbrowser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import creds  # noqa: E402 - standard library only, so it runs before .venv exists

WINDOWS = creds.WINDOWS
HOME = os.path.expanduser("~")
VENV = os.path.join(ROOT, ".venv")
VPY = os.path.join(VENV, "Scripts", "python.exe") if WINDOWS else os.path.join(VENV, "bin", "python")
SERVER = os.path.join(ROOT, "mcp", "avenue_mcp.py")
LOG = os.path.join(ROOT, "setup.log")
SETUP = "setup.bat" if WINDOWS else "setup.command"
ENTER = "Enter" if WINDOWS else "Return"
QUIT = ("right-click its icon in the system tray, near the clock, and choose Quit; closing the window isn't enough"
        if WINDOWS else "Cmd+Q")
KEY_PASSWORD, KEY_TOTP = creds.KEY_PASSWORD, creds.KEY_TOTP
YES = "--yes" in sys.argv
TOTAL = 6


class Stop(Exception):
    """A problem the person has to deal with. The message says what to do."""


# --- talking to the person ----------------------------------------------------

def log(*a):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(datetime.datetime.now().isoformat(timespec="seconds") + " " + " ".join(str(x) for x in a) + "\n")
    except OSError:
        pass


def say(text=""):
    print(text, flush=True)


def step(n, title):
    say(f"\n[{n}/{TOTAL}] {title}")
    log("step", n, title)


def ok(text):
    say(f"    done: {text}")


def ask(question, default=True):
    if YES:
        return default
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        a = input(f"    {question} {hint} ").strip().lower()
        if not a:
            return default
        if a in ("y", "yes"):
            return True
        if a in ("n", "no"):
            return False
        say("    Please type y or n.")


def choose(question, options):
    """options: [(key, label)]. Returns the key."""
    if YES:
        return options[-1][0]
    say(f"    {question}")
    for i, (_, label) in enumerate(options, 1):
        say(f"      {i}. {label}")
    while True:
        a = input("    Number: ").strip()
        if a.isdigit() and 1 <= int(a) <= len(options):
            return options[int(a) - 1][0]
        say(f"    Please type a number from 1 to {len(options)}.")


def run(args, timeout=900, quiet=True):
    """Run a command; returns (exit code, combined output). Never raises."""
    log("run", " ".join(args))
    try:
        p = subprocess.run(args, cwd=ROOT, capture_output=quiet, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        out = ((p.stdout or "") + (p.stderr or "")) if quiet else ""
        log("exit", p.returncode, out[-1500:])
        return p.returncode, out
    except subprocess.TimeoutExpired:
        log("timeout")
        return 124, f"timed out after {timeout} seconds"
    except OSError as e:
        log("oserror", e)
        return 127, str(e)


def retry(label, args, attempts=3, timeout=900, explain=None):
    """Run a command up to `attempts` times with a growing pause in between."""
    out = ""
    for n in range(1, attempts + 1):
        code, out = run(args, timeout=timeout)
        if code == 0:
            return out
        tail = "\n".join(("      " + line) for line in out.strip().splitlines()[-4:])
        if n < attempts:
            wait = 5 * n
            say(f"    {label} didn't finish (attempt {n} of {attempts}). Trying again in {wait} seconds...")
            time.sleep(wait)
        else:
            why = explain(out) if explain else None
            raise Stop(f"{label} failed {attempts} times.\n{tail}\n\n    "
                       + (why or "Check your internet connection, then run setup again. "
                                 "It will continue from this step."))
    return out


def network_hint(out):
    low = out.lower()
    if any(w in low for w in ("could not resolve", "connection", "timed out", "network", "ssl", "temporary failure")):
        return ("This looks like a network problem. Check that you're online (campus Wi-Fi sometimes "
                "blocks downloads; try a hotspot), then run setup again.")
    if "no space left" in low:
        return "The disk is full. Free up about 1 GB, then run setup again."
    if "permission denied" in low:
        return ("The computer refused to write a file. Move this folder somewhere you own (for example "
                "Documents), then run setup again.")
    return None


# --- the steps ----------------------------------------------------------------

def sandboxed():
    """True for the Microsoft Store's Python. Windows gives it a private copy of
    AppData: what it writes to Claude's config lands in that copy, where Claude never
    looks, and reading it back from here shows the copy, so it looks like it worked."""
    if not WINDOWS:
        return False
    if "WindowsApps" in sys.executable + sys.base_prefix:
        return True
    probe = os.path.join(os.environ.get("LOCALAPPDATA", ""), f"calman-probe-{os.getpid()}")
    try:
        os.mkdir(probe)
        real = os.path.realpath(probe)  # where it really went
        os.rmdir(probe)
    except OSError:
        return False
    return "\\packages\\" in real.lower()


def check_computer():
    step(1, "Checking this computer")
    if platform.system() not in ("Darwin", "Windows"):
        raise Stop("This works on macOS and Windows only: it keeps your password in the macOS Keychain\n"
                   "    or Windows Credential Manager. Nothing was changed.")
    v = sys.version_info
    if v < (3, 10):
        raise Stop(f"Python {v.major}.{v.minor} is too old (3.10 or newer is needed). "
                   f"Start setup with {SETUP}, which finds the right one.")
    if sandboxed():
        raise Stop("This Python came from the Microsoft Store. Windows keeps it in a sandbox, so it can't\n"
                   "    change the Claude app's settings. Install Python from https://www.python.org/downloads/\n"
                   f"    (tick \"Add python.exe to PATH\"), then run {SETUP} again. Nothing was changed.")
    if not os.path.exists(SERVER):
        raise Stop("mcp/avenue_mcp.py is missing. Download the whole folder again and run setup from inside it.")
    ok(f"{'Windows' if WINDOWS else 'macOS'}, Python {v.major}.{v.minor}")


def venv_works():
    if not os.path.exists(VPY):
        return False
    try:  # one made by the Microsoft Store's Python is sandboxed too: rebuild it
        with open(os.path.join(VENV, "pyvenv.cfg"), encoding="utf-8", errors="replace") as f:
            if "WindowsApps" in f.read():
                return False
    except OSError:
        return False
    return run([VPY, "-c", "import sys"], timeout=60)[0] == 0


def make_venv():
    step(2, "Making a private Python environment (.venv)")
    if venv_works():
        ok("already there")
        return
    if os.path.exists(VENV):
        say("    The existing .venv can't be used (it was moved, or made by a different Python). Rebuilding it.")
        shutil.rmtree(VENV, ignore_errors=True)
    code, out = run([sys.executable, "-m", "venv", VENV], timeout=300)
    if code or not venv_works():
        shutil.rmtree(VENV, ignore_errors=True)
        raise Stop("Couldn't create .venv.\n      " + out.strip()[-300:] + "\n\n    "
                   + (network_hint(out) or "Run setup again. If it keeps failing, install Python from "
                                           "https://www.python.org/downloads/ and try once more."))
    ok("created")


def deps_installed():
    return run([VPY, "-c", "import playwright, mcp.server.fastmcp"], timeout=120)[0] == 0


def install_deps():
    step(3, "Installing what it needs (Playwright, the MCP library, a private Chromium)")
    if deps_installed():
        ok("libraries already installed")
    else:
        say("    Downloading libraries. About a minute.")
        run([VPY, "-m", "pip", "install", "--quiet", "--upgrade", "pip"], timeout=300)
        retry("Installing the libraries",
              [VPY, "-m", "pip", "install", "--quiet", "-r", os.path.join(ROOT, "requirements.txt")],
              explain=network_hint)
        if not deps_installed():
            raise Stop("The libraries installed but won't load. Delete the .venv folder and run setup again.")
        ok("libraries installed")
    say("    Checking the browser it drives (about 150 MB the first time)...")
    retry("Downloading Chromium", [VPY, "-m", "playwright", "install", "chromium"],
          timeout=1500, explain=network_hint)
    ok("Chromium ready")


def store_secret(service, account, what):
    """Ask for a secret and put it in the password store. Never logged."""
    say(f"    Type or paste {what}, press {ENTER}, then once more to confirm (nothing shows as you type).")
    if WINDOWS:
        first = getpass.getpass("    : ").strip()
        if not first or first != getpass.getpass("    Again: ").strip():
            return False
        try:
            creds.save(service, account, first)
        except OSError as e:
            log("store failed", service, e)
            return False
        return creds.has(service)
    # macOS's own `security` tool asks, so the value goes straight from the
    # keyboard into the Keychain and this script never sees it
    creds.delete(service)
    run(["security", "add-generic-password", "-a", account, "-s", service, "-U", "-w"], timeout=600, quiet=False)
    return creds.has(service)


def ask_password(account):
    for _ in range(5):
        if store_secret(KEY_PASSWORD, account, "your MacID password"):
            return
        say("    That wasn't saved (the two entries have to match). Let's try again.")
    raise Stop(f"Couldn't save the password to {creds.STORE}. "
               + ("" if WINDOWS else "Open Keychain Access, make sure the 'login' keychain is unlocked, then ")
               + ("R" if WINDOWS else "r") + "un setup again.")


def totp_code():
    code, out = run([VPY, os.path.join(ROOT, "creds.py"), "code"], timeout=60)
    last = out.strip().splitlines()[-1].strip() if out.strip() else ""
    return last if code == 0 and re.fullmatch(r"\d{6}", last) else None


def ask_totp(account):
    say("""
    Microsoft asks for a 6-digit code when you sign in. This tool makes those
    codes itself, so it needs the "secret key" behind them. To get it:

      1. Open https://mysignins.microsoft.com/security-info and sign in.
      2. Add sign-in method > Authenticator app.
      3. Click "I want to use a different authenticator app", then Next.
      4. Under the QR code click "Can't scan image?" and copy the Secret key.
         Leave that page open.

    This adds a sign-in method; your phone's authenticator keeps working.""")
    if ask("Open that page in your browser now?", True):
        webbrowser.open("https://mysignins.microsoft.com/security-info")
    for _ in range(5):
        say("")
        if not store_secret(KEY_TOTP, account, "the Secret key"):
            say("    That wasn't saved (the two entries have to match). Let's try again.")
            continue
        code = totp_code()
        if not code:
            say("    That doesn't work as a secret key. It is 16 or more letters and digits 2-7,\n"
                "    like 'abcd efgh ijkl mnop'. Copy it again from the Microsoft page.")
            continue
        say(f"\n    Back on the Microsoft page, click Next and enter this code:  {code}")
        say("    (It changes every 30 seconds. If Microsoft rejects it, answer n for a new one.)")
        while not ask("Did Microsoft accept the code?", True):
            say(f"    New code:  {totp_code()}")
        return
    raise Stop("Couldn't set up the authenticator key. Run setup again to retry; your password is saved.")


def credentials():
    step(4, f"Your MacID sign-in (saved in {creds.STORE}, nowhere else)")
    redo = "--redo-credentials" in sys.argv
    have_pw, have_totp = creds.has(KEY_PASSWORD), creds.has(KEY_TOTP)
    if have_pw and have_totp and not redo:
        ok(f"already saved for {creds.saved_account()}")
        return
    if YES:
        raise Stop(f"Your MacID isn't in {creds.STORE} yet. Run setup again without --yes so it can ask you.")
    say(f"    Your password and authenticator key are stored in {creds.STORE} and are only\n"
        "    ever sent to McMaster's and Microsoft's own sign-in pages.")
    account = None if redo else creds.saved_account()
    while not account:
        a = input("    Your McMaster email (macid@mcmaster.ca): ").strip().lower()
        if re.fullmatch(r"[a-z0-9._-]+@mcmaster\.ca", a):
            account = a
        elif re.fullmatch(r"[a-z0-9._-]+", a):
            account = a + "@mcmaster.ca"
            say(f"    Using {account}")
        else:
            say("    That should look like macid@mcmaster.ca. Try again.")
    if redo or not have_pw:
        ask_password(account)
        ok("password saved")
    if redo or not have_totp:
        ask_totp(account)
        ok("authenticator key saved")


def newest_screenshot():
    d = os.path.join(ROOT, ".debug")
    try:
        files = [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".png")]
        return max(files, key=os.path.getmtime) if files else None
    except OSError:
        return None


def test_signin():
    step(5, "Signing in to Avenue to check it works (up to a minute)")
    attempt = 0
    while True:
        attempt += 1
        code, out = run([VPY, SERVER, "--check"], timeout=300)
        if code == 0 and "signed in as" in out:
            for line in out.splitlines():
                if line.startswith("signed in as") or re.match(r"\s+\d+\s", line):
                    say("    " + line.strip())
            ok("Avenue sign-in works")
            return
        lines = [l for l in out.strip().splitlines() if l.strip() and not l.startswith("[avenue]")]
        reason = lines[-1] if lines else "no output"
        say(f"    Sign-in didn't work: {reason[:300]}")
        low = out.lower()
        if "in use by another copy" in low or "profile" in low and "lock" in low:
            say("    Another copy is using the browser profile (is the Claude app open and using Avenue?).")
        shot = newest_screenshot()
        if shot:
            say(f"    A screenshot of where it stopped: {shot}")
        if attempt < 2 and "password" not in low and "code" not in low:
            say("    Trying once more in 10 seconds (McMaster's sign-in is sometimes slow)...")
            time.sleep(10)
            continue
        if YES:
            raise Stop("Sign-in failed. Run setup again without --yes to fix your password or authenticator key.")
        pick = choose("What would you like to do?", [
            ("retry", "Try again"),
            ("password", "Re-enter my password"),
            ("totp", "Set up the authenticator key again"),
            ("show", "Watch it sign in, in a visible browser window"),
            ("quit", "Stop here (run setup again any time; it continues from this step)"),
        ])
        account = creds.saved_account() or ""
        if pick == "password":
            ask_password(account)
        elif pick == "totp":
            ask_totp(account)
        elif pick == "show":
            run([VPY, os.path.join(ROOT, "login.py"), "avenue", "--show"], timeout=300, quiet=False)
        elif pick == "quit":
            raise Stop("Stopped at the sign-in check. Nothing is broken; run setup again when you're ready.")


def server_entry():
    return {"command": VPY, "args": [SERVER]}


def merge_config(text, entry):
    """Return the new config text with mcpServers.avenue set. Raises ValueError on bad JSON."""
    cfg = json.loads(text) if text.strip() else {}
    if not isinstance(cfg, dict):
        raise ValueError("the config is not a JSON object")
    servers = cfg.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcpServers is not a JSON object")
    servers["avenue"] = entry
    return json.dumps(cfg, indent=2) + "\n"


def desktop_configs():
    """The config file of every Claude desktop app install on this computer.
    On Windows the app from the current installer (an MSIX package) reads its own
    copy under Packages\\Claude_*, not the one in %APPDATA% that older installs use."""
    if WINDOWS:
        dirs = glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Packages", "Claude_*",
                                      "LocalCache", "Roaming", "Claude"))
        dirs.append(os.path.join(os.environ.get("APPDATA", ""), "Claude"))
    else:
        dirs = [os.path.join(HOME, "Library", "Application Support", "Claude")]
    return [os.path.join(d, "claude_desktop_config.json") for d in dirs if os.path.isdir(d)]


def claude_code():
    """The Claude Code command-line program, or None if it isn't installed."""
    spots = [shutil.which("claude")]
    if WINDOWS:
        spots += [os.path.join(HOME, ".local", "bin", "claude.exe"),
                  os.path.join(os.environ.get("APPDATA", ""), "npm", "claude.cmd")]
    else:
        spots += [os.path.join(HOME, ".local", "bin", "claude"), os.path.join(HOME, ".claude", "local", "claude"),
                  "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
    return next((s for s in spots if s and os.path.isfile(s)), None)


def read_text(path):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


def has_entry(text, entry):
    cfg = json.loads(text) if text.strip() else {}
    mine = (cfg.get("mcpServers") or {}).get("avenue") if isinstance(cfg, dict) else None
    return isinstance(mine, dict) and mine.get("command") == entry["command"] and mine.get("args") == entry["args"]


def write_desktop(path, text, new):
    if text:
        backup = path + ".backup-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(path, backup)
        say(f"    Backup: {backup}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new)
    os.replace(tmp, path)


def add_to_claude_code(cli, entry):
    run([cli, "mcp", "remove", "avenue", "--scope", "user"], timeout=60)  # an older entry, if any
    code, out = run([cli, "mcp", "add", "--scope", "user", "avenue", "--", entry["command"], *entry["args"]],
                    timeout=60)
    if code:
        raise OSError(out.strip()[-300:] or f"claude mcp add exited with {code}")


def connect_claude():
    """Find every Claude on this computer (the desktop app, Claude Code) and add the
    tools to each. Returns the names of the ones that are connected afterwards."""
    step(6, "Connecting it to Claude")
    entry = server_entry()
    snippet = json.dumps({"mcpServers": {"avenue": entry}}, indent=2)
    manual = ("    To add it by hand: Claude app > Settings > Developer > Edit Config, and merge this in:\n\n"
              + "\n".join("      " + l for l in snippet.splitlines()))
    if "--skip-claude-config" in sys.argv:
        say("    Skipped, as asked.\n" + manual)
        return []
    connected, todo = [], []  # todo: (name, what to run)
    configs = desktop_configs()
    for path in configs:
        name = "the Claude desktop app" if len(configs) == 1 else f"the Claude desktop app ({path})"
        try:
            text = read_text(path)
            if has_entry(text, entry):
                connected.append(name)
                continue
            new = merge_config(text, entry)
        except (OSError, ValueError) as e:
            say(f"    Couldn't use {path} ({e}), so setup left it alone.")
            continue
        todo.append((name, lambda path=path, text=text, new=new: write_desktop(path, text, new)))
    cli = claude_code()
    if cli:
        try:
            done = has_entry(read_text(os.path.join(HOME, ".claude.json")), entry)
        except (OSError, ValueError):
            done = False
        if done:
            connected.append("Claude Code")
        else:
            todo.append(("Claude Code", lambda: add_to_claude_code(cli, entry)))
    log("claude found:", configs, cli)
    if not connected and not todo:
        say("    Couldn't find Claude on this computer (or the desktop app has never been opened).\n"
            f"    Get it from https://claude.ai/download, open it once, then run {SETUP} again.\n" + manual)
        return []
    for name in connected:
        ok(f"{name}: already connected")
    if todo and WINDOWS and configs and not YES:
        say("    If the Claude app is open, quit it now so it doesn't overwrite the change:\n"
            f"    {QUIT}.")
        input("    Press Enter when Claude is closed. ")
    if todo and not ask("Add the tools to " + " and ".join(n for n, _ in todo) + "? (a backup of each config is kept)"):
        say(manual)
        return connected
    for name, apply in todo:
        try:
            apply()
        except OSError as e:
            say(f"    Couldn't add it to {name} ({e}). Its old config is untouched.")
            continue
        connected.append(name)
        ok(f"added to {name}")
    if not connected:
        say(manual)
    return connected


def finish(connected):
    say("\n" + "=" * 64)
    say("Setup finished." if connected else "Setup finished, except connecting to Claude (see step 6).")
    say(f"""
Next:
  1. Quit the Claude app completely ({QUIT}) and open it again.
     If it asks whether Claude may access this folder, allow it.
     In Claude Code, start a new session.
  2. In a new chat ask:  "What's due on Avenue this week?"
  3. For the calendar: turn on the Google Calendar connector in Claude,
     then paste prompts/daily-calendar-sync.md into a chat and ask Claude
     to run it every morning.

If anything goes wrong later, run {SETUP} again. It only redoes what's broken.""")


def main():
    say("Calman: guided setup")
    say("Read-only access to Avenue, Mosaic and Childsmath for your Claude app.")
    log("=== start", sys.argv, platform.platform(), sys.version.split()[0])
    try:
        check_computer()
        make_venv()
        install_deps()
        credentials()
        test_signin()
        finish(connect_claude())
        return 0
    except Stop as e:
        say(f"\n    Setup stopped: {e}")
        say(f"\n    Details are in {LOG}")
        log("stop", e)
        return 1
    except (KeyboardInterrupt, EOFError):
        say("\n\n    Cancelled. Nothing is half-done: run setup again and it continues where it left off.")
        return 130
    except Exception as e:  # a bug in this script: say so plainly, keep the details
        import traceback
        log("crash", traceback.format_exc())
        say(f"\n    Setup hit an unexpected problem: {e}")
        say(f"    The details are in {LOG}. Running setup again is safe.")
        return 2


if __name__ == "__main__":
    sys.exit(main())
