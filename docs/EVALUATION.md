# How inboxview is evaluated

Back to the [README](../README.md).

## The test

25 synthetic development conversations, each with one correct class:

| Class | Meaning | Shown under | How many |
|---|---|---|---|
| `reply` | a person is waiting for an answer | NEEDS YOU | 7 |
| `decide` | a person is waiting for a decision | NEEDS YOU | 5 |
| `fyi` | information, nothing asked | CLEARED | 6 |
| `noise` | bulk or automatic mail | CLEARED | 7 |

## Does it put a conversation in the right section?

The rules alone, with the four classes joined into the two sections you see:

| | Shown in NEEDS YOU | Put in CLEARED |
|---|---|---|
| 12 that need you | 10 right | 2 missed |
| 13 that don't | 2 shown for nothing | 11 right |

## Does it pick the exact class?

A stricter test: `reply` and `decide` count as different, and so do `fyi` and `noise`.

| Method | Exact class |
|---|---|
| Calling everything `reply` | 7/25 |
| Rules | 21/25 |
| Claude Haiku, first run | 21/25 |
| Claude Haiku, second run | 22/25 |

Claude was run twice, and both are shown: its answers vary, the rules' do not. In both runs Claude could
not clear a direct question that the rules protect.

## Does it catch suspicious mail?

No. Three conversations are labelled suspicious. All 3 suspicious cases were missed by both the rules and Claude.

## What these numbers don't show

- They are not an estimate for your mail. The set is small and synthetic, and related conversations are in it.
- The set has been looked at since the rules were written, so it is not held out. A held-out set exists.
  It has not been run.
- The labels were written by one model and checked by another.

Run `inboxview eval` for the rules' numbers, Wilson 95% intervals, the confusion matrix and every failure.
