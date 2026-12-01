# inboxview

[![CI](https://github.com/BDSchenck/inboxview/actions/workflows/ci.yml/badge.svg)](https://github.com/BDSchenck/inboxview/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)
[![mypy strict](https://img.shields.io/badge/mypy-strict-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

**A terminal readout of who is waiting on you in a folder of mail, with the evidence for every decision.**

Runs on Windows and Linux. Alpha; macOS is untested.

<img src="docs/demo.svg" width="100%" alt="A terminal in two halves. On the left, a scripted session called inboxmanager is asked about Elena's message, finds and explains it, asks permission to draft a reply, and warns that Greta's message about bank details looks suspicious. On the right, the inboxview readout lists who needs you, what was cleared, recent activity and today's counts.">

<sub>The Claude Code session is simulated and scripted, the mail is synthetic, and the inboxview output is real. [Still picture](docs/screenshot.svg).</sub>

## Results

| | Right class |
|---|---|
| Always "reply" | 7/25 |
| Rules | 21/25 |
| Claude Haiku, with the rules' floor | 21/25, then 22/25 |

25 synthetic development conversations. The rules give the same answer every time; Claude was run twice, and
both are shown. The labels were written by one model and
checked by another. The set has been looked at since, so it is not held out. All 3 suspicious cases
were missed by both. A held-out set exists. It has not been run. `inboxview eval` prints the rules'
numbers, the intervals and every failure.

## Try it

```
pipx install "git+https://github.com/BDSchenck/inboxview.git@v0.1.0"
inboxview --demo
inboxview --demo --with-manager
```

The demo is offline. It needs no mailbox and no Claude. For your own mail, export some messages as
`.eml` files into one folder, and give the folder and your address. A Maildir works too.

```
inboxview --mailbox PATH --me you@example.org
inboxview explain c --mailbox PATH --me you@example.org
```

Every command and option is in [docs/USAGE.md](docs/USAGE.md). Python 3.10 or newer; the only
dependency is Rich.

## What it shows

- **NEEDS YOU**: a person is waiting for an answer (`reply`) or a decision (`decide`). The yellow
  line quotes the request.
- **CLEARED**: everything else, grouped by reason. Each row names who decided. Nothing is deleted.
- **ACTIVITY** and **TODAY**: the latest decisions, and counts for the day.

Each conversation keeps a letter. `explain c` shows the quoted words behind a decision, and `done c`
and `show c` overrule it. `ask` answers from quoted messages, or says that it could not. `draft` writes a
reply as text. Rules decide unless you ask for Claude.

## inboxmanager

`inboxview manager` opens a Claude Code session in this terminal, with the readout beside it. You can
name a person or a letter, as in "catch me up on Elena's message". It may run `inboxview list` and `inboxview explain LETTER` without
asking, and Claude Code asks you before any other inboxview command. Claude Code also runs some
read-only shell commands unasked. inboxmanager is experimental, and has
not yet been tested by hand in an interactive session.

## Privacy

inboxview runs on your machine, reads a local folder, and never sends mail. The rules and the demo are
offline. `triage --backend claude` and `eval --backend claude`, `ask`, and `draft` without `--body` run
your own `claude` command, which sends Anthropic message text, addresses, subjects and dates under your
own account. `triage` sends the conversations that only the rules have judged, `ask` up to eight that
match your words, `draft` the one you name, and `eval` only synthetic mail. `manager` sends what its
commands print and what you type. Details: [what leaves your machine](docs/USAGE.md#what-leaves-your-machine)
and [SECURITY.md](SECURITY.md).

## Limits

- Alpha. Three model-run reviews each ended in "hold". Their reported blockers were then worked on.
  The fixes after the last review were not re-reviewed.
- The held-out set was not run. The labels are models', and the numbers say little about your mail.
- macOS is untested. The manager session was not tried by hand.
- A lookalike of anyone else's domain, such as a supplier's, is not marked `suspicious`.
- `draft` will address it like any other sender. Check the address before you send.
- From and Date headers are claims. The `suspicious` flag covers little: lookalikes of your own
  domains, your own domain in the name of an outside sender, an internal sender with an outside
  Reply-To, and some requests from or to an address that cannot be used safely. Mailing lists that
  put your domain in the name are flagged too.
- A strict parser refuses some sloppy but harmless From headers, and counts them.
- `ask` is a word search and can miss. Finding nothing is not proof that there is nothing.
- A quote proves that words are in a message, not what they mean. Claude can quote correctly and
  still be wrong.
- The rules know English request phrases and plain-text bodies. HTML and attachments are not read.
- This is a new version of an earlier private tool by the same author. Most of it was written by
  Claude.

All of them, with the detail: [docs/USAGE.md](docs/USAGE.md#limits).
