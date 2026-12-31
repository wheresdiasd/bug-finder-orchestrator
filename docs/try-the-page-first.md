# Why the app tries the page first

The old version read the code first and guessed where the bug was. Then an AI wrote a browser test for that guess. On one vague report, sent for 9 situations twice each, only 4 of the 18 runs were right. Two runs said "bug found" when the real cause was a missing server.

So the order changed: try the page, and search the code only after a step fails. [How it works](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works) shows the steps. All measurements here are from December 2026.

## Decisions and reasons

- **The AI writes steps, not code.** A step list can be checked before it runs. In 40 of 51 old runs, our own checks rejected the first test the AI wrote.
- **The AI is needed for the steps.** Plain code could click the buttons, but it couldn't follow sentences in the feature map such as "only on narrow screens". On a working page it wrongly failed 7 of 19 controls.
- **A missing server or setting is a setup problem.** It can never be reported as a code bug.
- **A website without a feature map stops the run.** The result says why.
- **A page that never opens is "could not test".** Before, the app treated it as a wrong plan and paid for a second one with a false reason.

## Why five browsers at once

We ran the same 12 browser tests with different numbers at once, on a computer with 4 processor cores and 16 GB of memory. Each test had its own copy of the website.

| At once | Seconds, two runs | Wrong results | Memory used |
|---|---|---|---|
| 1 | 223, one run | 0 of 12 | 1.4 GB |
| 3 | 83 and 82 | 0 of 24 | 3.7 GB |
| 5 | 70 and 69 | 0 of 24 | 6.2 GB |
| 8 | 76 and 73 | 4 of 24 | 9.3 GB |

At 8, four pages took longer than 15 seconds to load, so those tests could not start properly. Five also matches the limit of five ways in per report. Set `BF_COPIES` to change the number.

## The paid test

24 real runs on 27 December 2026 cost $1.15 with 56 saved AI cases. 22 runs were right. No run reported a bug that wasn't there, out of 9 where that could happen.

| Group | Right |
|---|---|
| Planted waitlist bugs | 7 of 7 |
| Contact pop-up and drawer | 2 of 2 |
| Real past bugs, put back | 2 of 4 |
| Demo shop | 3 of 3 |
| Working page | 3 of 3 |
| Setup problems | 5 of 5 |

In both misses the AI picked the right file, but its quoted line was shorter than 10 characters, so our check dropped the file. Now the app tells the AI why a quote was refused and asks once more. If the mistake is missing code, the AI quotes the line next to where it belongs. Reruns of the same two reports then found the right file, in 2 of 2 runs and 1 of 1, which doesn't prove that new reports will work.

Only 4 of the 20 cases ran twice, and we have not tested a site that somebody else built.

## Known weak spots

- A quoted line can be real and still not be the cause.
- If two buttons break for different reasons, only the first failure is judged.
- The name check accepts any single word in backticks in the feature map, even if it isn't a control.
