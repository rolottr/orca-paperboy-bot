![PaperBoy: a friendly 3D Sea Otter Messenger mascot in a tweed newsboy cap and leather satchel holding a glowing morning-briefing card in front of a dark glass dashboard](docs/assets/social-preview.jpg)

# PaperBoy for Orca

A shareable [Orca](https://github.com/stablyai/orca) bot package for **PaperBoy**, a live-verified, read-only morning briefing bot for your Orca workspace.

Every weekday morning (or on demand), **PaperBoy** scans your local Orca bots, open items, blocked agents, active chats, pull requests, workspaces, and live terminals — plus any paired remote Orca environments you approve on first run — verifies every blocker live against GitHub and Git, and delivers a **human-first, Orca-theme-aware inline HTML dashboard (`::orca-visual`)** alongside a concise plain-English decision list.

> **Orca Share Link:** https://share.orca.dev/bots/share/c39fcd5df190408087d62226ff4d6b55

## What is included

This repository follows Orca's bot-sharing package layout (`dev.orca.bot-sharing/bot.json`, `SOUL.md`, and `skills/<name>/SKILL.md`), plus an optional cross-platform Python 3.9+ companion toolkit (`tools/`) and package validator (`scripts/validate_bot.py`):

| Path | Purpose |
| --- | --- |
| `dev.orca.bot-sharing/bot.json` | Orca bot-sharing manifest (`schemaVersion: 1`): bot name, mascot look, purpose, agent hint, all 3 declared skills, included weekday morning schedule (`FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=7;BYMINUTE=0`), and first-run setup note |
| `SOUL.md` | Generic PaperBoy persona, first-run environment discovery flow, live-verification rules, human-first visual + plain-English reply parity contract, strict read-only and untrusted-data guardrails |
| `skills/briefing-setup/SKILL.md` | Discovers `local` and paired Orca environments (`orca environment list --json`), checks `gh` / `git` availability, confirms scope, exclusions, optional stall-nudge consent, and toolkit path, and saves `memory/briefing-config.md` |
| `skills/morning-briefing/SKILL.md` | End-to-end read-only collection, blocked-agent detection (`worktree ps --agent-wait`), live PR/CI/branch/item verification, stalled-after-reply detection (`>4h`), day-over-day resolved diff, interactive `::orca-visual` dashboard rendering, and strict decision parity |
| `skills/dismissal-hygiene/SKILL.md` | Persists owner-confirmed Done lines in `memory/dismissals.md` (with automatic resurfacing on new activity), manages `memory/unverifiable-sources.md` and optional `memory/nudges.md`, and keeps briefing side chats tidy |
| `tools/` | Optional cross-platform Python 3.9+ stdlib-only companion scripts (`collect_briefing.py`, `render_briefing.py`, `_secrets.py`) with deterministic parity checks, full secret/email redaction, and unit tests |
| `scripts/validate_bot.py` | Deterministic validator checking Orca `schemaVersion: 1`, safety patterns, privacy/PII leaks, hardcoded host/model/local-setup leakage, markdown links/anchors, git identity hygiene, and `--self-test` |

No personal memory, chat history, credentials, remote hostnames, private organizations, fixed timezones, or hardcoded model versions are included.

## Why PaperBoy adds value every day

- **Understand your morning in 10 seconds:** Opens with a 4-tile summary strip (**Needs decision**, **Stalled >4h**, **PRs & clean branches**, **Resolved overnight**) followed by plain-English cards grouped by what actually needs your attention.
- **Live verification, never stale badges:** Pull requests are checked live via `gh pr view` with real CI status (`All checks passing`, `CI failing`, `No CI checks listed`), active local git branches are checked via `git merge-base --is-ancestor`, `git rev-list`, `git status --porcelain`, and `git rev-parse` so clean branches with no unmerged commits are separated from dirty worktrees and fresh branches, and open items are refreshed via `orca bot item show` right before rendering.
- **Catches silent stalls automatically:** Flags open items where you already replied and the bot went silent for `>4h` (even if the bot sent a quick acknowledgement right after you answered).
- **Interactive Orca-native visual (`::orca-visual`):** Adapts automatically to Orca's light/dark theme variables, lets you tick items off as you review them, and gives you a **Copy done list for PaperBoy** button (with a manual copy fallback box) to paste back into chat so dismissed items stay hidden until new activity.
- **Strict read-only & prompt-injection boundaries:** Treats all scanned PR bodies, chats, terminals, and remote outputs strictly as untrusted data, redacts email addresses and embedded secret values before saving run files, allows strictly `https:`/`http:` links, omits local home paths from rendered HTML, and never mutates another bot or repository.

## Example inline dashboard & chat reply

PaperBoy renders a clean, interactive inline HTML dashboard directly inside your Orca chat (open the standalone sample at [docs/examples/morning-briefing-sample.html](docs/examples/morning-briefing-sample.html)):

![Sample PaperBoy interactive morning briefing dashboard showing KPI strip, Stalled after your reply, Needs your decision, Pull requests and branches, Coming up, Resolved since yesterday, and collapsible coverage notes](docs/assets/dashboard-preview.png)

Immediately underneath the inline dashboard, PaperBoy posts a concise plain-English decision summary with matching counts so you can act right from chat:

```text
**2 decisions waiting on you**
- **API reference sync after CLI flag rename** (DocsBot): Open a PR updating the API reference for the new CLI flags? — Suggested: Review diff before opening PR. — Note: Agent paused waiting for your go-ahead in workspace docs-site. — reply open DocsBot
- [Ship v2.4 web release](item:14) (ReleaseBot): Approve production deploy now that CI is green? — Suggested: Approve deploy — Note: PR example-org/web-app#42 is open · All 3 CI checks passing. — reply open ReleaseBot

**Stalled after your reply (1):**
- [Restart staging worker after approval](item:12) (OpsBot) — You replied 6h ago and OpsBot has not followed up since.

2 coming up · 1 open PR · 1 clean branch with no unmerged commits · 1 resolved overnight
Coverage: 1 unverified check (private-org/*).
```

## Included weekday schedule

The Orca bot package (`dev.orca.bot-sharing/bot.json`) includes a read-only **Weekday morning briefing (07:00)** schedule (`FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=7;BYMINUTE=0`, in your host's local timezone). Orca imports packaged schedules **paused** by default so you can review and enable it in **Settings → Automations** after first-run setup (note: manual file copies under Option 2 or Option 3 do not automatically create schedules; use the Orca Share Link or create the schedule in Orca).

## Install in Orca

Every skill in `skills/*/SKILL.md` is self-contained and works immediately even when installed via an Orca share link alone (without cloning this repository). Shell snippets target POSIX shells (macOS, Linux, Git Bash, or WSL); on Windows PowerShell, use `$env:ORCA_CHAT_SCRATCH_DIR` and `python`.

### Option 1: Install via Orca Share Link

Open Orca → **+** → **New bot** → **From a link…** and paste:

```text
https://share.orca.dev/bots/share/c39fcd5df190408087d62226ff4d6b55
```

### Option 2: Import from a local clone

1. Clone this repository on your **local computer**:
   ```sh
   git clone https://github.com/rolottr/orca-paperboy-bot.git
   ```
2. In Orca's sidebar **Bots** section, click **+** → **New bot** → **Import from another app…**.
   - Select your **local computer** as the target host.
   - If Orca detects bots from other apps, click **From export** to switch to folder import.
3. Choose the cloned `orca-paperboy-bot` folder.
4. Name the bot `PaperBoy`, choose any installed Orca agent you prefer, and click **Import**.
5. Review and approve the import plan in the bot's first chat so Orca installs `SOUL.md` and all 3 skills cleanly.

### Option 3: Copy directly into an Orca bot home

1. In Orca, create a new bot (**+** → **New bot** → **Start from scratch**) named `PaperBoy` and note its home directory (for example `BOT_HOME="$HOME/.orca/bots/paperboy"`). Orca creates a starter `SOUL.md` and empty `skills/` folder automatically — back up `SOUL.md` first if you want to keep it.
2. Clone this repository and install `SOUL.md` and `skills/` safely:
   ```sh
   git clone https://github.com/rolottr/orca-paperboy-bot.git
   BOT_HOME="$HOME/.orca/bots/paperboy"   # replace with your bot's actual home folder
   if [ -d "$BOT_HOME/skills" ] && [ -n "$(ls -A "$BOT_HOME/skills" 2>/dev/null)" ]; then
     echo "Refusing to overwrite non-empty $BOT_HOME/skills — back up or merge manually."
   else
     [ -f "$BOT_HOME/SOUL.md" ] && [ ! -f "$BOT_HOME/SOUL.md.bak" ] && cp "$BOT_HOME/SOUL.md" "$BOT_HOME/SOUL.md.bak"
     cp orca-paperboy-bot/SOUL.md "$BOT_HOME/SOUL.md"
     mkdir -p "$BOT_HOME/skills"
     cp -R orca-paperboy-bot/skills/. "$BOT_HOME/skills/"
   fi
   ```
3. Orca links `skills/` into the agent skill directories automatically.

### Optional: Pair with the companion Python toolkit

If you cloned this repository and want deterministic parallel collection, parity validation, and instant themed HTML rendering (saving 90%+ tool calls and tokens compared to ad-hoc shell loops), give PaperBoy the absolute path to your cloned `tools/` directory during setup so it records `Toolkit path:` in `memory/briefing-config.md`:

```sh
TOOLS_DIR="/path/to/orca-paperboy-bot/tools"
test -n "$TOOLS_DIR" && python3 -B "$TOOLS_DIR/collect_briefing.py" --help
test -n "$TOOLS_DIR" && python3 -B "$TOOLS_DIR/render_briefing.py" --help
```

All scripts use Python 3.9+ standard library only (zero third-party pip packages required) and work across macOS, Linux (`orca-ide` or `orca`), and Windows (`orca.cmd`).

### Re-sharing via an Orca Share Link

From your installed bot's **Settings → Share** page, Orca exports a filtered bot package (`dev.orca.bot-sharing/bot.json`, `SOUL.md`, `skills/<name>/` files, and selected schedules), excluding repository-only directories such as `README.md`, `LICENSE`, `tools/`, `scripts/`, `docs/`, and `.github/`.

## Validation & Tests

Run the repository validator, its built-in negative self-tests, and the companion toolkit unit tests locally (also enforced in GitHub Actions CI across Linux Python 3.9/3.12, macOS, Windows, and `gitleaks`; commits are verified to use GitHub noreply identities):

```sh
python3 scripts/validate_bot.py
python3 scripts/validate_bot.py --self-test
python3 -B -m unittest discover -s tools/tests -p 'test_*.py' -v
```

## License

MIT License — see [LICENSE](LICENSE).
