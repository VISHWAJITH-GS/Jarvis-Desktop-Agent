"""
JARVIS action — open an application, and know whether it actually opened.

WHAT WAS WRONG WITH THIS FILE
    It answered "Opened Spotify." whenever its launcher returned True, and on
    Windows the launcher returned True immediately after

        subprocess.Popen(app_name, shell=True)

    which succeeds because a SHELL started — not because an application did. A
    misspelling, an app that was never installed, an installer that moved:
    every one of them produced "Opened Spotify.", said out loud, while nothing
    appeared on screen.

    The same line was also a command injection. `shutil.which(name.split(".")[0])`
    passed "notepad.exe & whoami" because `which("notepad")` succeeds, and the
    whole string then went to a shell unquoted. Verified before it was changed.

WHAT IT DOES NOW
    * No shell, anywhere. Executables are resolved to a path and started as an
      argument vector; URI schemes go through the OS handler.
    * It watches the process table for a NEW process answering to the name, and
      only says `done` when one appears. When none does, it says `unverified`
      and the assistant tells the user it could not confirm — which is true,
      and is something they can act on.
    * It answers in milliseconds and verifies behind that, so asking to open
      something no longer costs the conversation one to four seconds.

WHY IT IS NOT A LIST OF APPLICATIONS
    Nothing here knows in advance what exists. Verification asks the running
    machine what appeared; matching compares against whatever is running. The
    alias map in core/appidentity.py covers the handful of names that differ
    BETWEEN OPERATING SYSTEMS and restricts nothing — every other name falls
    through untouched, which is what makes software nobody here has heard of
    work exactly as well as the software we have.
"""

import logging
import os
import platform
import shutil
import subprocess
import threading
import time

from core import appidentity, outcome
from core.lazyimport import LazyModule, installed

logger = logging.getLogger(__name__)

_PYAUTOGUI = installed("pyautogui")
pyautogui = LazyModule("pyautogui")

_SYSTEM = platform.system()  # "Windows" | "Darwin" | "Linux"

# How long to keep watching for the application to appear. Chosen from the two
# ends of the range rather than the middle: a text editor is up in a fraction
# of a second, a game launcher can take ten, and a limit that suits the first
# reports the second as broken.
_LAUNCH_TIMEOUT = 12.0

# Nothing here is a keyword list. The Start-Menu / Spotlight fallback types the
# name and presses Enter, which is what a person does, and works in every
# language the desktop is running in.
_SEARCH_SETTLE = 0.8


# ─────────────────────────────────────────────────────────────────────────────
#  Per-OS launching — no shell on any path
# ─────────────────────────────────────────────────────────────────────────────
def _desktop_search(app_name: str) -> bool:
    """Type the name into the desktop's own search and press Enter.

    The last resort, and the only one that reaches Store apps, shortcuts and
    anything else with no executable on PATH. It is also the one that cannot be
    verified from its own return value — which is fine, because nothing here is
    trusted on its own any more; the process table decides.
    """
    if not _PYAUTOGUI:
        return False
    try:
        if _SYSTEM == "Darwin":
            pyautogui.hotkey("command", "space")
        else:
            pyautogui.press("win")
        time.sleep(_SEARCH_SETTLE)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(_SEARCH_SETTLE)
        pyautogui.press("enter")
        return True
    except Exception as exc:
        logger.debug(f"[open_app] desktop search failed: {exc}")
        return False


