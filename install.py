#!/usr/bin/env python3
"""Install or remove Claude Notification Toaster (Linux, Windows, macOS).

    python3 install.py              install, or update an existing install
    python3 install.py --uninstall  remove it

Windows: run with `py install.py` (or `python install.py`).

Installing:
  1. copies claude_toast.py to ~/.claude/toaster/
  2. backs up ~/.claude/settings.json to ~/.claude/backups/
  3. adds hooks for PermissionRequest, PreToolUse (AskUserQuestion,
     ExitPlanMode), Notification, Stop and StopFailure that run that copy
     with this Python

Only hook entries that point at claude_toast.py are added or removed; every
other setting and hook is left exactly as it was. Re-running is safe.
"""
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
SETTINGS = os.path.join(CLAUDE_DIR, "settings.json")
TARGET_DIR = os.path.join(CLAUDE_DIR, "toaster")
TARGET = os.path.join(TARGET_DIR, "claude_toast.py")
MARK = "claude_toast.py"

# event -> (matcher or None, timeout seconds)
HOOKS = {
    # Interactive toasts wait for a click, so they get a long timeout.
    "PermissionRequest": (None, 600),
    "PreToolUse": ("AskUserQuestion|ExitPlanMode", 600),
    # Passive toasts are shown by a detached process; the hook returns at once.
    "Notification": ("elicitation_dialog|elicitation_url_dialog|agent_needs_input", 10),
    "Stop": (None, 10),
    "StopFailure": (None, 10),
}


def say(msg):
    print(msg)


def load_settings():
    if not os.path.exists(SETTINGS) or os.path.getsize(SETTINGS) == 0:
        return {}
    with open(SETTINGS, encoding="utf-8") as f:
        try:
            return json.load(f)
        except ValueError:
            sys.exit("settings.json isn't valid JSON: %s\nFix it, then run this again." % SETTINGS)


def save_settings(data):
    os.makedirs(CLAUDE_DIR, exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    # Write in place so the file keeps its permissions.
    with open(SETTINGS, "w", encoding="utf-8") as f:
        f.write(text)


def backup():
    if not os.path.exists(SETTINGS):
        return None
    folder = os.path.join(CLAUDE_DIR, "backups")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, "settings.json.toaster.%s.%d" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid()))
    shutil.copy2(SETTINGS, dest)
    return dest


def is_ours(group):
    for h in group.get("hooks") or []:
        if MARK in (h.get("command") or "") or any(MARK in str(a) for a in h.get("args") or []):
            return True
    return False


def strip_ours(settings):
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return
    for event in list(hooks):
        groups = hooks[event]
        if isinstance(groups, list):
            kept = [g for g in groups if not (isinstance(g, dict) and is_ours(g))]
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
    if not hooks:
        del settings["hooks"]


def python_for_hooks():
    exe = sys.executable
    if os.name == "nt" and exe.lower().endswith("pythonw.exe"):
        exe = exe[: -len("pythonw.exe")] + "python.exe"  # hooks need stdout
    return exe


def check_tk():
    try:
        import tkinter
        r = tkinter.Tk()
        r.destroy()
        return True, ""
    except ImportError:
        if sys.platform.startswith("linux"):
            return False, "Tkinter is missing. Install it with: sudo apt install python3-tk  (Fedora: sudo dnf install python3-tkinter)"
        return False, "Tkinter is missing. Reinstall Python from python.org with the 'tcl/tk and IDLE' option ticked."
    except Exception as e:  # no display (SSH, headless)
        return False, "Tkinter couldn't open a window here (%s). Toasts need a desktop session." % e


EXT_UUID = "claude-toaster@local"
EXT_SRC = os.path.join(HERE, "gnome-extension", EXT_UUID)
EXT_DEST = os.path.join(os.path.expanduser("~"), ".local", "share", "gnome-shell", "extensions", EXT_UUID)


def on_gnome():
    return (sys.platform.startswith("linux") and "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
            and shutil.which("gsettings") is not None)


