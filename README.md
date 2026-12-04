# inboxview

[![CI](https://github.com/BDSchenck/inboxview/actions/workflows/ci.yml/badge.svg)](https://github.com/BDSchenck/inboxview/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)
[![mypy strict](https://img.shields.io/badge/mypy-strict-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

**See who is waiting on you. inboxview reads a folder of email in your terminal, sorts out the
conversations that need a reply or a decision, and quotes the sentence that made it think so.**

Runs on Windows and Linux. Alpha; macOS is untested.

<img src="docs/demo.svg" width="100%" alt="A terminal in two halves. On the right, the inboxview readout lists who needs you, what was cleared, recent activity and today's counts. First the highlight moves down the list to Elena Sorensen's row, her message opens with the request it rests on, and it closes again. Then, on the left, a scripted session called inboxmanager is asked about Elena's message, finds and explains it, asks permission to draft a reply, and warns that Greta's message about bank details looks suspicious.">

<sub>The Claude Code session is simulated and scripted, the mail is synthetic, and the inboxview output is real. [Still picture](docs/screenshot.svg).</sub>

## Install

You need Python 3.10 or newer and [pipx](https://pipx.pypa.io) or [uv](https://docs.astral.sh/uv/).

```
pipx install "git+https://github.com/BDSchenck/inboxview.git"
# or
uv tool install "git+https://github.com/BDSchenck/inboxview.git"
```

Then try it. The demo is offline and needs no mailbox, account or API key:

```
inboxview --demo                  # print the readout once
inboxview --demo --watch          # explore it: arrows select, Enter explains, q quits
inboxview --demo --with-manager   # play the animation above
```

## Use it on your own mail

**1. Put some mail in a folder.** inboxview reads a folder of `.eml` files, or a Maildir. It does not
log in to your account. It reads up to 2,000 messages and 32 MB, so start with recent mail.

- **One message at a time:** many mail programs can save or download a message as an `.eml` file.
- **Many at once:** if your mail program exports an `.mbox` file, as Google Takeout does for a Gmail
  label, this turns it into a folder called `mymail`:

  ```
  python -c "import mailbox, pathlib; box = mailbox.mbox('export.mbox'); out = pathlib.Path('mymail'); out.mkdir(); [(out / f'{i:06}.eml').write_bytes(box.get_bytes(k)) for i, k in enumerate(box.keys())]"
  ```

**2. Say where it is and who you are.** Use every address you receive mail at, separated by commas.

```bash
# Linux
export INBOXVIEW_MAILBOX=~/mymail INBOXVIEW_ME=you@example.org
```

```powershell
# Windows PowerShell
$env:INBOXVIEW_MAILBOX = "$HOME\mymail"; $env:INBOXVIEW_ME = "you@example.org"
```

**3. Look.**

```
inboxview            # one look
inboxview --watch    # full screen: arrows select, Enter explains, q quits
```

## Commands

| Command | What it does | Uses Claude? |
|---|---|:---:|
| `inboxview` | Show who needs you and what was cleared | no |
| `inboxview list` | One line per conversation | no |
| `inboxview explain c` | Show why conversation `c` is where it is | no |
| `inboxview done c` / `show c` | Overrule it: clear `c`, or bring it back | no |
| `inboxview draft c --body "..."` | Write a reply in your words, as text | no |
| `inboxview draft c` | Have Claude word the reply | yes |
| `inboxview ask "..."` | Answer a question with checked quotes, or say it could not | yes |
| `inboxview triage --backend claude` | Let Claude judge what only the rules have judged | yes |
| `inboxview manager` | Open a Claude Code session beside the readout | yes |

Commands marked "yes" need [Claude Code](https://claude.com/claude-code) installed and signed in. Every
option is in [docs/USAGE.md](docs/USAGE.md).

## What it shows

- **NEEDS YOU**: a person is waiting for an answer (`reply`) or a decision (`decide`). The yellow
  line quotes the request.
- **CLEARED**: everything else, grouped by reason. Each row names who decided. Nothing is deleted.
- **ACTIVITY** and **TODAY**: the latest decisions, and counts for the day.

Each conversation keeps its own letter, so you can refer to it in a command.

## inboxmanager

`inboxview manager` starts a Claude Code session with a [brief](src/inboxview/INBOXMANAGER.md) on the
tool. You can name a person or a letter, as in *"catch me up on Elena's message"*. It may run
`inboxview list` and `inboxview explain LETTER` without asking, and Claude Code asks you before any
other inboxview command. Claude Code also runs some read-only shell commands unasked. inboxmanager is
experimental, and has not yet been tested by hand in an interactive session.

## How it works

```mermaid
flowchart LR
  M[".eml folder or Maildir"] --> P[Parse and thread]
  P --> R[Rules]
  R --> S[(Snapshot)]
  R -. only if you ask .-> C[Your claude command]
  C -. quotes checked in code .-> S
  S --> T[Terminal readout]
  S --> J["--json"]
```

- **Rules first.** Deterministic rules sort everything offline. Claude is optional.
- **Claude has to show its evidence.** When it judges a conversation or answers a question, a quote that
  is not in the mail is rejected by code. It cannot clear a direct question that the rules protect.
- **It only reads.** inboxview has no code for sending mail, and never writes to your mailbox. A draft's
  recipient comes from the headers, never from the model.

## Privacy

inboxview runs on your machine and never sends mail. The rules and the demo are offline.
`triage --backend claude`, `eval --backend claude`, `ask`, `draft` without `--body`, and `manager` run your
own `claude` command, which sends what they use to Anthropic under your own account. Exactly what each
one sends: [what leaves your machine](docs/USAGE.md#what-leaves-your-machine). What to trust, and what
not to: [SECURITY.md](SECURITY.md).

## How accurate is it?

On 25 made-up test conversations, the rules alone:

- showed **10 of the 12** that needed a person, and missed 2;
- cleared **11 of the 13** that didn't, and showed 2 for nothing;
- flagged **0 of 3** suspicious messages. Don't rely on it to catch phishing.

That is a small test set that was looked at during development, so it says little about your mail.
`inboxview eval` reruns it. The method, the numbers with Claude and what they don't show are in
[docs/EVALUATION.md](docs/EVALUATION.md).

## Limits

- Alpha. Three model-run reviews each ended in "hold". Their reported blockers were then worked on.
  The fixes after the last review were not re-reviewed.
- It reads English and plain text. HTML and attachments are not read.
- A lookalike of anyone else's domain, such as a supplier's, is not marked `suspicious`.
- `draft` will address it like any other sender. Check the address before you send.
- `ask` is a word search and can miss. A quote proves that words are in a message, not what they mean.
- This is a new version of an earlier private tool by the same author. Most of it was written by
  Claude.

The full list: [docs/USAGE.md](docs/USAGE.md#limits). Licensed under the [MIT license](LICENSE).
