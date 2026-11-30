# inboxview

A terminal readout of who is waiting on you in a mailbox.

**Alpha.** It reads a folder of `.eml` files or a Maildir, decides with deterministic rules which
conversations need you, and shows the evidence for every decision. It never sends mail, never
writes to the mailbox and makes no network connection.

## Try it

```
pip install .
inboxview --demo
inboxview eval
```

`--demo` shows a synthetic mailbox: an invented company, invented people, a fixed clock.

## Use it

```
inboxview --mailbox PATH --me you@example.org     the readout
inboxview triage                                  the same, judging what is new
inboxview explain c                               why conversation c is where it is
inboxview done c                                  put c in CLEARED
inboxview show c                                  put c in NEEDS YOU
inboxview --json                                  the whole snapshot
```

Every command takes `--mailbox` and one or more `--me`. To leave them out, set `INBOXVIEW_MAILBOX`
and `INBOXVIEW_ME` (comma-separated). `--json` prints addresses and message text: take care where
you send it.

## What you see

- **NEEDS YOU**: a person is waiting for an answer (`reply`) or a decision (`decide`). The yellow
  `?` line quotes the request; the dim `›` line is the newest message.
- **CLEARED**: everything else, grouped by reason, with whose call it was. Nothing is deleted.
- **ACTIVITY** and **TODAY**: the latest decisions, and counts for the day.

Each conversation keeps its letter. `done` and `show` are your own call and stand until a new
message arrives in that conversation. Mail that may not be what it claims is marked `suspicious`
(`!` in the narrowest layout) and always listed on its own row.

The layout changes at 100 and 60 columns and needs at least 40. Letters and your calls are kept in
your user state directory, or in `INBOXVIEW_STATE_DIR`, with short quotes from your mail.

## How good is it?

`inboxview eval` scores the rules against a small labelled synthetic mailbox and prints per-class
precision and recall with Wilson 95% intervals, a confusion matrix, a majority-class baseline,
paired injection cases and every failure. This is the development set, which the rules were built
against. It says little about your own mail.

## Limits

- The rules know English request phrases and plain-text bodies. HTML, attachments and other
  languages are not read for requests.
- A quote proves that words are in a message, not what they mean.
- From and Date headers are claims. The `suspicious` flag checks only lookalikes of your own
  domains and an internal sender with an outside Reply-To.
- Unreadable or oversized files are skipped and counted at the top of the screen.

Python 3.10 or newer. The only dependency is Rich. MIT licence.