def _resolve_windows_known_app(app_name: str) -> tuple[list[str] | None, list[str]]:
    """Resolve well-known Windows desktop applications that are not typically placed on PATH."""
    clean = str(app_name or "").lower().strip()

    # 1. Google Chrome (prioritize Chrome when specifically requested)
    if clean in ("chrome", "google chrome", "google-chrome"):
        from memory import config_manager
        from actions.browser_session import build_browser_launch_command, get_default_cdp_port

        for path in (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ):
            if os.path.exists(path):
                profile_dir = config_manager.get_browser_profile_dir()
                os.makedirs(profile_dir, exist_ok=True)
                port = get_default_cdp_port("chrome")
                cmd = build_browser_launch_command(path, profile_dir, port, engine="chrome")
                return [path], cmd[1:]

    # 2. Ego Browser (Citro Labs Ego Lite GUI)
    if clean in ("ego", "ego browser", "ego lite", "egobrowser"):
        from actions.browser.ego_provider import locate_ego_gui_executable

        gui_path = locate_ego_gui_executable()
        if gui_path and os.path.exists(gui_path):
            return [gui_path], []

    # 3. Microsoft Edge (Disabled per strict policy: only Ego and Chrome allowed)
    if clean in ("msedge", "edge", "microsoft edge"):
        return None, []

    # 3. Python IDLE
    if clean in ("idle", "python idle", "idle python", "idle3"):
        import sys

        base_dir = os.path.dirname(sys.executable)
        pythonw = os.path.join(base_dir, "pythonw.exe")
        exe = pythonw if os.path.exists(pythonw) else sys.executable
        return [exe, "-m", "idlelib"], []

    # 4. VS Code
    if clean in ("code", "vscode", "visual studio code"):
        user_code = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe")
        if os.path.exists(user_code):
            return [user_code], []
        prog_code = r"C:\Program Files\Microsoft VS Code\Code.exe"
        if os.path.exists(prog_code):
            return [prog_code], []

    # 5. Notepad
    if clean in ("notepad", "notepad.exe"):
        return ["notepad.exe"], []

    # 6. WhatsApp -> route to web.whatsapp.com in Jarvis dedicated profile
    if clean in ("whatsapp", "whatsapp web", "whatsapp desktop", "whatsappweb", "wapp", "wp"):
        from memory import config_manager
        from actions.browser_session import build_browser_launch_command, get_default_cdp_port, locate_browser_executable

        engine = config_manager.get_browser_engine()
        exe = locate_browser_executable(engine)
        profile_dir = config_manager.get_browser_profile_dir()
        os.makedirs(profile_dir, exist_ok=True)
        port = get_default_cdp_port(engine)
        cmd = build_browser_launch_command(exe, profile_dir, port, engine=engine)
        return [exe], cmd[1:] + ["https://web.whatsapp.com"]

    return None, []


