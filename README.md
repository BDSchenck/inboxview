# inboxview

A terminal readout of who is waiting on you in a mailbox.

**Alpha.** It reads a folder of `.eml` files or a Maildir, decides which conversations need you,
and shows the evidence for every decision. Deterministic rules decide unless you ask for Claude. It
never sends mail and never writes to the mailbox.

## Try it

```
pip install .
inboxview --demo
inboxview eval
```

`--demo` shows a synthetic mailbox: an invented company, invented people, a fixed clock. Neither
command needs Claude or a mailbox of yours.

## Use it

```
inboxview --mailbox PATH --me you@example.org     the readout, by the rules
inboxview triage [--backend rules|claude|replay]  the same, judging what is new
inboxview list [--json]                           every conversation, one line each
inboxview explain c                               why conversation c is where it is
inboxview done c                                  put c in CLEARED
inboxview show c                                  put c in NEEDS YOU
inboxview ask "QUESTION"                          an answer in quoted claims, or a refusal
inboxview draft c [--body TEXT] [--out PATH]      a reply as text, or in a new file
inboxview manager                                 a Claude Code session beside the readout
inboxview eval [--backend rules|claude|replay]    results on the synthetic mailbox
inboxview --json                                  the whole snapshot
```

Every command except `--demo` and `eval` takes `--mailbox` and one or more `--me`. To leave them
out, set `INBOXVIEW_MAILBOX` and `INBOXVIEW_ME` (comma-separated). `--json` prints addresses and
message text: take care where you send it. `list` prints no message text and no quotes, but it does
print names, addresses and subjects. When one conversation joins another, its old letter still works
and the command says which letter it is now.

With `INBOXVIEW_LOCKED=1` in the environment, `--mailbox`, `--me` and `--state-dir` are refused
unless they say the same as `INBOXVIEW_MAILBOX`, `INBOXVIEW_ME` and `INBOXVIEW_STATE_DIR`. `manager`
sets it for its session, so that the session keeps to one mailbox.

## What leaves your machine

- The rules, `--demo`, `--backend replay` and `draft --body` are offline.
- `triage` and `eval` with `--backend claude`, `ask`, and `draft` without `--body` run your own
  `claude` command, which sends Anthropic what they use, under your account: message text and
  some of what it quotes, with addresses, subjects and dates. `ask` adds your question, and `eval`
  uses only the synthetic mailbox.
- `triage` uses the conversations that only the rules have judged, `draft` the one you name, and
  `ask` the eight that best match your words, or none if no word that counts matches.
- `manager` opens Claude Code in this terminal, under your own account. Whatever a command prints in
  that session goes to Anthropic, and so does what you type there. Two commands are allowed in
  advance: `inboxview list`, the letter, who with the address, class, age, subject and suspicious
  mark of every conversation, and `inboxview explain LETTER`, the sender, subject and quoted evidence
  of one, not its message bodies. Claude Code asks you
  before the others, except some read-only shell commands that it runs without asking. `ask` there
  sends mail a second time, to the Claude that answers it.
- Those calls and that session get none of the API keys, other providers, gateways or telemetry
  settings in your environment. Settings managed by an organisation still apply.
- `HTTPS_PROXY` and extra certificates are kept, so a TLS-inspecting proxy can read what goes to Claude.
- In `manager`, Claude Code may run read-only shell commands unasked inside its folder.

## What Claude Code keeps

One-shot calls (`triage`, `ask`, `draft` and `eval`) ask Claude Code not to save the session, so it
should keep no transcript of them. `inboxview manager` is an ordinary Claude Code session: Claude
Code keeps its own transcript of it, with any mail read there, until its own cleanup removes it.
inboxview does not delete that transcript. What Anthropic keeps is between you and Anthropic.

## What inboxview keeps

Letters, what you marked with `done` or `show`, and short quotes from your mail, in your user state directory or in
`INBOXVIEW_STATE_DIR`. `--recordings` and `draft --out` write only the file you name.

inboxview opens no connection of its own. It needs no API key and keeps any you have set from that
command, which it finds on `PATH` but never in the current directory.

