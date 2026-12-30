# What we are building

This page describes the product: who it is for, what they do with it, and what matters most. If the code or another page disagrees with this one, this one is right. Only the product owner changes what we build and why. When your pull request finishes something, update its row under "Today" or "Now".

## The problem

Something is wrong on a website. Somebody has to find out whether it is real, what causes it, how to fix it, and which change brought it in. That takes hours, and what was learned is usually lost, so a similar problem comes back.

## Our customer

Our customer is a team that owns a website and changes its code. Later we will serve many of these teams, each with its own code and its own knowledge.

We start with ourselves. The first website is one landing page.

## Use cases

**1. "Something is broken. What happened?"** A person describes a problem in plain words. We run a loyal copy of their website, make the problem happen, and give them [a report](#the-report).

**2. "Does it really work?"** A person wants to see their website behave as it does for a visitor, without touching the live one. They get a copy that they can trust, because it is the product as it is.

**3. "What does this change do?"** A person has two or more branches. They see how the website behaves on each one before they merge. This is optional. Someone who does not use it should not notice that it exists.

## What matters most

**Loyalty is key.** A copy always represents the final product as it is. If the copy behaves differently, a problem can hide in the difference, or we can report a problem that no visitor has. Both make the report worthless.

We may take the website apart into containers for scale, reliability and security. The person using the copy must not be able to tell. When loyalty and a technical convenience conflict, loyalty wins. When loyalty and security conflict, look for a way to keep both, such as access to named addresses only, and ask the user when there is none.

[Loyal copies](loyal-copies.md) turns this into steps.

## The report

Every report answers these questions, so that the team can track problems and learn from them.

| Question | Today |
|---|---|
| What went wrong for the visitor? | Partly. We name the step that failed |
| What is the root cause? | Yes, with the file, the line and the reason |
| What is the fix? | Not built |
| When was it introduced, and by which change? | Not built |
| What should we learn from it? | Not built |

If we do not know an answer, the report says so. It never guesses. For example, the last change to a line is not always the change that introduced the problem. To prove that, the same browser test must pass before the change and fail after it.

## Now and later

| | Now | Later |
|---|---|---|
| Websites | One landing page | Many, built in different ways |
| Environments | One | Several |
| Knowledge | The feature map in the website's own repository | A knowledge base for each customer, plugged in on demand |
| Branches | One at a time | Two or more side by side, as an optional module |

Build only the "now" column unless the user asks for more. Two habits keep "later" possible:

- **Keep website facts out of shared code.** An address, a service or a page name belongs in that website's own settings.
- **Keep optional parts optional.** The code that runs one copy must not know about branch comparison or knowledge bases. They use it, and it does not use them.

## Not decided yet

Ask the user. Do not choose for them.

- Which kind of team is the first outside customer.
- Where a customer's knowledge base and website settings are stored, and who can read them. This repository is public, so they cannot go here.
- Whether we only propose the fix or also open a pull request with it.
