# Claude Notification Toaster

Toasts in the bottom-left corner of your screen (next to the dock) for every Claude Code session on the machine, in VS Code and in the terminal. You can approve permissions, answer questions and approve plans **on the toast**, without switching to the session.

Works on **Linux** (X11, and GNOME on Wayland), **Windows** and **macOS**. It needs only Python 3 with Tkinter, which comes with the standard Python installers.

| When Claude… | Toast | You can |
| --- | --- | --- |
| needs a permission | **Allow this bash command?** (or the matching title for other tools), the command and its description | `1 Yes` · `2 Yes, and don't ask again for …` · `3 No` · a **Tell Claude what to do instead** field |
| asks a question | The question's header, the question and numbered options | Pick an option, or type your own answer in **Type something else…** Questions with several parts are asked one at a time, and multi-choice questions use `[ ]` tick-boxes plus `Submit`. |
| finishes planning | **Ready to code?** with the plan | `1 Yes` · `2 No, keep planning` · a **Tell Claude what to change** field |
| needs other input | **Input needed** | Stays until you close it |
| finishes a turn | **Claude finished**, with the start of its reply | Closes after 8 seconds |
| stops on an API error | **Claude hit an error** | Stays until you close it |

**Toasts only show when you're not looking at that session.** If the session's window (its VS Code window or terminal) is in front of you and you've used the keyboard or mouse in the last minute, there's no toast and Claude asks in the session as usual. If you're in another window, or have been idle for a minute or more, you get the toast. To get a toast every time, run `claude_toast.py always`; to go back to the default, run `claude_toast.py auto`.

How the toaster knows which window is in front:
- **Windows and macOS:** the system tells it. On macOS, the first time it may ask to allow your terminal or editor to control "System Events".
- **GNOME:** `install.py` adds a tiny GNOME Shell extension, `claude-toaster@local`, because GNOME on Wayland doesn't tell apps which window is focused. **Log out and back in once after installing.** Until then the toaster can't see which window is in front, so it goes by activity alone: no toasts while you're using the computer, and toasts once you've been idle for a minute.
- **Other Linux desktops:** works on X11. On non-GNOME Wayland it can't tell, so toasts always show.

Every toast shows where it came from, for example `api · VS Code · ef56`: the project folder, VS Code or terminal, and the session's short ID. Toasts from several sessions stack upwards from the corner. If you switch to the session while its prompt toast is open, the toast closes by itself and the prompt shows in the session, so you can answer it there.

**Using a toast**
- **Keyboard:** `1`–`9` picks an option, `↑`/`↓` moves, `Enter` selects and `Esc` cancels. On a permission toast, `Esc` means No.
- **Mouse:** click works everywhere. On GNOME Wayland the keyboard may not reach the toast until you click on it once.
- **"Answer in Claude"** or **✕** closes the toast and the prompt shows in the session as usual.
- **If you ignore a prompt toast for 9 minutes**, it closes and the prompt goes back to the session.

## Install

You need Claude Code, logged in, and Python 3.8 or later with Tkinter.

**Linux**
```bash
sudo apt install python3-tk        # only if Tkinter is missing (Fedora: python3-tkinter)
python3 install.py
```

**Windows** (PowerShell, inside this folder)
```powershell
py install.py
```
Use Python from [python.org](https://www.python.org/downloads/windows/), which includes Tkinter. If `py` isn't found, run `python install.py`.

**macOS**
```bash
python3 install.py
```

Then **start a new Claude Code session**; sessions that were already open may need a restart. To see every kind of toast, run:
```bash
python3 ~/.claude/toaster/claude_toast.py test        # Windows: py %USERPROFILE%\.claude\toaster\claude_toast.py test
```

## What install.py does

1. Copies `claude_toast.py` to `~/.claude/toaster/` (on Windows, `%USERPROFILE%\.claude\toaster\`).
2. Backs up `~/.claude/settings.json` to `~/.claude/backups/`.
3. Adds hooks that run that copy with the same Python you ran the installer with:
   - `PermissionRequest`: permission toast. It waits for your click, with a 600-second timeout.
   - `PreToolUse` for `AskUserQuestion` and `ExitPlanMode`: question and plan toasts, with the same 600-second timeout.
   - `Notification` for `elicitation_dialog`, `elicitation_url_dialog` and `agent_needs_input`: "Input needed".
   - `Stop` and `StopFailure`: finished and error toasts. These return at once.

It only adds or removes hook entries that point at `claude_toast.py`. Your other settings and hooks are left as they are, and re-running it is safe; it updates the copy and the hooks. If you move Python or reinstall it, run `install.py` again.

## Pause, resume, remove

```bash
python3 ~/.claude/toaster/claude_toast.py off      # pause toasts for every session
python3 ~/.claude/toaster/claude_toast.py on       # resume
python3 ~/.claude/toaster/claude_toast.py status
python3 ~/.claude/toaster/claude_toast.py always   # toast even while you're looking at the session
python3 ~/.claude/toaster/claude_toast.py auto     # default: skip it while you're looking
python3 ~/.claude/toaster/claude_toast.py focus    # show what the focus check sees (troubleshooting)
python3 install.py --uninstall                     # remove hooks, files and the GNOME helper
```

## Good to know

- **Prompts wait for the toast.** While a permission, question or plan toast is open, Claude waits for it:
  - In the terminal, the prompt shows in the session only after you choose "Answer in Claude" or close the toast.
  - In the VS Code panel, the panel prompt can also show at the same time, and whichever you answer first wins.
- **Auto mode:** when your permission mode approves a tool by itself, no permission toast appears, because nothing is asked.
- **Some sessions don't show toasts:** sessions started with `--bare` skip hooks.
- **Screen position:** the toast uses the screen area outside the taskbar or dock: on Windows from the system, on Linux from the window manager, and on macOS it estimates the menu bar and dock.
- **No desktop** (SSH or headless): question and permission prompts fall back to the session. Linux uses `notify-send` and macOS uses Notification Center for the passive toasts.
