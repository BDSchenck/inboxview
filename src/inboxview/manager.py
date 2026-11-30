"""``inboxview manager``: a Claude Code session named inboxmanager, with the readout beside it.

Adapted and simplified from agentview's manager.py (MIT, Copyright (c) 2026 Bryson Schenck).

The session runs in the mailbox's parent folder with INBOXMANAGER.md appended to its system prompt.
It reads mail that other people wrote, so it has one tool and no MCP, and only inboxview's reading
commands are allowed in advance: Claude Code asks the owner about everything else. Every process
starts from an argument list. Windows runs a ``.cmd`` wrapper through cmd.exe even so, so a command
with anything in it that cmd.exe would interpret is refused. The tmux branch has not been run.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from importlib.resources import as_file, files
from pathlib import Path

from inboxview.render import safe

UNAVAILABLE = 3
NAME = "inboxmanager"
ALLOWED = ("Bash(inboxview --json)", "Bash(inboxview explain:*)")

_BATCH_UNSAFE = re.compile(r'["%!^&|<>\r\n]')
_POWERSHELL_PLAIN = re.compile(r"[A-Za-z0-9_\-./:\\=@]+")


def view_command(python: str, mailbox: Path, me: Sequence[str], state: Path) -> list[str]:
    """The readout for this mailbox. A new pane may not have our environment, so all is given."""
    command = [python, "-m", "inboxview", "--watch", "--mailbox", str(mailbox)]
    for address in me:
        command += ["--me", address]
    return [*command, "--state-dir", str(state)]


def claude_command(claude: str, brief: Path) -> list[str]:
    return [
        claude,
        *("-n", NAME),
        *("--setting-sources", "project", "--strict-mcp-config"),
        *("--permission-mode", "default"),
        *("--tools", "Bash"),
        *("--allowedTools", *ALLOWED),
        *("--append-system-prompt-file", str(brief)),
    ]


def environment(
    env: Mapping[str, str], mailbox: Path, me: Sequence[str], state: Path
) -> dict[str, str]:
    """What lets the session run ``inboxview explain c`` and nothing longer."""
    ours = {
        "INBOXVIEW_MAILBOX": str(mailbox),
        "INBOXVIEW_ME": ",".join(me),
        "INBOXVIEW_STATE_DIR": str(state),
    }
    return {**env, **ours}


def split_commands(
    env: Mapping[str, str], folder: Path, view: Sequence[str]
) -> tuple[str, list[list[str]]] | None:
    """How to open ``view`` in the right half here, as (terminal name, commands)."""
    tmux, wt = shutil.which("tmux"), shutil.which("wt")
    if env.get("TMUX") and tmux:
        pane = [tmux, "split-window", "-h", "-d", "-l", "50%", "-c", str(folder)]
        return "tmux", [[*pane, shlex.join(view)]]
    if env.get("WT_SESSION") and wt:
        pane = ["split-pane", "-V", "--size", "0.5", "-d", str(folder), *view]
        # Windows Terminal takes a bare ; in any argument as the start of another command.
        return "Windows Terminal", [
            [wt, "-w", "0", *(part.replace(";", "\\;") for part in pane)],
            [wt, "-w", "0", "move-focus", "left"],
        ]
    return None


def batch_file_unsafe(command: Sequence[str]) -> bool:
    """Whether this runs a Windows batch file with a part that cmd.exe would interpret."""
    batch = command[0].lower().endswith((".cmd", ".bat"))
    return batch and any(_BATCH_UNSAFE.search(part) for part in command)


def display_command(command: Sequence[str], *, windows: bool = os.name == "nt") -> str:
    """A command line safe to paste into PowerShell on Windows, and a POSIX shell elsewhere."""
    if not windows:
        return shlex.join(command)
    quoted = [
        part if _POWERSHELL_PLAIN.fullmatch(part) else "'" + part.replace("'", "''") + "'"
        for part in command
    ]
    return ("& " if quoted[0] != command[0] else "") + " ".join(quoted)


def launch(
    mailbox: Path, me: Sequence[str], state: Path, *, env: Mapping[str, str], split: bool = True
) -> int:
    """Open the readout, run Claude Code here until it ends, and return its exit code."""
    if not mailbox.is_dir():
        return _fail("that mailbox is not a folder", 1)
    claude = shutil.which("claude")
    if claude is None:
        return _fail("the claude command was not found; install Claude Code first", UNAVAILABLE)
    if shutil.which("inboxview") is None:
        return _fail("the inboxview command is not on PATH, and the session needs it", UNAVAILABLE)
    # Given absolutely, so that nothing in the folder it starts in can stand in for it.
    claude = os.path.abspath(claude)
    with as_file(files("inboxview") / "INBOXMANAGER.md") as brief:
        command = claude_command(claude, brief)
        if batch_file_unsafe(command):
            return _fail(
                "claude is a batch file, and a path here has characters cmd.exe would interpret",
                UNAVAILABLE,
            )
        _open_view(view_command(sys.executable, mailbox, me, state), split, env)
        print(f"Starting {NAME} here.", flush=True)
        try:
            process = subprocess.Popen(
                command, cwd=mailbox.parent, env=environment(env, mailbox, me, state)
            )
        except OSError:
            return _fail("Claude Code could not be started", UNAVAILABLE)
        return _wait(process)


def _fail(message: str, code: int) -> int:
    print(f"inboxview manager: {safe(message)}", file=sys.stderr)
    return code


def _wait(process: subprocess.Popen[bytes]) -> int:
    """Wait for Claude Code. Ctrl+C is its to handle, and never a reason to end it."""
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            continue


def _open_view(view: list[str], split: bool, env: Mapping[str, str]) -> None:
    # python -m imports from the folder it starts in, so that must not be one that mail reaches.
    found = split_commands(env, Path(view[0]).parent, view) if split else None
    opened = False
    if found is not None:
        terminal, commands = found
        try:
            opened = subprocess.run(commands[0], check=False, timeout=15).returncode == 0
            for extra in commands[1:]:
                if opened:
                    subprocess.run(extra, check=False, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass
        if not opened:
            print(f"inboxview manager: could not open a {terminal} pane.")
    if not opened:
        print("For the readout, open another terminal and run:")
        print("  " + safe(display_command(["inboxview", *view[3:]])))
