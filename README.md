# Mathua.com Automated Solver + Learn Button

One Omarchy plugin for [Mathua.com](https://mathua.com): a practice solver CLI
and a browser extension that puts a **Learn** button on every topic in the
domain browser — including topics that are already **mastered** or still
**locked**.

The plugin itself is a no-op Omarchy service; it is a delivery vehicle for the
two tools, in the same way a browser-extension plugin ships its extension and
installer. Nothing runs in your shell until you start the CLI.

> Not affiliated with Mathua.com. Use your own account. The solver records
> practice attempts and changes mastery on that account.

---

## Install the Learn Button extension

The extension is bundled in `browser-extension/`. Its Chrome manifest is stored
as `manifest.chrome.json` so the plugin repository has exactly one Omarchy
`manifest.json`; make a loadable copy with the steps below. Review the extension
files first if you like.

1. Copy the extension into a normal folder and give its manifest the name Brave
   expects:

   ```bash
   mkdir -p ~/.local/share/mathua-learn-button
   cp -r ~/.config/omarchy/plugins/io.github.linar46.mathua-toolkit/browser-extension/. \
     ~/.local/share/mathua-learn-button/
   mv ~/.local/share/mathua-learn-button/manifest.chrome.json \
     ~/.local/share/mathua-learn-button/manifest.json
   ```

2. Open **`brave://extensions`** in Brave or Brave Origin.
3. Turn on **Developer mode** (top-right).
4. Click **Load unpacked**.
5. Select:
   ```text
   ~/.local/share/mathua-learn-button
   ```
6. Open or reload **`https://mathua.com/domains`**.

Every topic row now has a **Learn** link, and every Learn button — including
the site's native one on available topics — opens the topic in a **new tab**.
Mastered rows keep their **Review** button and gain **Learn**; locked rows keep
**View prerequisite path** and gain **Learn**. The link goes to
`/learn?concept=<id>`, so a mastered topic opens its lesson in Learn mode, and a
locked topic opens the prerequisite explanation (Mathua still enforces its
server-side prerequisite gate).

To remove the extension later, return to `brave://extensions` and remove
**Mathua.com Learn Button**.

---

## Install the plugin

```bash
omarchy plugin add https://github.com/Linar46/mathua-toolkit.git --enable
```

The plugin id is `io.github.linar46.mathua-toolkit`. It installs as a service
and does not touch your shell configuration.

## Set up the solver

Requirements: Python 3.11+ (standard library only), and a Mathua.com account.

```bash
MATHUA="$HOME/.config/omarchy/plugins/io.github.linar46.mathua-toolkit/mathua-solve"
```

1. While signed in at `mathua.com`, open DevTools (`Ctrl+Shift+I`) →
   **Application** → **Local Storage** → `https://mathua.com` → copy the
   `mathua_token` value.
2. Run the setup command and paste the token when prompted:

   ```bash
   "$MATHUA" setup
   ```

   It is saved to `~/.config/mathua/token` with mode `0600`.

3. Check the account and progress:

   ```bash
   "$MATHUA" status
   ```

## Pick a domain

List the domain ids and their progress:

```bash
"$MATHUA" domains
```

Then choose exactly what to solve:

```bash
# one domain
"$MATHUA" run arithmetic

# several domains, comma-separated
"$MATHUA" run --domains prealgebra,algebra

# repeatable flag form
"$MATHUA" run --domain algebra --domain geometry

# preview the selected domain and pending concepts without answering anything
"$MATHUA" run arithmetic --dry-run
```

`run` also accepts `--limit N` to stop after a number of concepts. With no
domain selected it defaults to `arithmetic,fractions,prealgebra,algebra`.

To solve specific concept ids instead of a whole domain:

```bash
"$MATHUA" solve arith.add.single alg.poly.foil
```

## How it works

Mathua's practice endpoint stores the expected answer for each served question.
For every question the solver:

1. submits a deliberately invalid answer,
2. reads the `expected_answer` field from the response,
3. submits that answer six times, filling the six-attempt mastery window.

It walks the concept graph in prerequisite order, skips topics already mastered
or decaying (a decaying concept still counts as mastered), respects Mathua's
rate limit, and reuses only the normal `/api/graph`, `/api/progress` and
`/api/study/answer` endpoints. It never asks the server for a locked topic.

The token is read only from `~/.config/mathua/token` (mode `0600`), never from
the command line or an environment variable. It is only sent to
`https://mathua.com`; the HTTP client refuses redirects and caps every response
body at 8 MiB. There is no telemetry and no other network destination.

## Removal

```bash
# 1. remove the extension
#    brave://extensions -> Mathua.com Learn Button -> Remove
rm -rf ~/.local/share/mathua-learn-button

# 2. remove the plugin
omarchy plugin remove io.github.linar46.mathua-toolkit

# 3. optionally delete the saved token
rm -rf ~/.config/mathua
```

## License

MIT. See [LICENSE](LICENSE).
