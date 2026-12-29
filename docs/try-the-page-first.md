# Try the page first

> **Old document.** This change is merged. The page keeps the reasons and the measurements from December 2026. For how the app works today, see [How it works](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works).

This is a record of the change to how the bug finder works, why we made it, and what we know so far. Written on 27 December 2026.

## The problem

The old version read the code first and guessed where the bug was. Then an AI wrote a browser test for that guess.

We ran one vague report, "trying to join the waitlist is not working", on 9 situations, twice each. Only 4 of the 18 runs were right. Two runs said "bug found" when the real cause was a missing server.

## The new way

1. An AI reads the report and the website's `feature_map.md`, and lists the steps a user would take.
2. Our code rejects any name that isn't in the feature map, then does the steps in a real browser. If the report doesn't name a button, it tries every way into the feature, up to five.
3. If every step works, the run ends with "not reproduced". No AI can change that.
4. If a step fails, an AI decides whether that is the reported bug, a different problem or a setup problem. Wrong steps are corrected once.
5. Only for a proven bug, an AI searches the code. Each file it names needs a line quoted from that file, and our code checks that the line is there.

## What our code decides and what the AI decides

| Our code | The AI |
|---|---|
| Whether a name is allowed | Which steps to try |
| Clicking, typing and checking | Whether the failure matches the report |
| Whether a quoted line exists | Which code causes the failure |
| Whether the run continues (`gates.py`) | |

## Decisions and reasons

- **The AI writes steps, not code.** A step list can be checked before it runs. In 40 of 51 old runs, our own checks rejected the first test the AI wrote.
- **The AI is needed for the steps.** Plain code could click the buttons, but it couldn't follow sentences in the feature map such as "only on narrow screens". On a working page it wrongly failed 7 of 19 controls.
- **A missing server or setting is a setup problem.** It can never be reported as a code bug.
- **A website without a feature map stops the run.** The result says why. We can change this later.
- **We removed** the test-writing AI, its rewrites, the second model and the checks they needed.

## What we have tested

| Test | Result |
|---|---|
| Project tests, no AI | 291 pass |
| Steps written by hand, no AI: working page, 5 planted bugs, missing key, 6 flows from other features | All as expected |
| Missing server, steps written by hand | Failed at the right step. Not tested yet: whether the AI calls it a setup problem |
| One real run with AI, pop-up that never opens | Right file and exact line, $0.06, 158 seconds |

One real run does not prove that the tool is reliable.

## How many browsers can run at once

We ran the same 12 browser tests with different numbers at once. Nine should pass and three should fail at a known step. Each test had its own copy of the website, on a computer with 4 processor cores and 16 GB of memory.

| At once | Seconds, two runs | Wrong results | Memory used |
|---|---|---|---|
| 1 | 223, one run | 0 of 12 | 1.4 GB |
| 3 | 83 and 82 | 0 of 24 | 3.7 GB |
| 5 | 70 and 69 | 0 of 24 | 6.2 GB |
| 8 | 76 and 73 | 4 of 24 | 9.3 GB |

At 8, four pages took longer than 15 seconds to load, so those tests could not start properly. Five is the best number we measured on this computer, and it matches the limit of five ways in per report.

The bug finder now runs up to five at once. The app sends all its tests, and the runner makes each one wait for a free copy of the website. Two tests never share a copy. For the pop-up that never opens, the five tests took 35 seconds instead of 130, with the same results. Set `BF_COPIES` to change the number.

## What the review changed

Three AI reviewers looked for gaps, and we fixed 12. The main ones:

- **A page that never opens is now "could not test".** Before, the app treated it as a wrong plan and paid for a second one with a false reason.
- **The result says why** a test could not run, or which setup problem stopped it.
- **A corrected plan gets the right evidence**, and the first result is kept when there is no second plan.
- **A missing website copy is named** in the error, and Docker commands stop after 30 seconds.

We labelled 257 recorded browser tests with the old and the new code. Only the 5 where the page never opened got a different result. In the real containers, with the website frozen:

| | Old code | New code |
|---|---|---|
| Plans asked | 2 | 1 |
| Browser tests | 10 | 5 |
| Seconds | 84 | 43 |

We also compared three ways to handle a slow page: stop, try once more, or wait only for the page's content. In 108 browser tests, with five and eight at once, no page was slow, so there was no difference to measure. We kept the simplest one, which is to stop.

## The paid test

24 real runs on 27 December 2026. 22 were right.

| Group | Right |
|---|---|
| Planted waitlist bugs | 7 of 7 |
| Contact pop-up and drawer | 2 of 2 |
| Real past bugs, put back | 2 of 4 |
| Demo shop | 3 of 3 |
| Working page | 3 of 3 |
| Setup problems | 5 of 5 |

All 15 bugs were proven. No run reported a bug that wasn't there, out of 9 where that could happen, and none ended as "could not test". The nine situations from the earlier round went from 4 of 18 to 12 of 12, with a different mix of repeats. The test cost $1.15, calculated from recorded usage and list prices. That includes 56 saved AI cases, of which 53 passed.

In both misses the AI picked the right file, but its quoted line was shorter than 10 characters, so our check dropped the file. We changed two things on 28 December:

- When no quote can be confirmed, the app tells the AI why and asks once more.
- If the mistake is missing code, the AI quotes the line next to where it belongs.

Reruns then found the right file for both reports: the missing link in 2 of 2 runs after the second change, and the error message in 1 of 1 after the first. These are the same reports that showed us the problem, so they don't prove that new reports will work.

Only 4 of the 20 cases ran twice, and we have not tested a site that somebody else built.

## Known weak spots

- A quoted line can be real and still not be the cause.
- If two buttons break for different reasons, only the first failure is judged.
- The name check accepts any single word in backticks in the feature map, even if it isn't a control.

## Still to do

1. Build the part that plans and tests a fix.
