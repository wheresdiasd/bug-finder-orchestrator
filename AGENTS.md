# Working in this repo

Read the [product goals](docs/product.md) before you plan. They say what we build, for whom, and which principle wins.

**The codebase is the guide.** Developers and agents shape it together, so that the next agent finds the right way by reading the code.

| Principle | What you do |
|---|---|
| Product and code in sync | Tie each change to a product goal. Where they disagree, the goals win: fix the code, so it stops teaching the wrong thing. |
| Types carry the rules | Make a wrong state impossible to write, instead of warning about it. |
| Clear domain boundaries | Name things as the product does. Give each part one job, and check what enters it. |
| One pattern for each problem | Follow the pattern that is there. To improve it, change it everywhere. |
| Standards that check themselves | Turn a repeated correction into a type, a test or a lint rule. Write a page only for what code can't show. |
| Decide together | Agree with the developer before you change a boundary, a shared type or a pattern, spend money, or do what can't be undone. |
| Evidence before claims | Show what you checked, and say what you did not. |

The [technical notes](docs/README.md) lead to everything else.
