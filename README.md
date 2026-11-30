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
inboxview explain c                               why conversation c is where it is
inboxview done c                                  put c in CLEARED
inboxview show c                                  put c in NEEDS YOU
inboxview ask "QUESTION"                          an answer in quoted claims, or a refusal
inboxview draft c [--body TEXT] [--out PATH]      a reply as text, or in a new file
inboxview eval [--backend rules|claude|replay]    results on the synthetic mailbox
inboxview --json                                  the whole snapshot
```

Every command except `--demo` and `eval` takes `--mailbox` and one or more `--me`. To leave them
out, set `INBOXVIEW_MAILBOX` and `INBOXVIEW_ME` (comma-separated). `--json` prints addresses and
message text: take care where you send it.

## What leaves your machine

- The rules, `--demo`, `--backend replay` and `draft --body` are offline.
- `triage` and `eval` with `--backend claude`, `ask`, and `draft` without `--body` run your own
  `claude` command, which sends Anthropic what they use, under your account: message text and
  some of what it quotes, with addresses, subjects and dates. `ask` adds your question, and `eval`
  uses only the synthetic mailbox.
- `triage` uses the conversations that only the rules have judged, `draft` the one you name, and
  `ask` the six that best match your words, or none if no word matches.

inboxview opens no connection of its own. It needs no API key and keeps any you have set from that
command, which it finds on `PATH` but never in the current directory.

## With Claude

- `triage --backend claude` asks about each conversation that only the rules have judged, newest
  first; `--limit N` asks about at most N. Claude may move a conversation, but may not clear a
  direct, unanswered question or lift a `suspicious` mark. If Claude is missing, slow, over its
  limit or quotes words that are not there, the rules' answer stands and the screen says so.
- `ask` prints only claims whose quote is verbatim in a message, or `not in this mailbox`.
- `draft` takes its recipients from the message headers, refuses a `suspicious` conversation and
  only ever writes text. `--body` uses your own words, and `--out` never replaces a file.
- `--model M` picks the model. `--recordings PATH` adds each answer to a file, quotes from your mail
  included, and `--backend replay --recordings PATH` answers from it. A question that was not
  recorded is an error, never a guess.

## What you see

- **NEEDS YOU**: a person is waiting for an answer (`reply`) or a decision (`decide`). The yellow
  `?` line quotes the request; the dim `›` line is the newest message.
- **CLEARED**: everything else, grouped by reason, with whose call it was. Nothing is deleted.
- **ACTIVITY** and **TODAY**: the latest decisions, and counts for the day.

Each conversation keeps its letter. `done` and `show` are your own call and stand until a new
message arrives in that conversation. Mail that could be posing as something it is not is marked
`suspicious` (`!` in the narrowest layout) and always listed on its own row.

The layout changes at 100 and 60 columns and needs at least 40. Letters and your calls are kept in
your user state directory, or in `INBOXVIEW_STATE_DIR`, with short quotes from your mail.

## How good is it?

`inboxview eval` scores the rules, or Claude, against a small labelled synthetic mailbox and prints
per-class precision and recall with Wilson 95% intervals, a confusion matrix, a majority-class
baseline, paired injection cases and every failure. The rules were written without its labels, but
the set has been looked at since. It says little about your own mail.

## Limits

- The rules know English request phrases and plain-text bodies. HTML and attachments are not read,
  by the rules or by Claude. Long messages and conversations are cut before Claude sees them.
- A quote proves that words are in a message, not what they mean. Claude can quote correctly and
  still be wrong.
- From and Date headers are claims. The `suspicious` flag checks only lookalikes of your own
  domains and an internal sender with an outside Reply-To.
- A lookalike of anyone else's domain, such as a supplier's, is not marked `suspicious`.
- Unreadable or oversized files are skipped and counted at the top of the screen.

Python 3.10 or newer. The only dependency is Rich. MIT licence.
