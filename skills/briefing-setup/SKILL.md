---
name: briefing-setup
description: Discover local and paired Orca environments, verify read-only helper CLIs (gh, git), confirm briefing scope and preferences with the owner, and save memory/briefing-config.md.
---

# Briefing Setup

Run this skill automatically on your first session (when `memory/briefing-config.md` does not exist yet), or whenever your owner asks to add or remove environments, change timezone/preferences, or reconfigure the companion toolkit path.

Never assume remote hostnames, timezones, or private repositories. Always discover them live from Orca.

## Procedure

1. **Discover Orca environments and local helper CLIs (read-only):**
   ```sh
   ORCA_BIN="${ORCA_CLI_COMMAND:-$(command -v orca-ide || command -v orca || echo orca)}"
   "$ORCA_BIN" environment list --json
   "$ORCA_BIN" bot list --environment local --json
   gh auth status 2>&1 || true
   ```
   - `local` is always available. `environment list --json` returns any saved paired Orca servers (each with its stable `id` and display `name`).
   - Record whether `gh` is signed in (needed for live PR verification via `gh pr view`) and note the host's local timezone.

2. **Ask your owner to confirm setup preferences:**
   Present the discovered environments and CLI availability concisely and ask your owner to confirm:
   - **Environments to scan:** `local` only, or `local` plus specific paired environments (or all discovered paired environments).
   - **Known unverifiable sources (optional):** Any repository glob patterns (such as `private-org/*`) that `gh` cannot access and should be skipped and disclosed cleanly in `memory/unverifiable-sources.md`. Default is none.
   - **Optional read-only stall nudges (`Stall nudges: disabled` by default):** Whether to allow sending at most one plain read-only status inquiry (`orca orchestration send [--on <server>] --to bot:<name> --type question --subject 'Status check on item <n>' --body '...'`, never asking to mutate or close) when an owner-answered item has stalled `>4h` or live evidence proves a blocker obsolete. Keep `Stall nudges: disabled` unless explicitly opted in.
   - **Optional companion toolkit path:** If your owner cloned `orca-paperboy-bot`, record the absolute path to its `tools/` directory so scripts work reliably even when the desktop app does not inherit shell environment variables.
   - **Weekday schedule reminder:** Remind your owner that the packaged **Weekday morning briefing (07:00)** schedule arrives **paused** in Orca and can be turned on in **Settings -> Automations** whenever they are ready.

3. **Save configuration cleanly (owner-only permissions):**
   - Write `memory/briefing-config.md` (`chmod 600` on POSIX) using the format below.
   - If `memory/dismissals.md` does not exist yet, create it with a short header and zero entries (`chmod 600`).
   - If `memory/unverifiable-sources.md` does not exist yet, create it with a short header and only the owner-approved exclusion lines (`chmod 600`).
   - Add one dated summary line to `MEMORY.md` (for example: `- YYYY-MM-DD Configured PaperBoy briefing scope in memory/briefing-config.md.`).

## Config File Format (`memory/briefing-config.md`)

```markdown
# PaperBoy Briefing Config

Last verified: YYYY-MM-DD UTC
Environments: local
Stall nudges: disabled
Timezone: host-local
Toolkit path: none
```

- For paired environments, list `local` followed by each approved environment ID or name separated by commas (for example `Environments: local, <env_id>`).
- Never store auth headers, API values, or unrelated host paths in `memory/briefing-config.md`.
