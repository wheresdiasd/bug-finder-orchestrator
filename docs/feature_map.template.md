# How to write a feature map

Save the map in your website's repository as `feature_map.md`. The bug finder looks in the main folder first, then in `docs/`, then in `.bug-finder/`, then in other folders up to three levels down.

Copy the part below the line and replace everything in `<angle brackets>`. A placeholder you forget is never accepted as an element name.

- **Name each element by its test id or its id.** For `data-testid="menu-open"`, put the word menu-open in backticks. For `id="total"`, put #total in backticks. Each name must be unique on the page. If an element has neither, add a test id to it.
- **Use single words in backticks only for elements.** The code treats every single word in backticks as an element name. Write function names, attributes and other single words without backticks. File paths, routes and longer text are safe.
- **Do not use CSS classes, roles or labels as names.** The code rejects them.
- **Write conditions as sentences**, such as "shows only on screens narrower than 768 pixels".
- **Never include** keys, passwords or personal details.

---

# Feature map: <website name>

## <Feature name>

<One sentence: what the user does here and what they get.>

Ways in:
- Header button, route `/`: click `<open-button>`, then `<panel>` shows.
- Direct link, route `</page#section>`: `<panel>` shows without a click.

Elements:
- `<text-box>`: <what the user types, and what is refused>.
- `<submit-button>`: <what it does, and when it is disabled>.
- `<status-message>`: <where results and errors appear>.

Messages:
- Success, in `<status-message>`: "<exact text>"
- Wrong input, in `<status-message>`: "<exact text>"

Expected behavior: <what the user does, and what the page shows when it works>.

Needs: <a server, setting or outside service the feature depends on, and what the page shows without it>.

Source files:
- `<src/Header.tsx>`: the header button
- `<src/Panel.tsx>`: the panel, its elements and its messages
- `<server/route.py>`: the request the panel sends
