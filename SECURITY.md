# Security

inboxview reads untrusted mail and, if you ask for it, gives that mail to a model. Anybody can write
to you, so anybody can write to the model.

## What the boundaries are

- It contains no code for sending mail. A draft is text, or a new file outside the mailbox.
- It writes nothing inside the mailbox. `done`, `show` and letters are kept elsewhere.
- Files are read only if they are regular files and not links, with limits on size, parts and depth.
- Text from mail has escape sequences, control characters and invisible formatting removed before it
  is shown as a readout, a list or an explanation.
- One-shot calls (`triage`, `ask`, `draft` and `eval`) run Claude Code in an empty folder, with no tools
  and no MCP servers, and without the API keys and gateways in your environment.
- Code checks what comes back. In a judgement or an answer, a quote that is not in what the sender
  wrote is rejected. Claude cannot clear a question that the rules protect, and cannot remove a
  `suspicious` mark.
- The address of a draft comes from headers, never from the model.

## What they are not

- There is no sandbox. inboxview and Claude Code run with your permissions.
- `inboxview manager` is an ordinary Claude Code session with one tool, the shell. It reads text written
  by strangers. `list` and `explain LETTER` are allowed in advance. Claude Code asks before other
  commands, except some read-only shell commands, which it runs unasked. What you approve, runs.
- Marking mail as data does not make Claude immune to it. A message written to mislead may still get a
  conversation put in the wrong section, a correct quote read the wrong way, or a reply worded badly.
  Any conversation the rules do not protect is one that Claude may move to CLEARED. Read every draft
  yourself before sending it.
- From and Reply-To headers are claims, and nothing here verifies them. The `suspicious` mark covers
  lookalikes of your own domains, your own domain in the name of an outside sender, an inside sender
  with an outside Reply-To, and some requests from or to an address that cannot be used safely.
- The state folder holds short quotes from your mail, unencrypted. Files are created for your user
  only where the system supports it.
- Settings managed by an organisation, proxies and certificates in your environment still apply.

## Reporting

Report a vulnerability privately: on GitHub, open the Security tab of this repository and choose
"Report a vulnerability". Please do not open a public issue, and do not include real mail.

Only the latest version is supported.
