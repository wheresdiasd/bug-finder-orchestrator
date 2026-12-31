# Product goals

We help teams find out why their website is broken, fix it, and stop it from happening again. This page holds the long-term direction that every future task is checked against. It contains no plans, tasks or rules.

## The problem

Someone says a website is broken. The team loses hours finding out if it is true, what caused it and which change did it. Afterwards nobody writes it down, so it happens again.

## The customer

A team that owns one or more applications and changes their code. We start with client applications: the part that runs in a user's browser.

## What the product does for them

1. **Proves a report.** It shows whether the reported problem really happens in the customer's product.
2. **Explains it.** It reports what caused the issue, the root cause behind it, the fix, and when it was introduced. If an answer is not known, it says so.
3. **Validates a change.** It compares two or more versions of the product, so a team can check a change before release.
4. **Remembers.** It keeps every report, so the team can track what went wrong and learn from it.

## Principles

When two principles conflict, the one higher in the table wins.

| Principle | What it means for this product | Engineering principle behind it |
| --- | --- | --- |
| Loyalty to the real product | What we test must be the customer's product as it is. We may split it into parts for scale, reliability or security, but its behaviour must not change. | [Dev/prod parity](https://12factor.net/dev-prod-parity) |
| Evidence before claims | Every statement in a report rests on something that was observed and can be repeated. | Reproducibility |
| Safety that keeps loyalty | Each part gets only the access it needs. A limit that changes what the product does is redesigned, not accepted. | Least privilege |
| Customer knowledge is data | Anything that is true for only one website, environment or customer lives outside the shared code. | Separation of concerns |
| Optional capabilities are modules | A capability that not every customer needs can be added or removed without changing the core. | Open-closed principle |
| Build for today, keep tomorrow open | We build what today's customers need, and avoid choices that block where the product is going. | YAGNI |
| The codebase holds the decisions | Its types, boundaries, patterns and tests show how the product works. A decision is agreed before it changes, and written down only when code can't show it. | Executable specification |

## Where the product is going

| Today | Direction |
| --- | --- |
| One website | Several applications for each customer, each with its own code |
| One environment | Several environments for each product |
| Knowledge about a website written by hand | A knowledge base for each customer, plugged in on demand |
| A feature map that our agent skills write, with an easy setup | A software map for each application. For a client application, it includes the feature maps |
| Runs kept as files on one server | A separate database for each customer |

## What does not belong on this page

- **Plans and tasks** belong in the issue tracker.
- **Rules for coding agents** belong in their own instruction files, which point to this page.
- **Learnings** from past work belong in their own files.

This page changes only when the product's direction changes.