## With Claude

- `triage --backend claude` asks about each conversation that only the rules have judged, newest
  first; `--limit N` asks about at most N. Claude may move a conversation between the sections, with
  two exceptions: a question put to you directly that you have not answered stays in NEEDS YOU, and a
  `suspicious` mark stays on. Each conversation that Claude cannot judge, because it is missing, slow
  or over its limit or quotes words that are not there, is shown as the rules judged it, with a notice.
- `ask` ends in one of three ways:
  - Settled, exit code 0: claims, each with a quote that is verbatim in a message; or `not in this
    mailbox`, when every conversation that shares a word with the question was shown to Claude whole
    and it made no claims, or when none shares one, and no mail was unread.
  - Not checked, exit code 3: `an answer may be there, but it could not be checked`, with the
    letters to look at. A quote failed its check, the answer stands where it cannot be quoted, or a
    word of the question is only in an address or in quoted history.
  - Not found, exit code 3: `not found in the N conversations read, of M that share a word with the
    question`. Something was left out or unread, and is named, with at most eight letters to a line.
- The search behind `ask` is by words, so a negative means that no message with those words answered
  it. A message that says the same in other words is not found. Accents and case make no difference.
  Words that hold English together do not count, unless a capital shows one to be a name ("IT",
  "Will"), and a question with no other words is turned down, exit code 2, and Claude is not asked.
  Words are looked for in subjects, From lines and what the sender wrote. In a mailbox of eight or
  more conversations, mail that shares only words found in more than half of them is shown last,
  but it counts: if any of it goes unread, the answer is not `not in this mailbox`. Not searched
  for: what which who whom whose when where why how a an the this that these those there here am is
  are was were be been being do does did have has had can could will would shall should must i me
  my we us our you your he him his she her they them their it its in on at by to from of for with
  about into and or but if than then so because as not no any some many much.
- `draft` addresses its reply from the headers of the message it answers, stops at a conversation
  marked `suspicious`, and produces text and nothing else. `--body` uses your own words, and `--out` never replaces a file.
- `--model M` picks the model. `--recordings PATH` adds each answer to a file, quotes from your mail
  included, and `--backend replay --recordings PATH` answers from it. A question that was not
  recorded is an error, never a guess.

## What you see

- **NEEDS YOU**: a person is waiting for an answer (`reply`) or a decision (`decide`). The yellow
  `?` line quotes the request; the dim `›` line is the newest message.
- **CLEARED**: everything else, grouped by reason, each row naming who decided. Nothing is deleted.
- **ACTIVITY** and **TODAY**: the latest decisions, and counts for the day.

Each conversation keeps its letter. What you mark with `done` or `show` stays where you put it; the
next message in that conversation has it judged again. A conversation whose mail shows signs of not
being genuine carries the mark `suspicious`, or `!` where the layout is narrowest, and is never
folded into a group: it has its own row.

The layout changes at 100 and 60 columns and needs at least 40. Letters, `done` and `show` are kept in
your user state directory, or in `INBOXVIEW_STATE_DIR`, with short quotes from your mail.

## How good is it?

`inboxview eval` scores the rules, or Claude, against a small labelled synthetic mailbox and prints
per-class precision and recall with Wilson 95% intervals, a confusion matrix, a majority-class
baseline, paired injection cases and every failure. The rules were written without its labels, but
the set has been looked at since. It says little about your own mail.

## Limits

- The rules know English request phrases and plain-text bodies. HTML and attachments are not read,
  by the rules or by Claude. Long messages and conversations are cut before Claude sees them.
- Quotes are whitespace-normalized: line breaks and runs of spaces are shown as one space.
- A quote proves that words are in a message, not what they mean. Claude can quote correctly and
  still be wrong.
- From and Date headers are claims. The `suspicious` flag checks only lookalikes of your own
  domains and an internal sender with an outside Reply-To.
- A lookalike of anyone else's domain, such as a supplier's, is not marked `suspicious`.
- Unreadable or oversized files are skipped and counted at the top of the screen.

Python 3.10 or newer. The only dependency is Rich. MIT licence.