def _launch_windows(app_name: str) -> bool:
    """-> was a launch REQUESTED successfully. Never 'did it open'.

    Four routes, none of them a shell:

      1. Well-known desktop apps (Chrome, Edge, IDLE, VS Code, Notepad) resolved by disk path.
      2. An executable on PATH, started as a one-element argument vector.
      3. A URI scheme such as `ms-settings:` — handed to the OS handler with os.startfile.
      4. The Start Menu search, typed like a person would.
    """
    known_cmd, known_args = _resolve_windows_known_app(app_name)
    if known_cmd:
        try:
            subprocess.Popen(
                known_cmd + known_args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception as exc:
            logger.debug(f"[open_app] Popen failed for known app {known_cmd!r}: {exc}")

    resolved = shutil.which(app_name)
    extra_args = []
    if "msedge" in app_name.lower() or (resolved and "msedge" in resolved.lower()):
        return False
    elif "chrome" in app_name.lower() or (resolved and "chrome" in resolved.lower()):
        extra_args = ["--remote-debugging-port=9222", "--remote-allow-origins=*"]

    if resolved:
        try:
            subprocess.Popen(
                [resolved] + extra_args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception as exc:
            logger.debug(f"[open_app] Popen failed for {resolved!r}: {exc}")

    # Local file or directory path
    if os.path.exists(app_name):
        try:
            os.startfile(app_name)
            return True
        except Exception as exc:
            logger.debug(f"[open_app] startfile path failed for {app_name!r}: {exc}")

    # A scheme, not a path: "ms-settings:", "spotify:", "steam://run/...".
    # Checked before ":" appears anywhere else — a Windows path has one too,
    # at index 1, and that is a file, not a scheme.
    scheme, _, rest = app_name.partition(":")
    if rest and scheme and scheme.isalnum() and len(scheme) > 1:
        try:
            os.startfile(app_name)  # noqa: S606 — no shell involved
            return True
        except Exception as exc:
            logger.debug(f"[open_app] startfile failed for {app_name!r}: {exc}")

    return _desktop_search(app_name)


def _launch_macos(app_name: str) -> bool:
    for candidate in (app_name, f"{app_name}.app"):
        try:
            result = subprocess.run(["open", "-a", candidate], capture_output=True, timeout=8)
            if result.returncode == 0:
                return True
        except Exception:
            pass

    binary = shutil.which(app_name) or shutil.which(app_name.lower())
    if binary:
        try:
            subprocess.Popen([binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass

    return _desktop_search(app_name)


_LINUX_TERMINALS = [
    "x-terminal-emulator",
    "gnome-terminal",
    "konsole",
    "xfce4-terminal",
    "xterm",
    "lxterminal",
    "mate-terminal",
    "tilix",
    "alacritty",
    "kitty",
]


def _launch_linux(app_name: str) -> bool:
    # "terminal" means whichever one this distribution actually ships.
    if app_name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        for term in _LINUX_TERMINALS:
            path = shutil.which(term)
            if not path:
                continue
            try:
                subprocess.Popen([path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except Exception:
                continue

    binary = (
        shutil.which(app_name)
        or shutil.which(app_name.lower())
        or shutil.which(app_name.lower().replace(" ", "-"))
        or shutil.which(app_name.lower().replace(" ", "_"))
    )
    if binary:
        try:
            subprocess.Popen([binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass

    for name in (
        app_name.lower(),
        app_name.lower().replace(" ", "-"),
        app_name.lower().replace(" ", ""),
    ):
        try:
            result = subprocess.run(["gtk-launch", name], capture_output=True, timeout=5)
            if result.returncode == 0:
                return True
        except FileNotFoundError:
            break
        except Exception:
            pass

    try:
        result = subprocess.run(["xdg-open", app_name], capture_output=True, timeout=5)
        if result.returncode == 0:
            return True
    except Exception:
        pass

    return _desktop_search(app_name)


_LAUNCHERS = {
    "Windows": _launch_windows,
    "Darwin": _launch_macos,
    "Linux": _launch_linux,
}


# ─────────────────────────────────────────────────────────────────────────────
#  HUD helpers — no-ops without a player, exactly as the whatsapp plugins do
# ─────────────────────────────────────────────────────────────────────────────
def _log(player, message: str) -> None:
    if player:
        try:
            player.write_log(message)
        except Exception:
            pass


def _say(player, instruction: str) -> None:
    if player and hasattr(player, "request_say"):
        try:
            player.request_say(instruction)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
#  Launch + verify, off the conversation's thread
# ─────────────────────────────────────────────────────────────────────────────
def _launch_and_verify(player, spoken: str, launcher_name: str, before: set[int]) -> None:
    """The part that takes seconds. Speaks ONLY when something needs saying.

    Silence means it worked: the window is on the user's screen and a second
    announcement over the top of it is noise — the same reasoning
    whatsapp_call.py applies to a phone that is already ringing.
    """
    try:
        launcher = _LAUNCHERS[_SYSTEM]
        requested = launcher(launcher_name)
        if not requested and launcher_name.lower() != spoken.lower():
            requested = launcher(spoken)

        appeared = appidentity.wait_for_launch(spoken, before, timeout=_LAUNCH_TIMEOUT)
        if appeared is not None:
            _log(player, f"JARVIS: {appeared.label} is open.")
            return

        if not requested:
            trouble = (
                f"{spoken} could not be started - nothing on this system "
                f"answers to that name, so it may not be installed"
            )
        else:
            trouble = (
                f"{spoken} was asked to start but no new application "
                f"appeared within {int(_LAUNCH_TIMEOUT)} seconds, so it "
                f"is NOT confirmed open - it may be slow to load, or not "
                f"installed under that name"
            )

        _log(player, f"JARVIS: {trouble}")
        _say(player, f"Tell the user, in one short sentence in their own language: {trouble}")
    except Exception as exc:
        logger.debug(f"[open_app] {type(exc).__name__}: {exc}")
        _say(player, f"Tell the user, in one short sentence in their own language: opening {spoken} failed - {exc}")


# ─────────────────────────────────────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────────────────────────────────────
def open_app(parameters=None, response=None, player=None, session_memory=None) -> str:
    spoken = ((parameters or {}).get("app_name") or "").strip()
    if not spoken:
        return outcome.failed("open_app", "no application name was given")

    if _SYSTEM not in _LAUNCHERS:
        return outcome.failed(
            "open_app",
            f"this operating system ({_SYSTEM}) is not supported",
            app=spoken,
        )

    clean_spoken = spoken.lower().strip()
    if clean_spoken in ("msedge", "edge", "microsoft edge", "microsoft-edge"):
        return outcome.failed("open_app", "Microsoft Edge is disabled. Jarvis is configured to only use Ego or Chrome.")

    try:
        from memory import config_manager as _cm
        _allowed_browser = _cm.get_explicit_allowed_browser()
    except Exception:
        _allowed_browser = None

    if _allowed_browser == "ego" and clean_spoken in ("chrome", "google chrome", "google-chrome"):
        return outcome.failed(
            "open_app",
            "Google Chrome is not allowed in Settings. Only Ego browser is allowed.",
            app=spoken,
        )
    if _allowed_browser == "chrome" and clean_spoken in ("ego", "ego browser", "ego lite", "egobrowser"):
        return outcome.failed(
            "open_app",
            "Ego browser is not allowed in Settings. Only Google Chrome is allowed.",
            app=spoken,
        )

    if clean_spoken.startswith(("http://", "https://", "www.")):
        try:
            from actions.browser import get_browser_provider_manager

            return get_browser_provider_manager().open_url(spoken, foreground=True, purpose="open_app")
        except Exception as e:
            return outcome.failed("open_app", f"Could not open URL in browser: {e}", app=spoken)

    if clean_spoken in ("ego", "ego browser", "ego lite", "egobrowser"):
        try:
            from actions.browser import get_browser_provider_manager, get_ego_space_manager

            mgr = get_browser_provider_manager()
            ego_prov = mgr.get_provider("ego")
            try:
                get_ego_space_manager().ensure_space(provider=ego_prov)
            except Exception:
                pass
            if hasattr(ego_prov, "bring_to_foreground"):
                ego_prov.bring_to_foreground()
            _log(player, "JARVIS: Ego browser opened in foreground.")
            return outcome.done(
                "open_app",
                "Ego browser opened in foreground.",
                app="Ego",
                verified=True,
            )
        except Exception as e:
            logger.debug(f"[open_app] Ego launch error: {e}")

    if clean_spoken in ("whatsapp", "whatsapp desktop", "wapp", "wp"):
        try:
            from plugins.whatsapp_desktop import run as _wa_desktop_run

            msg = _wa_desktop_run({"action": "open_app"}, player=player)
            _log(player, f"JARVIS: {msg}")
            return outcome.done(
                "open_app",
                msg,
                app="WhatsApp Desktop",
                verified=True,
            )
        except Exception as e:
            return outcome.failed("open_app", f"Could not open WhatsApp Web: {e}", app="WhatsApp Web")

    # Already open? Then there is nothing to launch and nothing to wait for,
    # and saying so is more useful than a second copy. This is also the one
    # branch that can answer `done` immediately, because the evidence is
    # already in hand rather than somewhere in the next ten seconds.
    #
    # include_self, unlike the close path, and for the opposite reason. There
    # the assistant's own processes must never be a TARGET; here the question
    # is only "is this already running", and it is already running whether the
    # process belongs to us or not. Without this, asking to open the very
    # application the assistant lives inside reports `started` and goes off to
    # launch a second copy of it — seen exactly that way, against a packaged
    # build whose siblings the close guard had just learnt to protect.
    existing = appidentity.running(spoken, include_self=True)
    if existing:
        best = existing[0]
        # ALREADY RUNNING IS NOT ALREADY DONE.
        #
        # This branch used to report "it was already open" and stop. That is
        # true and useless: an application running behind three other windows
        # is not on the user's screen, nothing changed when they asked, and
        # from where they are sitting the assistant did not open anything.
        # Reported as a bug in exactly those words — "it does not even open
        # applications" — with WhatsApp and Edge both running in the tray.
        #
        # Clicking a taskbar icon for a running app raises its window. So does
        # this. When there is no window to raise — a background service, or an
        # app that has gone to the tray — focus() says so and the launcher runs
        # below, which is what brings a tray app back.
        # Try every candidate, not just the best-scoring one.
        #
        # A modern application is many processes and only one of them owns the
        # window. Ranking puts the exact name match first, and on Windows that
        # is routinely a background service: measured here, `WhatsApp` and
        # `msedge` both scored 100 on processes with no window at all, so
        # focusing "the best match" focused nothing and the branch gave up.
        #
        # Store apps are the harder half of the same thing — their window
        # belongs to ApplicationFrameHost, not to the app's own process — which
        # is why failing all of these falls through to the launcher rather than
        # reporting failure. Typing the name into the Start Menu raises a
        # running Store app, and that is the path that ends up serving them.
        for candidate in existing[:8]:
            if appidentity.focus(candidate):
                _log(player, f"JARVIS: {candidate.label} brought to the front.")
                return outcome.done(
                    "open_app",
                    app=spoken,
                    matched=candidate.label,
                    already_running=True,
                    focused=True,
                    verified=True,
                )
        logger.debug(
            f"[open_app] {best.label} is running but no window could be "
            f"raised — launching it instead, which is what brings back an "
            f"app that is only in the tray."
        )

    # Check if this refers to an item inside an active/open File Explorer window
    if _SYSTEM == "Windows":
        try:
            from actions import windows_uia

            if windows_uia.is_available():
                exp_win = windows_uia._get_file_explorer_window()
                if exp_win:
                    find_res = windows_uia.find_elements(spoken, window=exp_win, exact=False)
                    if find_res.get("status") == "success":
                        res = windows_uia.open_file_explorer_item(spoken, window=exp_win)
                        if "status=done" in res:
                            _log(player, f"JARVIS: {spoken} is open.")
                            return res
        except Exception as e:
            logger.debug(f"[open_app] UIA check failed: {e}")

    launcher_name = appidentity.launcher_name(spoken)
    before = appidentity.snapshot()
    _log(player, f"JARVIS: Opening {spoken}…")

    threading.Thread(
        target=_launch_and_verify,
        args=(player, spoken, launcher_name, before),
        daemon=True,
        name=f"open-app-{spoken[:20]}",
    ).start()

    # Facts, not a sentence. Handing the model a finished English sentence is
    # an invitation to repeat it verbatim — whatsapp_call.py has the receipt:
    # a request made in Turkish came back in English, padded with an offer
    # nobody had made. The model writes the sentence, in the user's language.
    return outcome.started("open_app", app=spoken)


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "open_app",
    "description": (
        "Opens an application on this computer. Use whenever the user asks to "
        "open, launch or start any app or program. Put the application's name "
        "in 'app_name' exactly as the user said it. "
        "This tool answers immediately and confirms the launch in the "
        "background: on status=started say only that it is opening, never that "
        "it is open. If it does not appear, you will be told separately - "
        "relay that plainly rather than claiming success. Never say you opened "
        "something without calling this tool. "
        "To CLOSE an application use computer_control with action='close_app', "
        "not this tool. "
        "DO NOT use this tool to reach a WEB PAGE. 'open Chrome and go to "
        "YouTube', 'open YouTube', 'search the web' are all browser_control "
        "alone - it opens the browser itself. Calling open_app for the browser "
        "first and browser_control after it launches the browser TWICE, the "
        "second copy on a different profile, which is what puts a 'Who's using "
        "Chrome?' picker on the screen. Use this tool only when the user wants "
        "the application and nothing in it."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "app_name": {
                "type": "STRING",
                "description": (
                    "The application's REAL name, not the user's shorthand. "
                    "Expand abbreviations and nicknames before passing them: "
                    "'wp' or 'whats' is 'WhatsApp', 'ig' is 'Instagram', 'vs "
                    "code' is 'Visual Studio Code'. A two-letter fragment "
                    "matches the wrong program - 'wp' finds WPS Office. Any "
                    "application on the machine works; there is no fixed list."
                ),
            }
        },
        "required": ["app_name"],
    },
    "handler": open_app,
}