def _enabled_extensions():
    import ast
    import subprocess
    out = subprocess.run(["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
                         capture_output=True, text=True).stdout.strip()
    out = out[len("@as "):] if out.startswith("@as ") else out
    try:
        return list(ast.literal_eval(out or "[]"))
    except (ValueError, SyntaxError):
        return []


def _set_enabled_extensions(uuids):
    import subprocess
    subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", repr(list(uuids))],
                   capture_output=True)


def helper_responds():
    import subprocess
    out = subprocess.run(["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path",
                          "/org/claude/Toaster", "--method", "org.claude.Toaster.FocusedWindow"],
                         capture_output=True, text=True, timeout=3).stdout
    return out.startswith("(uint32")


def install_gnome_helper():
    """GNOME on Wayland won't tell apps which window is focused; a tiny extension does."""
    if os.path.isdir(EXT_DEST):
        shutil.rmtree(EXT_DEST)
    shutil.copytree(EXT_SRC, EXT_DEST)
    enabled = _enabled_extensions()
    if EXT_UUID not in enabled:
        _set_enabled_extensions(enabled + [EXT_UUID])
    try:
        if helper_responds():
            say("  gnome     focus helper extension active")
            return
    except Exception:
        pass
    say("  gnome     focus helper extension installed. Log out and back in once to activate it.")
    say("            Until then toasts only appear after you've been idle for a minute.")


def uninstall_gnome_helper():
    enabled = _enabled_extensions()
    if EXT_UUID in enabled:
        _set_enabled_extensions([u for u in enabled if u != EXT_UUID])
    if os.path.isdir(EXT_DEST):
        shutil.rmtree(EXT_DEST)
        say("Removed the GNOME focus helper extension")


def install():
    ok, why = check_tk()
    if not ok:
        say("warning: " + why)
        say("         Continuing: without Tk, Linux and macOS fall back to the system notifier,")
        say("         and questions are answered in Claude as usual.")

    os.makedirs(TARGET_DIR, exist_ok=True)
    shutil.copy2(os.path.join(HERE, "claude_toast.py"), TARGET)

    settings = load_settings()
    saved = backup()
    strip_ours(settings)
    hooks = settings.setdefault("hooks", {})
    py = python_for_hooks()
    for event, (matcher, timeout) in HOOKS.items():
        group = {"hooks": [{"type": "command", "command": py, "args": [TARGET, "hook"], "timeout": timeout}]}
        if matcher:
            group = {"matcher": matcher, **group}
        hooks.setdefault(event, []).append(group)
    save_settings(settings)

    say("Claude Notification Toaster installed.")
    say("  script    %s" % TARGET)
    say("  python    %s" % py)
    say("  settings  %s (hooks: %s)" % (SETTINGS, ", ".join(HOOKS)))
    if saved:
        say("  backup    %s" % saved)
    if on_gnome():
        install_gnome_helper()
    say("")
    say("Next: start a new Claude Code session (open sessions may need a restart).")
    say("Try it:   %s \"%s\" test" % (os.path.basename(py), TARGET))
    say("Pause:    ... claude_toast.py off   |   resume: ... claude_toast.py on")


def uninstall():
    settings = load_settings()
    if settings:
        saved = backup()
        strip_ours(settings)
        save_settings(settings)
        say("Removed the toaster hooks from %s%s" % (SETTINGS, " (backup: %s)" % saved if saved else ""))
    if os.path.isdir(TARGET_DIR):
        shutil.rmtree(TARGET_DIR)
        say("Removed %s" % TARGET_DIR)
    if on_gnome():
        uninstall_gnome_helper()
    say("Claude Notification Toaster uninstalled. Restart open Claude Code sessions.")


if __name__ == "__main__":
    if "--uninstall" in sys.argv[1:]:
        uninstall()
    elif len(sys.argv) > 1:
        print(__doc__.strip())
        sys.exit(2)
    else:
        install()
