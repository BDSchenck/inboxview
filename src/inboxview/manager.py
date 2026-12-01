"""``inboxview manager``: a Claude Code session named inboxmanager, with the readout beside it.

Adapted and simplified from agentview's manager.py (MIT, Copyright (c) 2026 Bryson Schenck).

The session gets an empty folder of its own, no settings, hooks, MCP servers or memory of the owner's
or of any project, and a mailbox that INBOXVIEW_LOCKED keeps its commands from exchanging for
another: with it set, cli.py is to refuse every option that would change the mailbox. The mail it
reads is untrusted, so only ``inboxview list`` and ``inboxview explain LETTER`` are allowed in
advance. Those are exact commands: a rule ending in a wildcard would also admit any option added
after it. Claude Code decides the rest. It runs a few read-only shell commands without asking
whatever is set here, and settings managed by an organisation still apply. Every process starts
from an argument list. Windows runs a ``.cmd`` wrapper through cmd.exe even so, so a command with
anything in it that cmd.exe would interpret is refused. The tmux branch has not been run.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Mapping, Sequence
from importlib.resources import as_file, files
from pathlib import Path
from tempfile import TemporaryDirectory

from inboxview.claude import child_env, find_claude
from inboxview.render import safe

UNAVAILABLE = 3
NAME = "inboxmanager"
# Every letter up to zz, spelled out. A conversation past those is asked about.
_ONE = "abcdefghijklmnopqrstuvwxyz"
LETTERS = (*_ONE, *(first + second for first in _ONE for second in _ONE))
ALLOWED = ("Bash(inboxview list)", *(f"Bash(inboxview explain {each})" for each in LETTERS))
SETTINGS: dict[str, object] = {
    "permissions": {
        "allow": list(ALLOWED),
        "defaultMode": "default",
        "disableBypassPermissionsMode": "disable",
    },
    "disableAllHooks": True,
    "autoMemoryEnabled": False,
}
# Memory files are also looked for in every folder above the one a session starts in.
ISOLATED = {
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
}
NOTICE = (
    "Claude sees what this session reads: `inboxview explain` gives it the sender, subject and "
    "quoted evidence of one conversation, and the address a draft would go to, not its message "
    "bodies, and `inboxview list` the letter, who with the address, class, age, subject and "
    "suspicious mark of all of them. `inboxview ask` "
    "gives it claims with the quotes behind them, or says `an answer may be there, but it could not "
    "be checked`, with letters, or `no answer found in the N conversations read, of M`, with what "
    "was not read and that this is not proof that there is none."
)

_BATCH_UNSAFE = re.compile(r'["%!^&|<>\r\n]')
_POWERSHELL_PLAIN = re.compile(r"[A-Za-z0-9_\-./:\\=@]+")


def view_command(python: str, mailbox: Path, me: Sequence[str], state: Path) -> list[str]:
    """The readout for this mailbox. A new pane may not have our environment, so all is given."""
    command = [python, "-m", "inboxview", "--watch", "--mailbox", str(mailbox)]
    for address in me:
        command += ["--me", address]
    return [*command, "--state-dir", str(state)]


def claude_command(claude: str, brief: Path, settings: Path) -> list[str]:
    return [
        claude,
        *("-n", NAME),
        *("--setting-sources", "", "--strict-mcp-config"),
        *("--settings", str(settings)),
        *("--permission-mode", "default"),
        *("--tools", "Bash"),
        *("--append-system-prompt-file", str(brief)),
    ]


def environment(
    env: Mapping[str, str], mailbox: Path, me: Sequence[str], state: Path, program: str
) -> dict[str, str]:
    """What the session has, and so every command that it runs.

    The same stripping as for a single question: no API keys, other providers, gateways or
    telemetry, so mail goes to Claude under the owner's own sign-in and nowhere else. What that
    sign-in needs is kept: the home folder, CLAUDE_CONFIG_DIR, and CLAUDE_CODE_OAUTH_TOKEN where
    that is how they signed in. Without it Claude Code could not start on their account. The rest
    of the environment stays for the locale and the terminal. PATH starts with the folder of
    ``program``, the inboxview that was checked, so the session finds that one from wherever it is.
    Ours is added last.
    """
    ours = {
        "INBOXVIEW_MAILBOX": str(mailbox),
        "INBOXVIEW_ME": ",".join(me),
        "INBOXVIEW_STATE_DIR": str(state),
        "INBOXVIEW_LOCKED": "1",
    }
    if os.name == "nt":
        # Or cmd.exe looks in the folder it is in before it looks at PATH.
        ours["NoDefaultCurrentDirectoryInExePath"] = "1"
    first = os.path.dirname(program)
    path = [first, *(str(folder) for folder in _folders(env) if str(folder) != first)]
    return {**child_env(env), **ISOLATED, **ours, "PATH": os.pathsep.join(path)}


def find_program(name: str, env: Mapping[str, str]) -> str | None:
    """An absolute path from PATH, by the rule find_claude has: never the current folder's."""
    windows = os.name == "nt"
    names = [name + x for x in (".com", ".exe", ".bat", ".cmd")] if windows else [name]
    for folder in _folders(env):
        for path in (str(folder / each) for each in names):
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None


def _folders(env: Mapping[str, str]) -> list[Path]:
    """The entries of PATH that name one folder wherever they are used, and not the current one."""
    entries = env.get("PATH", "").split(os.pathsep)
    folders = [Path(entry.strip('"') if os.name == "nt" else entry) for entry in entries]
    return [folder for folder in folders if folder.is_absolute() and not _is_current(folder)]


def _is_current(folder: Path) -> bool:
    try:
        return os.path.samefile(folder, os.curdir)
    except (OSError, ValueError):
        return False  # an entry that does not exist, or no current folder


def split_commands(
    env: Mapping[str, str], folder: Path, view: Sequence[str]
) -> tuple[str, list[list[str]]] | None:
    """How to open ``view`` in the right half here, as (terminal name, commands)."""
    tmux, wt = find_program("tmux", env), find_program("wt", env)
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
    claude = find_claude()
    if claude is None:
        return _fail(
            "the claude command is not on PATH; Claude Code has to be installed", UNAVAILABLE
        )
    inboxview = find_program("inboxview", env)
    if inboxview is None:
        return _fail(
            "the inboxview command is not on PATH, where the session looks for it", UNAVAILABLE
        )
    # Before anything is opened: if the environment cannot be stripped, nothing starts.
    session = environment(env, mailbox, me, state, inboxview)
    with (
        as_file(files("inboxview") / "INBOXMANAGER.md") as brief,
        _folder("inboxmanager-") as empty,
        _folder("inboxmanager-settings-") as apart,
    ):
        settings = Path(apart, "settings.json")
        settings.write_text(json.dumps(SETTINGS), encoding="utf-8")
        command = claude_command(claude, brief, settings)
        if batch_file_unsafe(command):
            return _fail(
                "claude is a batch file here, and a path it needs has a character special to cmd.exe",
                UNAVAILABLE,
            )
        _open_view(view_command(sys.executable, mailbox, me, state), split, env)
        print(NOTICE)
        print(f"{NAME} opens in this terminal now.", flush=True)
        try:
            process = subprocess.Popen(command, cwd=empty, env=session)
        except OSError:
            return _fail("Claude Code could not be started", UNAVAILABLE)
        return _wait(process)


def _folder(prefix: str) -> TemporaryDirectory[str]:
    return TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True)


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
            print(f"inboxview manager: no {terminal} pane could be opened.")
    if not opened:
        print("To see the readout, run this in a second terminal:")
        print("  " + safe(display_command(["inboxview", *view[3:]])))
