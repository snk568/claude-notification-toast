#!/usr/bin/env python3
"""Claude Notification Toaster: bottom-right desktop toasts for Claude Code.

Answer Claude's permission prompts, questions and plan approvals right on the
toast, in a box laid out like Claude Code's own prompts. Works on Linux (X11,
and GNOME Wayland via XWayland), Windows and macOS with only the Python
standard library (Tkinter).

As a Claude Code hook (install.py registers this):
    claude_toast.py hook            reads the hook JSON on stdin

By hand:
    claude_toast.py off | on | status   pause or resume toasts for every session
    claude_toast.py always | auto       always toast, or (default) skip the toast while
                                        you're looking at that session's window
    claude_toast.py test                show every kind of toast
    claude_toast.py focus               show what the focus check sees right now

Toasts are skipped while the session's own window (its VS Code window or
terminal) is in front and you've used the keyboard or mouse in the last minute.
Claude then asks in the session as usual.

Events:
    PermissionRequest              -> Yes / Yes, don't ask again / No + note   (interactive)
    PreToolUse AskUserQuestion     -> numbered options + "Type something"      (interactive)
    PreToolUse ExitPlanMode        -> plan preview, Yes / No, keep planning    (interactive)
    Notification elicitation_*, agent_needs_input -> "Input needed"            (stays)
    Stop                           -> "Claude finished"                        (8 s)
    StopFailure                    -> "Claude hit an error"                    (stays)

On an interactive toast, "Answer in Claude instead" (or closing it) hands the
prompt back to the session unchanged. The hook prints nothing unless the
person decided on the toast, and never raises.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
CLAUDE_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
OFF_FILE = os.path.join(CLAUDE_DIR, "toaster", "off")
SLOT_DIR = os.path.join(tempfile.gettempdir(),
                        "claude-toast-" + re.sub(r"\W", "", os.path.basename(os.path.expanduser("~"))))

NOTE_WIDTH = 420       # passive toasts
PROMPT_WIDTH = 520     # interactive toasts
MARGIN = 16
GAP = 10
PROMPT_SECONDS = 540   # hook timeout is 600; hand back to Claude before that
DONE_SECONDS = 8

# Claude Code's dark terminal theme.
C = {
    "bg": "#181818",          # terminal background
    "fg": "#e6e6e6",          # normal text
    "dim": "#8b8b8b",         # secondary text, hints
    "permission": "#b1b9f9",  # prompt border, title and selected option
    "plan": "#48968c",        # plan-mode teal
    "done": "#4eba65",
    "input": "#b1b9f9",
    "error": "#ff6b80",
}
STICKY = {"done": False}


# ------------------------------------------------------------------------- helpers
def tidy(text, limit=220):
    text = re.sub(r"[*`#>_]+", "", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def clip_block(text, lines=10, chars=700):
    text = (text or "").rstrip()
    out = text.splitlines()
    clipped = len(out) > lines or len(text) > chars
    text = "\n".join(out[:lines])[:chars]
    return text + ("\n…" if clipped else "")


def session_label(data):
    project = os.path.basename((data.get("cwd") or "").rstrip("/\\")) or "Claude"
    entry = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "")
    where = "VS Code" if "vscode" in entry else "terminal" if entry == "cli" else (entry or "session")
    sid = (data.get("session_id") or "")[:4]
    return " · ".join(p for p in (project, where, sid) if p)


def pid_alive(pid):
    if pid <= 0:
        return False
    if IS_WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ------------------------------------------------------------------ stacking slots
# Each visible toast owns slot-N (N=0 is the bottom one) holding "pid height".
def read_slot(path):
    try:
        with open(path) as f:
            pid, height = (f.read().split() + ["0", "0"])[:2]
        return int(pid), int(height)
    except (OSError, ValueError):
        return 0, 0


def claim_slot():
    os.makedirs(SLOT_DIR, exist_ok=True)
    for n in range(40):
        path = os.path.join(SLOT_DIR, "slot-%d" % n)
        if os.path.exists(path):
            pid, _ = read_slot(path)
            if pid_alive(pid):
                continue
            try:
                os.remove(path)
            except OSError:
                continue
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            continue
        os.write(fd, ("%d 0" % os.getpid()).encode())
        os.close(fd)
        return n, path
    return 0, None


def offset_below(slot):
    total = 0
    for n in range(slot):
        pid, height = read_slot(os.path.join(SLOT_DIR, "slot-%d" % n))
        if pid_alive(pid):
            total += (height or 110) + GAP
    return total


def work_area(root):
    """(x, y, width, height) of the usable screen, without taskbar/dock where known."""
    if IS_WIN:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    elif not IS_MAC:
        try:
            out = subprocess.run(["xprop", "-root", "_NET_WORKAREA"], capture_output=True,
                                 text=True, timeout=2).stdout
            nums = [int(n) for n in re.findall(r"\d+", out.split("=", 1)[1])][:4]
            if len(nums) == 4 and nums[2] > 0:
                return tuple(nums)
        except Exception:
            pass
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    top, bottom = (25, 80) if IS_MAC else (0, 0)
    return 0, top, sw, sh - top - bottom


# ------------------------------------------------- is the person looking at it?
# A toast is only useful when the session isn't in front of the person. Skip it
# when the focused window is the one running this session AND they've touched
# the keyboard or mouse recently. If anything can't be determined, show the toast.
AWAY_IDLE_SECONDS = 60
ALWAYS_FILE = os.path.join(CLAUDE_DIR, "toaster", "always")
HANDBACK_POLL_MS = 1000
HANDBACK_DATA = None  # the hook's data while a prompt toast is open


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=2).stdout
    except Exception:
        return ""


def parent_pids():
    """Pids of the processes that started the hook: Claude, its shell, the terminal or editor..."""
    chain, pid = [], os.getppid()
    if IS_WIN:
        parents = _win_parent_map()
        while pid and pid not in chain and len(chain) < 30:
            chain.append(pid)
            pid = parents.get(pid, 0)
        return chain
    while pid > 1 and len(chain) < 30:
        chain.append(pid)
        try:
            with open("/proc/%d/stat" % pid) as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except OSError:
            out = _run(["ps", "-o", "ppid=", "-p", str(pid)]).strip()  # macOS
            pid = int(out) if out.isdigit() else 0
    return chain


def _win_parent_map():
    import ctypes
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    parents = {}
    entry = PE()
    entry.dwSize = ctypes.sizeof(PE)
    ok = k32.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(entry))
    while ok:
        parents[entry.th32ProcessID] = entry.th32ParentProcessID
        ok = k32.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(entry))
    k32.CloseHandle(ctypes.c_void_p(snap))
    return parents


def focused_window():
    """(pid, title) of the window in front, or None if it can't be told."""
    if IS_WIN:
        import ctypes
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = ctypes.c_ulong()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, buf, 512)
        return pid.value, buf.value
    if IS_MAC:
        out = _run(["osascript", "-e", 'tell application "System Events" to tell '
                    '(first application process whose frontmost is true) to return '
                    '(unix id as text) & "\n" & (name of front window)'])
        lines = out.splitlines()
        if lines and lines[0].strip().isdigit():
            return int(lines[0]), (lines[1] if len(lines) > 1 else "")
        return None
    # GNOME (Wayland or X11): the helper extension knows the focused window.
    out = _run(["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path",
                "/org/claude/Toaster", "--method", "org.claude.Toaster.FocusedWindow"])
    m = re.match(r"\(uint32 (\d+), '((?:[^'\\]|\\.)*)'", out.strip())
    if m and m.group(1) != "0":
        return int(m.group(1)), m.group(2)
    # Plain X11 window managers.
    active = re.search(r"0x[0-9a-f]+", _run(["xprop", "-root", "_NET_ACTIVE_WINDOW"]))
    if active and int(active.group(0), 16):
        props = _run(["xprop", "-id", active.group(0), "_NET_WM_PID", "_NET_WM_NAME"])
        pid = re.search(r"_NET_WM_PID\(CARDINAL\) = (\d+)", props)
        name = re.search(r'_NET_WM_NAME\(UTF8_STRING\) = "(.*)"', props)
        if pid:
            return int(pid.group(1)), name.group(1) if name else ""
    return None


