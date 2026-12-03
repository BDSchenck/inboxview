# Using inboxview

Reference for the [README](../README.md). See also [SECURITY.md](../SECURITY.md).

## Commands and options

```
inboxview --mailbox PATH --me you@example.org     the readout, by the rules
inboxview triage [--backend rules|claude|replay]  the same, judging what is new
inboxview list [--json]                           every conversation, one line each
inboxview explain c                               why conversation c is where it is
inboxview done c                                  put c in CLEARED
inboxview show c                                  put c in NEEDS YOU
inboxview ask "QUESTION"                          an answer in quoted claims, or a refusal
inboxview draft c [--for ADDRESS] [--body TEXT] [--out PATH]
                                                  a reply as text, or in a new file
inboxview manager                                 a Claude Code session beside the readout
inboxview eval [--backend rules|claude|replay]    results on the synthetic mailbox
inboxview --json                                  the whole snapshot
inboxview --watch                                 full screen: arrows select, Enter explains, q quits
inboxview --demo [--with-manager | --json | --watch]
                                                  a synthetic mailbox, offline
```

Every command except `--demo` and `eval` takes `--mailbox` and one or more `--me`. To leave them
out, set `INBOXVIEW_MAILBOX` and `INBOXVIEW_ME` (comma-separated). `--json` prints addresses and
message text: take care where you send it. `list` prints no message text and no quotes, but it does
print names, addresses and subjects. When one conversation joins another, its old letter still works
and the command says which letter it is now.

With `INBOXVIEW_LOCKED=1` in the environment, `--mailbox`, `--me` and `--state-dir` are refused
unless they say the same as `INBOXVIEW_MAILBOX`, `INBOXVIEW_ME` and `INBOXVIEW_STATE_DIR`. `manager`
sets it for its session, so that the session keeps to one mailbox. `draft` then needs `--for`.

## What leaves your machine

- The rules, `--demo`, `--backend replay` and `draft --body` are offline.
- `triage` and `eval` with `--backend claude`, `ask`, and `draft` without `--body` run your own
  `claude` command, which sends Anthropic what they use, under your account: message text and
  some of what it quotes, with addresses, subjects and dates. `ask` adds your question, and `eval`
  uses only the synthetic mailbox.
- `triage` uses the conversations that only the rules have judged, `draft` the one you name, and
  `ask` the eight that best match your words, or none if no word that counts is in any.
- `manager` opens Claude Code in this terminal, under your own account. There you can name a person or a letter. Whatever a command prints in
  that session goes to Anthropic, and so does what you type there. Two commands are allowed in
  advance: `inboxview list`, the letter, who with the address, class, age, subject and suspicious
  mark of every conversation, and `inboxview explain LETTER`, the sender, subject and quoted evidence
  of one conversation, and the address a draft would go to, or the reason there would be none. It
  does not print the message bodies. Claude Code asks you before the others, except some read-only shell commands that it runs without asking. `ask` there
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
- `ask` never says that something is absent. It ends in one of three ways:
  - Answered, exit code 0: claims, each with a quote that is verbatim in a message that was read.
  - Not checked, exit code 3: `an answer may be there, but it could not be checked`, with the
    letters to look at. A quote failed its check, or the answer stands where it cannot be quoted.
  - None found, exit code 3: `no answer found in the N conversations read, of M`. M is every
    conversation of the mailbox, and N those that Claude was shown whole. It lists at most eight
    letters of the rest and the mail that could not be read, and ends with: `This is not proof that
    there is none: the search is by words, and it can miss.`
- The search behind `ask` is by words, in subjects, From lines and what the sender wrote. A message
  that says the same in other words is not found, and at most eight conversations are shown to
  Claude. Accents and case make no difference. Words that hold English together do not count,
  unless a capital shows one to be a name ("IT", "Will"), and a question with no other words is
  turned down, exit code 2, and Claude is not asked.
- `draft` addresses its reply from the headers of the message it answers, stops at a conversation
  marked `suspicious`, and produces text and nothing else. `explain` prints that address on its
  last line: `a draft would go to: ...`. With `--for ADDRESS`, a draft that would go anywhere else is
  refused, exit code 2, and the people in the conversation are printed. `--for` is optional, except
  with `INBOXVIEW_LOCKED=1`, where `draft` needs it. If a file of the mailbox was skipped or the
  mailbox was not read to the end, `draft` refuses, exit code 1, with the reason.
  `--body` uses your own words, and `--out` never replaces a file.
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

## Exit codes

| Code | Meaning |
|---|---|
| `0` | It worked. `ask`: answered. Also a readout in which some files were skipped and counted. |
| `1` | It failed, or `draft` refused: the conversation is suspicious, or the mailbox could not be read completely. |
| `2` | A wrong option, an unknown letter, an `ask` with no word to search for, or a draft that would go elsewhere or whose recipient is unclear. |
| `3` | `ask`: not checked, or none found. `manager`: Claude Code or inboxview is not on `PATH`, or Claude Code could not be started. |

`manager` otherwise ends with the exit code of Claude Code.

## Limits

- The rules know English request phrases and plain-text bodies. HTML and attachments are not read,
  by the rules or by Claude. Long messages and conversations are cut before Claude sees them.
- All the inline plain-text parts of a message are read, in order. Inline text that could not be
  read is counted at the top of the screen, and a conversation with such text never counts as read
  in `ask`. Such text is HTML without a plain form, other text types, named text parts, inline
  attached messages, and text whose character set is unknown or does not decode.
- An address is what is inside the last angle brackets, never a name. A From, Reply-To, To or Cc
  that is not fully understood is refused whole, and counted: no address is taken from it. A name
  with a comma, a colon or a square bracket outside quotation marks can be enough for that.
- Quotes are whitespace-normalized: line breaks and runs of spaces are shown as one space.
- A quote proves that words are in a message, not what they mean. Claude can quote correctly and
  still be wrong.
- From and Date headers are claims. The `suspicious` flag covers little: lookalikes of your own
  domains, your own domain in the name of an outside sender, an internal sender with an outside
  Reply-To, and some requests from or to an address that cannot be used safely. Mailing lists that
  put your domain in the name are flagged too.
- A lookalike of anyone else's domain, such as a supplier's, is not marked `suspicious`.
- Unreadable or oversized files are skipped and counted at the top of the screen.
