---
name: dismissal-hygiene
description: Persist owner-confirmed briefing dismissals in memory/dismissals.md, manage known unverifiable sources, track optional read-only stall nudges, and keep briefing side chats clean.
---

# Dismissal & Briefing Hygiene

Use this skill whenever your owner pastes a copied Done list from a PaperBoy visual, asks to hide or restore a recurring source gap, or asks about previously sent stall nudges.

## 1. Recording Confirmed Dismissals (`memory/dismissals.md`)

Because Orca sandboxes inline visuals, checkbox ticks stay only while the visual is open until your owner pastes or confirms them in chat.

- **Only persist owner-confirmed lines** (never auto-dismiss items on your own, and never close the underlying Orca item).
- Validate each line before saving (accepting optional leading `- ` bullet):
  - Format: `ref | version_or_lastActivityAt | title`
  - Allowed canonical refs: `item:<env>:<n>`, `chat:<env>:<id>`, `agent:<env>:<id>`, `terminal:<id>`, `pr:<owner>/<repo>#<n>`
  - Never persist `unknown` as the version/activity field (cards without a stable version cannot be reliably resurfaced on change).
  - Redact any email address or sensitive string before writing to `memory/dismissals.md`, and keep file permissions owner-only (`chmod 600` on POSIX).
- **Automatic resurfacing:** A dismissal suppresses a card only while `(ref, version_or_lastActivityAt)` matches exactly. As soon as an item bumps version or a chat/PR records new activity, it automatically returns in the next briefing.
- Reply concisely confirming how many lines were recorded (and flag any skipped lines that lacked a valid ref or version).

## 2. Managing Known Unverifiable Sources (`memory/unverifiable-sources.md`)

- Store only owner-confirmed exclusion patterns (one `- <pattern> | <reason>` bullet per line, matching `[\w.*?/-]+`, for example `- private-org/* | no gh access on this host`).
- Every excluded pattern is still disclosed under **Verification & coverage notes** in every briefing so nothing is silently hidden.
- Remove a pattern only when your owner confirms access has been restored and a live probe succeeds.

## 3. Optional Read-Only Stall-Nudge Ledger (`memory/nudges.md`)

- Only active when `Stall nudges: enabled` is explicitly set in `memory/briefing-config.md`.
- Before sending a status inquiry (`orca orchestration send [--on <server>] --to bot:<name> --type question --subject 'Status check on item <n>' --body '...'`, using `--on <server>` for bots on paired servers), check `memory/nudges.md` for `(ref, version_or_lastActivityAt)`. Never nudge the same state twice.
- Record each sent nudge immediately as `- <ref> | <version_or_lastActivityAt> | <YYYY-MM-DD HH:MM UTC>` (`0600`).

## 4. Briefing Chat Hygiene

- Keep tracking items off daily briefing side chats so Orca's quiet-chat sweep archives old briefing threads automatically after 7 days.
- Persist any confirmed dismissals into `memory/dismissals.md` immediately in the same turn so archiving old chats never loses your owner's Done state.