def idle_seconds():
    """Seconds since the last keyboard/mouse input, or None if unknown."""
    if IS_WIN:
        import ctypes

        class LII(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        lii = LII()
        lii.cbSize = ctypes.sizeof(LII)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return ((ctypes.windll.kernel32.GetTickCount() - lii.dwTime) & 0xFFFFFFFF) / 1000.0
        return None
    if IS_MAC:
        m = re.search(r'"HIDIdleTime" = (\d+)', _run(["ioreg", "-c", "IOHIDSystem"]))
        return int(m.group(1)) / 1e9 if m else None
    m = re.search(r"uint64 (\d+)", _run(["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor",
                                          "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                                          "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime"]))
    if m:
        return int(m.group(1)) / 1000.0
    out = _run(["xprintidle"]).strip()
    return int(out) / 1000.0 if out.isdigit() else None


def watching_session(data, strict=False):
    """True when this session's window is in front and the person is active.

    strict=True answers True only when the focused window is actually known
    (used while a toast is open, so moving the mouse to the toast can't close it).
    """
    if os.path.exists(ALWAYS_FILE) and not strict:
        return False
    idle = idle_seconds()
    if idle is not None and idle >= AWAY_IDLE_SECONDS:
        return False
    front = focused_window()
    if not front:
        if strict:
            return False
        # Can't tell which window is in front (e.g. GNOME before the helper is
        # active): go by activity alone. Using the computer = probably watching.
        return idle is not None
    pid, title = front
    if pid not in parent_pids():
        return False
    # One editor or terminal process can own several windows; the title tells
    # whether the front one is this session's project.
    names = {os.path.basename((data.get("cwd") or "").rstrip("/\\")),
             os.path.basename((os.environ.get("CLAUDE_PROJECT_DIR") or "").rstrip("/\\"))}
    names = {n.lower() for n in names if n}
    return not title or not names or any(n in title.lower() for n in names)


# --------------------------------------------------------------------------- panel
class Panel:
    """A toast drawn like Claude Code's terminal prompt: a rounded box with the
    session name set into the top border, in the terminal's monospace face.

    Prompt toasts never take the keyboard by themselves (a stray Enter meant for
    another window must not approve anything). Click the toast once and the
    keyboard drives it.
    """

    RADIUS = 9
    PAD_X = 16
    TOP = 9  # y of the top border line; the session name sits on it

    def __init__(self, kind, label, interactive):
        import tkinter as tk
        import tkinter.font as tkfont

        if IS_WIN:
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass
        self.tk = tk
        self.interactive = interactive
        self.width = PROMPT_WIDTH if interactive else NOTE_WIDTH
        self.accent = C.get(kind, C["permission"])
        self.label = label
        self.result = None
        self.menu = None
        self.has_keyboard = False
        self.on_escape = lambda: self.finish(None)
        self.slot, self.slot_path = claim_slot()

        root = self.root = tk.Tk()
        root.withdraw()
        root.title("Claude Code")
        root.configure(bg=C["bg"])
        root.attributes("-topmost", True)
        if interactive and not IS_WIN and not IS_MAC:
            # A normal (managed) window, so clicking it gives it the keyboard, with the
            # title bar removed and no focus taken when it appears.
            # (The hints are set in run(), once the window exists on screen.)
            root.resizable(False, False)
        else:
            root.overrideredirect(True)
            if not IS_WIN and not IS_MAC:
                try:
                    root.attributes("-type", "notification")
                except tk.TclError:
                    pass

        families = set(tkfont.families())
        mono = next((f for f in ("Cascadia Mono", "Consolas", "Menlo", "SF Mono", "Ubuntu Mono",
                                 "DejaVu Sans Mono", "Liberation Mono") if f in families),
                    tkfont.nametofont("TkFixedFont").actual("family"))
        size = 12 if mono == "Ubuntu Mono" else 10
        self.f = tkfont.Font(family=mono, size=size)
        self.f_bold = tkfont.Font(family=mono, size=size, weight="bold")
        self.char_w = self.f.measure("m")

        self.canvas = tk.Canvas(root, bg=C["bg"], highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.frame = tk.Frame(self.canvas, bg=C["bg"])
        self.inner_w = self.width - 2 * self.PAD_X
        self.canvas.create_window(self.PAD_X, self.TOP + 10, window=self.frame, anchor="nw",
                                  width=self.inner_w)
        self.wrap = self.inner_w - 4

        if interactive:
            root.bind("<Key>", self._on_key)
            root.bind("<FocusIn>", lambda e: self._keyboard(True))
            root.bind("<FocusOut>", lambda e: self._keyboard(False))
            root.bind_all("<Button-1>", lambda e: self._take_keyboard(), add="+")
        else:
            root.bind_all("<Button-1>", lambda e: self.finish(None), add="+")

    # -- content helpers ---------------------------------------------------------------
    def line(self, text="", color=None, bold=False, indent=0, parent=None):
        lab = self.tk.Label(parent or self.frame, text=text, font=self.f_bold if bold else self.f,
                            bg=C["bg"], fg=color or C["fg"], anchor="w", justify="left",
                            wraplength=self.wrap - indent * self.char_w)
        lab.pack(fill="x", padx=(indent * self.char_w, 0))
        return lab

    def blank(self):
        self.tk.Frame(self.frame, bg=C["bg"], height=self.f.metrics("linespace") // 2).pack(fill="x")

    def clear(self):
        for w in self.frame.winfo_children():
            w.destroy()

    def hint(self, focused_text):
        self.blank()
        self.focused_hint = focused_text
        self.hint_label = self.line(self._hint_text(), color=C["dim"])

    def _hint_text(self):
        if not self.interactive:
            return "Click to dismiss"
        return self.focused_hint if self.has_keyboard else "Click to use the keyboard"

    # -- keyboard ----------------------------------------------------------------------
    def _take_keyboard(self):
        try:
            self.root.focus_force()
        except Exception:
            pass

    def _keyboard(self, on):
        self.has_keyboard = on
        if getattr(self, "hint_label", None) is not None:
            try:
                self.hint_label.configure(text=self._hint_text())
            except Exception:
                pass

    def _on_key(self, e):
        m = self.menu
        if m is None:
            return
        ks, ch = e.keysym, e.char
        if m.editing is not None:  # typing into a text option
            if ks in ("Return", "KP_Enter"):
                m.activate(m.sel)
            elif ks == "Escape":
                m.stop_editing()
            elif ks in ("Up", "Down"):
                m.stop_editing()
                m.move(-1 if ks == "Up" else 1)
            return  # other keys are typing, handled by the field
        if ks in ("Up", "ISO_Left_Tab") or (ks == "Tab" and e.state & 1) or ch == "k":
            m.move(-1)
        elif ks in ("Down", "Tab") or ch == "j":
            m.move(1)
        elif ks in ("Return", "KP_Enter", "space"):
            m.activate(m.sel)
        elif ks == "Escape":
            self.on_escape()
        elif ch.isdigit() and ch != "0":
            m.activate_number(int(ch))
        elif ch and ch.isprintable() and m.current_is_text():
            m.start_editing(ch)

    # -- layout --------------------------------------------------------------------
    def relayout(self):
        root, cv = self.root, self.canvas
        root.update_idletasks()
        h = self.TOP + 10 + self.frame.winfo_reqheight() + 14
        w = self.width
        cv.configure(width=w, height=h)
        cv.delete("chrome")
        self._rounded_box(1, self.TOP, w - 2, h - 2)
        if self.label:
            text = " %s " % self.label
            tid = cv.create_text(self.PAD_X + 4, self.TOP, text=text, anchor="w", font=self.f,
                                 fill=C["dim"], tags="chrome")
            x1, y1, x2, y2 = cv.bbox(tid)
            cv.create_rectangle(x1, y1, x2, y2, fill=C["bg"], outline=C["bg"], tags="chrome")
            cv.tag_raise(tid)
        close = cv.create_text(w - self.PAD_X - 2, self.TOP, text=" × ", anchor="e", font=self.f,
                               fill=C["dim"], tags=("chrome", "close"))
        x1, y1, x2, y2 = cv.bbox(close)
        cv.create_rectangle(x1, y1, x2, y2, fill=C["bg"], outline=C["bg"], tags=("chrome", "close"))
        cv.tag_raise(close)
        cv.tag_bind("close", "<Button-1>", lambda e: self.root.after(1, lambda: self.finish(None)))
        cv.tag_bind("close", "<Enter>", lambda e: cv.itemconfigure(close, fill=C["fg"]))
        cv.tag_bind("close", "<Leave>", lambda e: cv.itemconfigure(close, fill=C["dim"]))
        self.place(w, h)

    def _rounded_box(self, x1, y1, x2, y2):
        r, cv, col = self.RADIUS, self.canvas, self.accent
        kw = dict(outline=col, style="arc", width=1, tags="chrome")
        cv.create_arc(x1, y1, x1 + 2 * r, y1 + 2 * r, start=90, extent=90, **kw)
        cv.create_arc(x2 - 2 * r, y1, x2, y1 + 2 * r, start=0, extent=90, **kw)
        cv.create_arc(x1, y2 - 2 * r, x1 + 2 * r, y2, start=180, extent=90, **kw)
        cv.create_arc(x2 - 2 * r, y2 - 2 * r, x2, y2, start=270, extent=90, **kw)
        lk = dict(fill=col, width=1, tags="chrome")
        cv.create_line(x1 + r, y1, x2 - r, y1, **lk)
        cv.create_line(x1 + r, y2, x2 - r, y2, **lk)
        cv.create_line(x1, y1 + r, x1, y2 - r, **lk)
        cv.create_line(x2, y1 + r, x2, y2 - r, **lk)

    def place(self, w, h):
        if self.slot_path:
            try:
                with open(self.slot_path, "w") as f:
                    f.write("%d %d" % (os.getpid(), h))
            except OSError:
                pass
        ax, ay, aw, ah = work_area(self.root)
        x = ax + MARGIN  # bottom-left, just right of the dock
        y = max(ay + MARGIN, ay + ah - h - MARGIN - offset_below(self.slot))
        self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))

    def _handback_check(self):
        """You switched to this session's window: close the toast so the prompt
        shows (and can be answered) in the session itself."""
        try:
            if watching_session(HANDBACK_DATA, strict=True):
                self.finish(None)
                return
            self.root.after(HANDBACK_POLL_MS, self._handback_check)
        except Exception:
            pass

    def _xprop(self, prop, value):
        """Set a property on Tk's top-level X window (the parent of the widget window;
        wm_frame() can return the window manager's frame instead once mapped)."""
        wid = getattr(self, "_wrapper", None)
        if wid is None:
            out = _run(["xwininfo", "-children", "-id", str(self.root.winfo_id())])
            m = re.search(r"Parent window id: (0x[0-9a-f]+)", out)
            if not m:
                return
            wid = self._wrapper = m.group(1)
        _run(["xprop", "-id", wid, "-f", prop, "32c", "-set", prop, value])

    # -- lifecycle -------------------------------------------------------------------
    def finish(self, result):
        self.result = result
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self, seconds):
        try:
            self.relayout()
            if self.interactive and not IS_WIN and not IS_MAC:
                # Before mapping: no title bar, and don't take focus when shown (a
                # keystroke meant for another window must never answer a prompt).
                self.root.update_idletasks()
                self._xprop("_MOTIF_WM_HINTS", "2, 0, 0, 0, 0")
                self._xprop("_NET_WM_USER_TIME", "0")
            self.root.deiconify()
            self.root.lift()
            if seconds > 0:
                self.root.after(seconds * 1000, lambda: self.finish(None))
            if self.interactive and HANDBACK_DATA is not None:
                self.root.after(HANDBACK_POLL_MS, self._handback_check)
            self.root.mainloop()
        finally:
            if self.slot_path:
                try:
                    os.remove(self.slot_path)
                except OSError:
                    pass
        return self.result


class Menu:
    """Options exactly like the terminal prompt:

        ❯ 1. Yes
          2. Yes, and don't ask again for …
          3. No, and tell Claude what to do differently (esc)

    Option dicts: label; desc (dim line under it); text=True for an option you
    can type into (optional=True: Enter with nothing typed still picks it);
    submit=True for the Submit row of a multi-select question.
    """

    def __init__(self, panel, options, on_pick, multi=False):
        tk = panel.tk
        self.p, self.opts, self.on_pick, self.multi = panel, options, on_pick, multi
        self.sel, self.checked, self.items, self.editing = 0, set(), [], None
        for i, o in enumerate(options):
            row = tk.Frame(panel.frame, bg=C["bg"], cursor="hand2")
            row.pack(fill="x")
            lab = tk.Label(row, font=panel.f, bg=C["bg"], anchor="w", justify="left",
                           wraplength=panel.wrap)
            lab.pack(side="left", fill="x", expand=True)
            parts = [row, lab]
            desc = None
            if o.get("desc"):
                desc = panel.line(o["desc"], color=C["dim"], indent=5)
                parts.append(desc)
            for w in parts:
                w.bind("<Enter>", lambda e, i=i: self.hover(i))
                w.bind("<Button-1>", lambda e, i=i: self.click(i))
            self.items.append({"opt": o, "row": row, "lab": lab, "entry": None, "n": i + 1})
        panel.menu = self
        self.render()

    def prefix(self, i):
        o = self.opts[i]
        box = ""
        if self.multi and not o.get("submit") and not o.get("text"):
            box = "[✔] " if i in self.checked else "[ ] "
        return "%s %d. %s" % ("❯" if i == self.sel else " ", i + 1, box)

    def render(self):
        for i, it in enumerate(self.items):
            on = i == self.sel
            color = self.p.accent if on else C["fg"]
            if it["entry"] is not None:
                it["lab"].configure(text=self.prefix(i), fg=color)
                it["entry"].configure(fg=color, insertbackground=color)
            else:
                it["lab"].configure(text=self.prefix(i) + it["opt"]["label"], fg=color)

    def hover(self, i):
        if self.editing is None and i != self.sel:
            self.sel = i
            self.render()

    def move(self, step):
        self.sel = (self.sel + step) % len(self.items)
        self.render()

    def current_is_text(self):
        return bool(self.opts[self.sel].get("text"))

    def start_editing(self, first=""):
        it = self.items[self.sel]
        if it["entry"] is None:
            it["lab"].pack_configure(expand=False)
            e = self.p.tk.Entry(it["row"], font=self.p.f, bg=C["bg"], fg=self.p.accent, relief="flat",
                                bd=0, highlightthickness=0, insertbackground=self.p.accent)
            e.pack(side="left", fill="x", expand=True)
            it["entry"] = e
        self.editing = self.sel
        if first:
            it["entry"].insert("end", first)
        self.render()
        try:
            it["entry"].focus_force()
        except Exception:
            pass
        self.p.relayout()

    def stop_editing(self):
        i = self.editing
        self.editing = None
        if i is not None:
            it = self.items[i]
            if it["entry"] is not None and not it["entry"].get().strip():
                it["entry"].destroy()
                it["entry"] = None
                it["lab"].pack_configure(expand=True)
        self.p._take_keyboard()
        self.render()
        self.p.relayout()

    def typed(self, i=None):
        for j, it in enumerate(self.items):
            if (i is None or j == i) and it["entry"] is not None:
                return it["entry"].get().strip()
        return ""

    def click(self, i):
        self.sel = i
        if self.opts[i].get("text"):
            self.start_editing()  # clicking a text option means "let me type"
        else:
            self.activate(i)

    def activate_number(self, n):
        if 1 <= n <= len(self.items):
            self.sel = n - 1
            self.render()
            self.activate(n - 1)

    def activate(self, i):
        self.sel = i
        o = self.opts[i]
        if o.get("text"):
            txt = self.typed(i)
            if not txt and not o.get("optional"):
                self.start_editing()
                return
            self.on_pick(i, txt)
        elif self.multi and not o.get("submit"):
            self.checked ^= {i}
            self.render()
        else:
            self.on_pick(i, None)


# ------------------------------------------------------------------- passive toast
def show_note(kind, title, label, body):
    p = Panel(kind, label, interactive=False)
    p.line(title, color=p.accent, bold=True)
    p.blank()
    p.line(body or "Open the session to see details.")
    p.hint("")
    p.run(0 if STICKY.get(kind, True) else DONE_SECONDS)


def spawn_note(kind, title, label, body):
    """Show a passive toast from a detached process so the hook returns at once."""
    args = [sys.executable, os.path.abspath(__file__), "note", kind, title, label, body]
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if IS_WIN:
        pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.exists(pyw):
            args[0] = pyw
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    try:
        subprocess.Popen(args, **kw)
    except OSError:
        pass


def fallback_note(title, label, body):
    try:
        if IS_MAC:
            script = "display notification %s with title %s" % (json.dumps(body), json.dumps(title + " — " + label))
            subprocess.run(["osascript", "-e", script], timeout=5)
        elif not IS_WIN:
            subprocess.run(["notify-send", "--app-name=Claude Code", title + " — " + label, body], timeout=5)
    except Exception:
        pass


# --------------------------------------------------------------------- permission
def describe_tool(tool, ti):
    """(title, command block, description) as the terminal shows them."""
    if tool == "Bash":
        return "Bash command", ti.get("command", ""), ti.get("description", "")
    if tool == "PowerShell":
        return "PowerShell command", ti.get("command", ""), ti.get("description", "")
    if tool in ("Edit", "MultiEdit"):
        new = ti.get("new_string") or "\n".join(e.get("new_string", "") for e in ti.get("edits") or [])
        return "Edit file", ti.get("file_path", ""), clip_block(new, 6, 400)
    if tool == "Write":
        return "Create file", ti.get("file_path", ""), clip_block(ti.get("content", ""), 6, 400)
    if tool == "NotebookEdit":
        return "Edit notebook", ti.get("notebook_path", ""), ""
    if tool == "WebFetch":
        return "Fetch", ti.get("url", ""), ti.get("prompt", "")
    if tool == "WebSearch":
        return "Web search", ti.get("query", ""), ""
    if tool.startswith("mcp__"):
        parts = tool.split("__")
        server, name = (parts[1] if len(parts) > 1 else ""), (parts[2] if len(parts) > 2 else tool)
        return "Tool use", "%s - %s (MCP)\n%s" % (server, name, json.dumps(ti, ensure_ascii=False)), ""
    return "Tool use", "%s\n%s" % (tool, json.dumps(ti, ensure_ascii=False)), ""


def suggestion_text(suggestions):
    parts = []
    for s in suggestions:
        t = s.get("type")
        if t in ("addRules", "replaceRules"):
            rules = []
            for r in s.get("rules") or []:
                rc = r.get("ruleContent")
                rules.append("%s(%s)" % (r.get("toolName", ""), rc) if rc else r.get("toolName", ""))
            if rules:
                parts.append("don't ask again for " + ", ".join(rules))
        elif t == "setMode":
            parts.append("allow all edits during this session" if s.get("mode") == "acceptEdits"
                         else "switch to %s mode" % s.get("mode"))
        elif t == "addDirectories":
            parts.append("allow access to " + ", ".join(s.get("directories") or []))
    return "; ".join(parts) or "don't ask again"


def ask_permission(tool, tool_input, suggestions, label):
    """Returns the PermissionRequest decision dict, or None to leave it to Claude."""
    title, code, desc = describe_tool(tool, tool_input)
    p = Panel("permission", label, interactive=True)
    p.line(title, color=p.accent, bold=True)
    p.blank()
    p.line(clip_block(code), indent=2)
    if desc:
        p.line(desc, color=C["dim"], indent=2)
    p.blank()
    p.line("Do you want to proceed?")

    opts = [{"label": "Yes"}]
    if suggestions:
        opts.append({"label": "Yes, and " + suggestion_text(suggestions)})
    opts.append({"label": "No, and tell Claude what to do differently (esc)", "text": True, "optional": True})
    no_i = len(opts) - 1

    def pick(i, typed):
        if i == 0:
            p.finish({"behavior": "allow"})
        elif i == no_i:
            p.finish({"behavior": "deny",
                      "message": typed or "The user said no from the desktop toast."})
        else:
            p.finish({"behavior": "allow", "updatedPermissions": suggestions})

    Menu(p, opts, pick)
    p.on_escape = lambda: pick(no_i, "")
    p.hint("Enter to select · ↑/↓ to navigate · Esc to say no")
    return p.run(PROMPT_SECONDS)


# ------------------------------------------------------------------------ question
def ask_questions(questions, label, seconds=PROMPT_SECONDS):
    """AskUserQuestion, one question at a time. Returns {question: answer} or None."""
    p = Panel("permission", label, interactive=True)
    answers = {}

    def show(n):
        q = questions[n]
        p.clear()
        heads = []
        for j, other in enumerate(questions):
            mark = "✔" if j < n else "☐"
            heads.append("%s %s" % (mark, other.get("header") or "Question %d" % (j + 1)))
        p.line("   ".join(heads) if len(questions) > 1 else heads[0], color=p.accent, bold=True)
        p.blank()
        p.line(q.get("question", ""), bold=True)
        p.blank()
        multi = bool(q.get("multiSelect"))
        opts = [{"label": o.get("label", ""), "desc": o.get("description")} for o in q.get("options") or []]
        opts.append({"label": "Type something.", "text": True, "optional": multi})
        if multi:
            opts.append({"label": "Submit", "submit": True})
        n_choices = len(opts) - (2 if multi else 1)

        def pick(i, typed):
            if multi:
                chosen = [opts[j]["label"] for j in sorted(menu.checked) if j < n_choices]
                extra = typed if typed else menu.typed()
                if extra:
                    chosen.append(extra)
                if not chosen:
                    return  # nothing ticked yet
                answers[q.get("question", "")] = ", ".join(chosen)
            else:
                answers[q.get("question", "")] = typed if typed else opts[i]["label"]
            if n + 1 < len(questions):
                show(n + 1)
            else:
                p.finish(dict(answers))

        menu = Menu(p, opts, pick, multi=multi)
        p.hint("Enter to select · ↑/↓ to navigate · Esc to cancel" if not multi
               else "Space to toggle · Enter on Submit · Esc to cancel")
        if p.root.winfo_viewable():
            p.relayout()

    show(0)
    return p.run(seconds)


# ---------------------------------------------------------------------------- plan
def ask_plan(plan, label):
    """Returns ("allow", None), ("deny", feedback) or None."""
    p = Panel("plan", label, interactive=True)
    p.line("Ready to code?", color=p.accent, bold=True)
    p.blank()
    p.line("Here is Claude's plan:")
    p.blank()
    p.line(clip_block(plan, 14, 900), indent=2)
    p.blank()
    p.line("Would you like to proceed?")
    opts = [{"label": "Yes"},
            {"label": "No, keep planning (type what to change)", "text": True, "optional": True}]
    Menu(p, opts, lambda i, typed: p.finish(("allow", None) if i == 0 else ("deny", typed or "")))
    p.hint("Enter to select · ↑/↓ to navigate · Esc to cancel")
    return p.run(PROMPT_SECONDS)


# ---------------------------------------------------------------------------- hook
def emit(obj):
    sys.stdout.write(json.dumps(obj))


def handle_hook():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    if os.path.exists(OFF_FILE):
        return
    if watching_session(data):
        return  # they're looking at this session: Claude asks there as usual
    event = data.get("hook_event_name")
    tool = data.get("tool_name") or ""
    tool_input = data.get("tool_input") or {}
    label = session_label(data)
    global HANDBACK_DATA
    HANDBACK_DATA = data

    if event == "PermissionRequest":
        if tool in ("AskUserQuestion", "ExitPlanMode"):
            return  # handled by the PreToolUse toasts below
        decision = ask_permission(tool, tool_input, data.get("permission_suggestions") or [], label)
        if decision:
            emit({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}})
        return

    if event == "PreToolUse" and tool == "AskUserQuestion":
        questions = tool_input.get("questions") or []
        answers = ask_questions(questions, label) if questions else None
        if answers:
            emit({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": "Answered from the desktop toast",
                "updatedInput": dict(tool_input, answers=answers),
            }})
        return

    if event == "PreToolUse" and tool == "ExitPlanMode":
        result = ask_plan(tool_input.get("plan") or "", label)
        if result and result[0] == "allow":
            emit({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": "Plan approved from the desktop toast",
                "updatedInput": tool_input,
            }})
        elif result:
            emit({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "The user wants to keep planning. "
                + (("Their feedback: " + result[1]) if result[1] else "Ask what to change."),
            }})
        return

    if event == "Notification":
        if data.get("notification_type") not in ("elicitation_dialog", "elicitation_url_dialog",
                                                 "agent_needs_input"):
            return
        spawn_note("input", "Input needed", label, tidy(data.get("message")))
    elif event == "Stop":
        spawn_note("done", "Claude finished", label, tidy(data.get("last_assistant_message")))
    elif event == "StopFailure":
        spawn_note("error", "Claude hit an error", label,
                   tidy(data.get("error") or data.get("message") or "The turn ended because of an API error."))


# ----------------------------------------------------------------------------- cli
def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "hook":
        try:
            handle_hook()
        except Exception:
            pass  # never break Claude; the prompt shows in the session as usual
        return 0
    if cmd == "note":  # internal: detached passive toast
        kind, title, label, body = (sys.argv[2:6] + [""] * 4)[:4]
        try:
            show_note(kind, title, label, body)
        except Exception:
            fallback_note(title, label, body)
        return 0
    if cmd == "off":
        os.makedirs(os.path.dirname(OFF_FILE), exist_ok=True)
        open(OFF_FILE, "w").close()
    elif cmd == "on":
        if os.path.exists(OFF_FILE):
            os.remove(OFF_FILE)
    elif cmd in ("always", "auto"):
        os.makedirs(os.path.dirname(ALWAYS_FILE), exist_ok=True)
        if cmd == "always":
            open(ALWAYS_FILE, "w").close()
        elif os.path.exists(ALWAYS_FILE):
            os.remove(ALWAYS_FILE)
    elif cmd == "focus":  # debug: what the toaster thinks right now
        print("focused window:", focused_window())
        print("idle seconds:  ", idle_seconds())
        print("parent pids:   ", parent_pids())
        return 0
    elif cmd == "test":
        spawn_note("done", "Claude finished", "demo · terminal · ab12", "Sample: closes by itself in 8 seconds.")
        time.sleep(0.5)
        print("permission ->", json.dumps(ask_permission(
            "Bash", {"command": "npm test -- --watch=false", "description": "Run the test suite"},
            [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "npm test:*"}],
              "behavior": "allow", "destination": "localSettings"}], "toaster test")))
        print("question   ->", json.dumps(ask_questions([{
            "question": "Which database should the new service use?", "header": "Database",
            "multiSelect": False,
            "options": [{"label": "PostgreSQL", "description": "Relational, strong consistency"},
                        {"label": "MongoDB", "description": "Document store, flexible schema"}]}],
            "toaster test", 180)))
        print("plan       ->", json.dumps(ask_plan("1. Add login endpoint\n2. Write tests\n3. Update docs",
                                                   "toaster test")))
        return 0
    elif cmd != "status":
        print(__doc__.strip())
        return 2
    print("Claude toasts: " + ("OFF" if os.path.exists(OFF_FILE) else "ON")
          + (", always shown" if os.path.exists(ALWAYS_FILE)
             else ", skipped while you're looking at the session"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
