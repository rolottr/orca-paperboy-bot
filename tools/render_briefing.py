#!/usr/bin/env python3
"""Human-first, Orca-theme-aware inline HTML dashboard and plain-text parity renderer for PaperBoy."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
import re
import shlex
import sys
from urllib.parse import unquote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from collect_briefing import (
    DEFAULT_CONFIG,
    ID,
    REF,
    display_orca_cmd,
    parse_briefing_config,
    private,
    redact,
    sanitize,
    timestamp,
    title,
    validate,
)

DEFAULT_DISMISSALS = Path("memory/dismissals.md")
MAX_VISUAL_BYTES = 512 * 1024


def resolve_tz(tz_name=None):
    """Resolve optional IANA timezone name; returns (tzinfo, warning_or_None)."""
    if tz_name and tz_name.lower() not in {"host-local", "local", "auto"}:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(tz_name), None
        except Exception:
            fallback = datetime.now().astimezone().tzinfo or timezone.utc
            return fallback, f"Timezone '{tz_name}' unavailable; fell back to host local time."
    return datetime.now().astimezone().tzinfo or timezone.utc, None


def load(path):
    p = Path(path)
    d = json.loads(p.read_text(encoding="utf-8"))
    for name in ("coverage", "cards", "workspaces", "open", "decisions"):
        for i in range(d.get(name + "_parts", 0)):
            part = json.loads(Path(f"{p}.{name}{i}").read_text(encoding="utf-8"))
            if name != "cards":
                d.setdefault(name, []).extend(part)
                continue
            for ref, row in part:
                if ref in d["cards"]:
                    raise ValueError("duplicate card")
                d["cards"][ref] = row
    return d


def safe_web_url(url):
    """Allow strictly http:// and https:// links (Orca inline visuals only open web links)."""
    if not url or re.search(r"""[\s\\\x00-\x1f\x7f<>"']""", url):
        return ""
    try:
        p = urlsplit(url)
        if (
            p.scheme not in {"https", "http"}
            or not p.hostname
            or p.username is not None
            or p.port == 0
            or redact(unquote(url)) != unquote(url)
        ):
            return ""
        return url
    except ValueError:
        return ""


def plain(value):
    return re.sub(r"[\[\]()*\x60<>\\]", "", title(value, 260))


def human_age(row, now):
    at = timestamp(row.get("at", row.get("v")))
    if not now or not at or at < 10**9:
        return ""
    minutes = max(0, int((now - at) / 60))
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h ago"
    return f"{hours // 24}d ago"


def env_badge(env, env_labels):
    if not env or env == "local":
        return ""
    label = (env_labels or {}).get(env) or env
    return f'<span class="pb-pill pb-env">{escape(plain(label))}</span>'


def status_pill(ref, row):
    st = row.get("s")
    if st == "verified":
        if ref.startswith("pr:"):
            ci = row.get("ci") or ""
            if "failing" in ci.lower():
                return '<span class="pb-pill pb-err">' + escape(ci) + "</span>"
            return '<span class="pb-pill pb-ok">' + escape(ci or "Open PR · live") + "</span>"
        return '<span class="pb-pill pb-ok">Verified live</span>'
    if st == "observed":
        label = "Live terminal" if ref.startswith("terminal:") else ("Blocked agent" if ref.startswith("agent:") else "Chat snapshot")
        return '<span class="pb-pill pb-muted">' + label + "</span>"
    return '<span class="pb-pill pb-warn">Needs check</span>'


def focus_cmd(ref, row, orca_cli):
    env = row.get("environment") or (ref.split(":")[1] if ref.startswith(("chat:", "item:", "agent:")) else "local")
    cmd = []
    if ref.startswith("chat:") and re.fullmatch(ID, str(row.get("uid") or "")):
        _, env, chat = ref.split(":")
        cmd = ["bot", "chats", "open", chat, "--bot", str(row["uid"]), "--focus"]
    elif ref.startswith("terminal:"):
        cmd = ["terminal", "switch", "--terminal", ref.split(":")[1]]
    if cmd and re.fullmatch(ID, env) and "masked-" not in ref and "[redacted-" not in str(cmd):
        args = [orca_cli, *cmd]
        if env != "local":
            args.extend(["--environment", env])
        return shlex.join(args)
    return ""


def parse_dismissals(text):
    dismissed = set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("- "):
            line = line[2:].strip()
        bits = line.split(" | ", 2)
        if len(bits) == 3 and REF.fullmatch(bits[0]) and bits[1] != "unknown":
            dismissed.add((bits[0], bits[1]))
    return dismissed


def parity(expected, listed, count):
    if count != len(listed) or sorted(expected) != sorted(listed):
        raise ValueError("reply parity")


def render(d, dismissals="", previous=None, tz_name=None):
    d, log = sanitize(d, d.get("coverage", []))
    validate(d, log)
    tz, tz_warn = resolve_tz(tz_name)
    rows = d["cards"]
    env_labels = d.get("env_labels") or {}
    orca_cli = d.get("orca_cli") or display_orca_cmd()
    dismissed = parse_dismissals(dismissals)
    visible = {r for r, v in rows.items() if (r, str(v["v"])) not in dismissed}
    choices = set(d["decisions"]) & visible

    stalled_cards = []
    decide_cards = []
    pr_cards = []
    followup_cards = []
    planned_rows = []
    listed, reply_decisions, reply_stalled, reply_followups = [], [], [], []
    now = d.get("as_of")
    date_str = datetime.fromtimestamp(now, tz).strftime("%a, %d %b %Y") if now else ""

    for ref in sorted(visible, key=lambda r: (r not in choices, not rows[r].get("stalled"), r)):
        row = rows[ref]
        name = title(row["t"]) or "Untitled"
        bot_name = plain(row.get("bot") or "")
        env = row.get("environment") or (ref.split(":")[1] if ref.startswith(("chat:", "item:", "agent:")) else "local")
        state = row.get("state", "")
        age = human_age(row, now)
        copy_val = " | ".join([ref, str(row["v"]), name])
        web_url = safe_web_url(row.get("url"))
        cmd_str = focus_cmd(ref, row, orca_cli)

        # Build human-friendly pills (never raw item:local:14 clutter)
        pills = []
        if bot_name:
            pills.append(f'<span class="pb-pill pb-bot">{escape(bot_name)}</span>')
        elif row.get("workspace"):
            pills.append(f'<span class="pb-pill pb-bot">{escape(plain(row["workspace"]))}</span>')
        eb = env_badge(env, env_labels)
        if eb:
            pills.append(eb)
        if ref in choices and row.get("stalled"):
            pills.append('<span class="pb-pill pb-err">Needs decision</span>')
        pills.append(status_pill(ref, row))
        if age:
            pills.append(f'<span class="pb-age">{escape(age)}</span>')
        if timestamp(row.get("wake")):
            wstr = datetime.fromtimestamp(timestamp(row["wake"]), tz).strftime("%d %b %H:%M")
            pills.append(f'<span class="pb-age">Wakes {escape(wstr)}</span>')

        # Build clean action bar (web links + copy buttons, zero raw paths)
        actions = []
        if web_url:
            link_label = f"Open PR #{row['pr_num']}" if row.get("pr_num") else "Open on GitHub"
            actions.append(f'<a class="pb-btn pb-btn-link" rel="noopener noreferrer" href="{escape(web_url)}">{escape(link_label)}</a>')
        if bot_name and ref in choices:
            actions.append(
                f'<button type="button" class="pb-btn pb-copy-one" data-copy-text="reply open {escape(bot_name)}">'
                f'Copy “reply open {escape(bot_name)}”</button>'
            )
        if cmd_str:
            actions.append(
                f'<button type="button" class="pb-btn pb-copy-one" data-copy-text="{escape(cmd_str)}">'
                f"Copy open command</button>"
            )
        act_html = '<div class="pb-actions">' + "".join(actions) + "</div>" if actions else ""

        # Plain-text label for chat reply
        if ref.startswith("item:local:"):
            reply_label = f"[{plain(name)}](item:{ref.split(':')[-1]})"
        elif ref.startswith("item:"):
            env_name = env_labels.get(env) or env
            reply_label = f"**{plain(name)}** ({plain(env_name)} #{ref.split(':')[-1]})"
        else:
            reply_label = f"**{plain(name)}**"

        is_planned = state in {"planned", "scheduled"} and not row.get("stalled") and ref not in choices

        if is_planned:
            wake_txt = (
                "Wakes " + datetime.fromtimestamp(timestamp(row["wake"]), tz).strftime("%d %b %H:%M")
                if timestamp(row.get("wake"))
                else "Scheduled"
            )
            planned_rows.append(
                '<li class="pb-plan-row">'
                f'<label><input type="checkbox" class="pb-chk" data-copy="{escape(copy_val)}">'
                f'<span>{escape(name)}</span></label>'
                f'<span class="pb-plan-meta">{escape(bot_name or "Bot")} · {escape(wake_txt)}</span>'
                "</li>"
            )
            continue

        if ref in choices:
            question = plain(row.get("question")) or f"Needs your decision on {plain(name)}."
            rec = plain(row.get("recommendation")) or ""
            caveat = plain(row.get("caveat")) or ""
            body = f'<p class="pb-q">{escape(question)}</p>'
            if rec:
                body += f'<p class="pb-rec"><strong>Suggested:</strong> {escape(rec)}</p>'
            if caveat:
                body += f'<p class="pb-note-line">{escape(caveat)}</p>'
            card_html = (
                f'<article class="pb-card{" pb-card-stalled" if row.get("stalled") else ""}">'
                f'<div class="pb-card-top"><label class="pb-title"><input type="checkbox" class="pb-chk" data-copy="{escape(copy_val)}">'
                f'<span>{escape(name)}</span></label></div>'
                f'<div class="pb-meta">{"".join(pills)}</div>'
                f"{body}{act_html}</article>"
            )
            listed.append(ref)
            parts = [f"{reply_label} ({bot_name or 'Orca'}): {question}"]
            if rec:
                parts.append(f"Suggested: {rec}")
            if caveat:
                parts.append(f"Note: {caveat}")
            if bot_name:
                parts.append(f"reply open {bot_name}")
            reply_decisions.append("- " + " — ".join(parts))
            if row.get("stalled"):
                stalled_cards.append(card_html)
            else:
                decide_cards.append(card_html)
            continue

        # Non-decision visible cards: Stalled > PRs > Follow-up
        detail_txt = title(row.get("caveat"), 240)
        if row.get("stalled") and not detail_txt:
            ans_age = human_age({"at": row.get("answered_at")}, now) if row.get("answered_at") else ""
            if row.get("bot_replied_after"):
                detail_txt = f"You replied {ans_age or 'earlier'}; last activity was {age or 'earlier'} with no update since."
            else:
                detail_txt = f"You replied {ans_age or age or 'earlier'} and {bot_name or 'the bot'} has not followed up since."
        if ref.startswith("pr:") and row.get("repo"):
            pills.insert(0, f'<span class="pb-pill pb-bot">{escape(row["repo"])} #{escape(row.get("pr_num", ""))}</span>')
        card_html = (
            f'<article class="pb-card{" pb-card-stalled" if row.get("stalled") else ""}">'
            f'<div class="pb-card-top"><label class="pb-title"><input type="checkbox" class="pb-chk" data-copy="{escape(copy_val)}">'
            f'<span>{escape(name)}</span></label></div>'
            f'<div class="pb-meta">{"".join(pills)}</div>'
            + (f'<p class="pb-note-line">{escape(detail_txt)}</p>' if detail_txt else "")
            + f"{act_html}</article>"
        )
        if row.get("stalled"):
            stalled_cards.append(card_html)
            reply_stalled.append(f"- {reply_label} ({bot_name or 'Bot'}) — {detail_txt}")
        elif ref.startswith("pr:"):
            pr_cards.append(card_html)
        else:
            followup_cards.append(card_html)
            if ref.startswith("item:"):
                reply_followups.append(reply_label)

    parity(choices, listed, len(reply_decisions))
    total_rendered = len(stalled_cards) + len(decide_cards) + len(pr_cards) + len(followup_cards) + len(planned_rows)
    if total_rendered != len(visible):
        raise ValueError("card parity")

    # Resolved / vanished since previous briefing
    prev_cards = (previous or {}).get("cards", {})
    dropped = sorted(set(prev_cards) - visible)
    obsolete = {p[4] for p in log if p[2] == "obsolete"}
    resolved_items = []
    resolved_count = 0
    for ref in dropped:
        prev_title = title((prev_cards.get(ref) or {}).get("t") or ref, 100)
        if ref in rows:
            reason, cls = "Dismissed", "pb-muted"
        elif ref in obsolete:
            reason, cls = "Closed or merged", "pb-ok"
            resolved_count += 1
        else:
            reason, cls = "No longer open (verify coverage)", "pb-warn"
        resolved_items.append(
            f'<li><span class="pb-pill {cls}">{reason}</span> <span>{escape(prev_title)}</span></li>'
        )

    # Active git worktrees & clean branches with no unmerged commits
    ws_items = []
    clean_ws_count = 0
    for ws in d.get("workspaces", []):
        if ws.get("kind") == "folder":
            continue
        br_state = ws.get("branch")
        dirty = bool(ws.get("dirty"))
        if br_state == "obsolete" and not dirty:
            clean_ws_count += 1
            badge = '<span class="pb-pill pb-ok">Clean · no unmerged commits</span>'
        elif br_state == "no_commits":
            badge = '<span class="pb-pill pb-muted">No new commits · clean</span>'
        elif br_state == "dirty_no_commits":
            badge = '<span class="pb-pill pb-warn">No unmerged commits · uncommitted changes</span>'
        elif br_state == "verified" and dirty:
            badge = '<span class="pb-pill pb-warn">Unmerged local branch · uncommitted changes</span>'
        elif br_state == "verified":
            badge = '<span class="pb-pill pb-muted">Unmerged local branch</span>'
        else:
            badge = '<span class="pb-pill pb-muted">Active workspace</span>'
        bname = f" <code>{escape(ws['branch_name'])}</code>" if ws.get("branch_name") else ""
        ws_items.append(f"<li>{badge} <strong>{escape(title(ws['t']))}</strong>{bname}</li>")

    # Coverage notes (only true unverified gaps + helpful truncation/timezone notices)
    gaps = [p for p in log if p[2] == "unverified"]
    notices = [p for p in log if p[2] == "observed" and p[5]]
    if tz_warn:
        notices.append(["timezone", 0, "observed", now or 0, "", tz_warn])
    known = sorted({p[0] for p in gaps if p[5] in {"known source gap", "missing pairing", "unreachable environment"}})

    # Top 4 KPI tiles (Needs decision counts ALL choices, including any pinned under Stalled)
    kpi_html = (
        '<div class="pb-kpis">'
        f'<div class="pb-kpi{" pb-kpi-hi" if len(choices) else ""}"><span class="pb-kpi-n">{len(choices)}</span><span class="pb-kpi-l">Needs decision</span></div>'
        f'<div class="pb-kpi{" pb-kpi-alert" if len(stalled_cards) else ""}"><span class="pb-kpi-n">{len(stalled_cards)}</span><span class="pb-kpi-l">Stalled &gt;4h</span></div>'
        f'<div class="pb-kpi"><span class="pb-kpi-n">{len(pr_cards) + clean_ws_count}</span><span class="pb-kpi-l">PRs &amp; clean branches</span></div>'
        f'<div class="pb-kpi"><span class="pb-kpi-n">{resolved_count}</span><span class="pb-kpi-l">Resolved overnight</span></div>'
        "</div>"
    )

    sections = []
    if stalled_cards:
        sections.append(
            '<section class="pb-sec"><h2>Stalled after your reply</h2>' + "".join(stalled_cards) + "</section>"
        )
    empty_dec_msg = (
        '<p class="pb-empty">All open decisions are pinned under Stalled after your reply above.</p>'
        if choices
        else '<p class="pb-empty">All clear — no open decisions waiting on you.</p>'
    )
    sections.append(
        '<section class="pb-sec"><h2>Needs your decision</h2>'
        + ("".join(decide_cards) or empty_dec_msg)
        + "</section>"
    )
    if pr_cards or ws_items:
        pr_body = "".join(pr_cards)
        if ws_items:
            pr_body += (
                f'<details class="pb-details"{" open" if clean_ws_count else ""}>'
                f"<summary>Active git worktrees ({len(ws_items)}"
                + (f" · {clean_ws_count} clean with no unmerged commits" if clean_ws_count else "")
                + ")</summary><ul class=\"pb-list\">"
                + "".join(ws_items)
                + "</ul></details>"
            )
        sections.append('<section class="pb-sec"><h2>Pull requests &amp; branches</h2>' + pr_body + "</section>")
    if followup_cards:
        sections.append(
            '<section class="pb-sec"><h2>In progress &amp; follow-ups</h2>' + "".join(followup_cards) + "</section>"
        )
    if planned_rows:
        sections.append(
            f'<section class="pb-sec"><h2>Coming up ({len(planned_rows)})</h2>'
            '<ul class="pb-plan-list">' + "".join(planned_rows) + "</ul></section>"
        )
    if previous is not None:
        sections.append(
            '<section class="pb-sec"><h2>Resolved since yesterday</h2><ul class="pb-list">'
            + ("".join(resolved_items) or "<li>No cards closed or dismissed since the last briefing.</li>")
            + "</ul></section>"
        )
    if gaps or notices or previous is None:
        cov_lines = []
        if previous is None:
            cov_lines.append("<li>First run or no prior snapshot supplied (day-over-day diff starts next briefing).</li>")
        for target, rc, _, _, _, why in gaps:
            safe_target = re.sub(r"\s+-C\s+\S+", "", str(target))
            cov_lines.append(
                "<li>" + escape(f"{safe_target} — {why or 'probe failed'} (exit {rc if rc is not None else 'unavailable'})") + "</li>"
            )
        for target, _, _, _, _, why in notices:
            cov_lines.append("<li>" + escape(f"{target} — {why}") + "</li>")
        sections.append(
            f'<details class="pb-details"><summary>Verification &amp; coverage notes ({len(cov_lines)})</summary>'
            '<ul class="pb-list">' + "".join(cov_lines) + "</ul></details>"
        )

    page = (
        HEAD
        + escape(date_str)
        + "</small><h1>Morning briefing</h1>"
        + kpi_html
        + CONTROLS
        + "<main>"
        + "".join(sections)
        + "</main>"
        + SCRIPT
    )
    if len(page.encode("utf-8")) >= MAX_VISUAL_BYTES:
        raise ValueError("visual exceeds 512 KB Orca limit")

    # Build crisp, human-readable chat reply with exact decision parity
    header = f"**{len(reply_decisions)} {'decision' if len(reply_decisions) == 1 else 'decisions'} waiting on you**"
    reply_lines = [header]
    if reply_decisions:
        reply_lines.extend(reply_decisions)
    else:
        reply_lines.append("- None right now.")
    if reply_stalled:
        reply_lines.append("")
        reply_lines.append(f"**Stalled after your reply ({len(reply_stalled)}):**")
        reply_lines.extend(reply_stalled)

    summary_bits = [f"{len(planned_rows)} coming up"]
    if len(pr_cards):
        summary_bits.append(f"{len(pr_cards)} open PR{'s' if len(pr_cards) != 1 else ''}")
    if clean_ws_count:
        summary_bits.append(f"{clean_ws_count} clean branch{'es' if clean_ws_count != 1 else ''} with no unmerged commits")
    if previous is not None:
        summary_bits.append(f"{resolved_count} resolved overnight")
    reply_lines.append("")
    reply_lines.append(" · ".join(summary_bits))

    if gaps or known or d.get("local_only"):
        cov = f"Coverage: {len(gaps)} unverified check{'s' if len(gaps) != 1 else ''}"
        if known:
            cov += f" ({', '.join(known)})"
        if d.get("local_only"):
            cov += " · local only"
        reply_lines.append(cov + ".")
    if reply_followups:
        reply_lines.append("Active items: " + " · ".join(reply_followups))

    return page, "\n".join(reply_lines)


HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Morning briefing</title><style>
body{--pb-bg:#ffffff;--pb-fg:#171717;--pb-card:#f8fafc;--pb-card-fg:#171717;--pb-muted:#64748b;--pb-border:#e2e8f0;--pb-sec:#f1f5f9;--pb-sec-fg:#0f172a;--pb-acc:#e2e8f0;--pb-acc-fg:#0f172a;--pb-pri:#0f766e;--pb-ok-bg:#e6f4f1;--pb-warn-bg:#fef3c7;--pb-warn-fg:#b45309;--pb-err-bg:#fee2e2;--pb-err:#dc2626}
@media (prefers-color-scheme:dark){body{--pb-bg:#0f1419;--pb-fg:#e7eef5;--pb-card:#161e27;--pb-card-fg:#e7eef5;--pb-muted:#94a3b8;--pb-border:#263241;--pb-sec:#1e2936;--pb-sec-fg:#e2e8f0;--pb-acc:#283647;--pb-acc-fg:#f8fafc;--pb-pri:#2dd4bf;--pb-ok-bg:#123331;--pb-warn-bg:#382810;--pb-warn-fg:#fbbf24;--pb-err-bg:#3b181d;--pb-err:#f87171}}
html,body{margin:0;padding:0;background:var(--background,var(--pb-bg));color:var(--foreground,var(--pb-fg));font:14.5px/1.5 var(--font-sans,system-ui,-apple-system,sans-serif);overflow-wrap:anywhere}
[hidden]{display:none!important}
.pb-kicker{display:block;font-size:.8rem;color:var(--muted-foreground,var(--pb-muted));letter-spacing:.02em;margin-bottom:.15rem}
h1{font-size:1.35rem;margin:0 0 .7rem;font-weight:700}
h2{font-size:.95rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted-foreground,var(--pb-muted));margin:0 0 .55rem;font-weight:600}
.pb-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:.55rem;margin-bottom:.85rem}
.pb-kpi{background:var(--card,var(--pb-card));border:1px solid var(--border,var(--pb-border));border-radius:var(--radius,8px);padding:12px 14px}
.pb-kpi-hi{border-color:var(--primary,var(--pb-pri))}
.pb-kpi-alert{border-color:var(--destructive,var(--pb-err))}
.pb-kpi-n{display:block;font-size:1.4rem;font-weight:700;line-height:1.15}
.pb-kpi-l{display:block;font-size:.78rem;color:var(--muted-foreground,var(--pb-muted));margin-top:.15rem}
.pb-bar{display:flex;flex-wrap:wrap;align-items:center;gap:.45rem;margin:.25rem 0 .35rem}
.pb-bar progress{flex:1 1 7rem;height:.45rem;accent-color:var(--primary,var(--pb-pri))}
.pb-hint{font-size:.78rem;color:var(--muted-foreground,var(--pb-muted));margin:0 0 .85rem}
.pb-btn,.pb-bar button{background:var(--secondary,var(--pb-sec));color:var(--secondary-foreground,var(--pb-sec-fg));border:1px solid var(--border,var(--pb-border));border-radius:var(--radius,6px);padding:.3rem .6rem;font:inherit;font-size:.8rem;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;gap:.3rem}
.pb-btn:hover,.pb-bar button:hover,.pb-bar button[aria-pressed="true"]{background:var(--accent,var(--pb-acc));color:var(--accent-foreground,var(--pb-acc-fg))}
.pb-btn-link{color:var(--primary,var(--pb-pri));border-color:var(--border,var(--pb-border))}
.pb-status{font-size:.8rem;color:var(--primary,var(--pb-pri))}
.pb-sec{margin:1.15rem 0}
.pb-card{background:var(--card,var(--pb-card));color:var(--card-foreground,var(--pb-card-fg));border:1px solid var(--border,var(--pb-border));border-radius:var(--radius,8px);padding:16px;margin:.55rem 0}
.pb-card-stalled{border-inline-start:4px solid var(--destructive,var(--pb-err))}
.pb-title{display:flex;align-items:flex-start;gap:.55rem;font-weight:650;font-size:.98rem;cursor:pointer}
.pb-title input,.pb-plan-row input{margin-top:.22rem;accent-color:var(--primary,var(--pb-pri))}
.pb-meta{display:flex;flex-wrap:wrap;align-items:center;gap:.35rem;margin:.4rem 0 .5rem}
.pb-pill{display:inline-block;padding:.1rem .48rem;border-radius:999px;font-weight:600;font-size:.73rem}
.pb-bot{background:var(--secondary,var(--pb-sec));color:var(--secondary-foreground,var(--pb-sec-fg))}
.pb-env{background:var(--accent,var(--pb-acc));color:var(--accent-foreground,var(--pb-acc-fg))}
.pb-ok{background:var(--secondary,var(--pb-ok-bg));color:var(--primary,var(--pb-pri))}
.pb-warn{background:var(--muted,var(--pb-warn-bg));color:var(--pb-warn-fg)}
.pb-err{background:var(--muted,var(--pb-err-bg));color:var(--destructive,var(--pb-err))}
.pb-muted{background:var(--muted,var(--pb-sec));color:var(--muted-foreground,var(--pb-muted))}
.pb-age{font-size:.78rem;color:var(--muted-foreground,var(--pb-muted))}
.pb-q{margin:.25rem 0 .35rem;font-size:.94rem;font-weight:500}
.pb-rec{margin:.2rem 0;font-size:.87rem}
.pb-note-line{margin:.25rem 0 0;font-size:.84rem;color:var(--muted-foreground,var(--pb-muted))}
.pb-actions{display:flex;flex-wrap:wrap;gap:.45rem;margin-top:.65rem}
.pb-empty{font-size:.88rem;color:var(--muted-foreground,var(--pb-muted));margin:.2rem 0}
.pb-plan-list{list-style:none;margin:0;padding:0;background:var(--card,var(--pb-card));border:1px solid var(--border,var(--pb-border));border-radius:var(--radius,8px)}
.pb-plan-row{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:.5rem;padding:10px 14px;border-top:1px solid var(--border,var(--pb-border))}
.pb-plan-row:first-child{border-top:none}
.pb-plan-row label{display:flex;align-items:center;gap:.5rem;font-weight:500;cursor:pointer}
.pb-plan-meta{font-size:.8rem;color:var(--muted-foreground,var(--pb-muted))}
.pb-details{margin:.75rem 0;border:1px solid var(--border,var(--pb-border));border-radius:var(--radius,8px);padding:12px 16px;background:var(--card,var(--pb-card))}
.pb-details summary{font-weight:600;cursor:pointer;font-size:.88rem}
.pb-list{margin:.45rem 0 0;padding-left:1.1rem;font-size:.86rem}
.pb-list li{margin:.3rem 0}
.pb-fallback{width:100%;min-height:4.5rem;margin:.4rem 0 .8rem;padding:.5rem;border:1px solid var(--border,var(--pb-border));border-radius:var(--radius,6px);background:var(--card,var(--pb-card));color:var(--foreground,var(--pb-fg));font:12px/1.4 var(--font-mono,ui-monospace,monospace);box-sizing:border-box}
</style></head><body><small class="pb-kicker">PaperBoy · """

CONTROLS = """<div class="pb-bar"><progress aria-label="Checked"></progress>
<button id="hide" type="button" aria-pressed="false">Hide checked</button>
<button id="done" type="button" aria-pressed="false">Checked only</button>
<button id="copy" type="button">Copy done list for PaperBoy</button>
<span id="copy-status" class="pb-status" aria-live="polite"></span></div>
<p id="storage-hint" class="pb-hint">Ticks stay in this view while open — paste your copied done list to PaperBoy to keep them dismissed until new activity.</p>
<textarea id="copy-fallback" class="pb-fallback" hidden readonly aria-label="Copy text manually"></textarea>"""

SCRIPT = """<script>
const key="paperboy_done_items_v2",boxes=[...document.querySelectorAll(".pb-chk")];
let saved={},filter="all",canStore=false;
try{localStorage.setItem("__pb_t","1");localStorage.removeItem("__pb_t");canStore=true;saved=JSON.parse(localStorage.getItem(key)||"{}")||{}}catch{}
const id=x=>x.dataset.copy.split(" | ")[0],ver=x=>x.dataset.copy.split(" | ")[1];
function refresh(){
  boxes.forEach(x=>{const row=x.closest("article,li");if(row)row.hidden=filter==="done"?!x.checked:filter==="hide"&&x.checked});
  document.querySelector("progress").value=boxes.filter(x=>x.checked).length/(boxes.length||1);
  for(const m of["hide","done"])document.getElementById(m).setAttribute("aria-pressed",String(filter===m));
}
boxes.forEach(x=>{x.checked=canStore&&ver(x)!=="unknown"&&saved[id(x)]===ver(x);x.onchange=()=>{
  if(canStore){if(x.checked&&ver(x)!=="unknown")saved[id(x)]=ver(x);else delete saved[id(x)];
    try{localStorage.setItem(key,JSON.stringify(saved))}catch{}}
  refresh();
}});
for(const mode of["hide","done"])document.getElementById(mode).onclick=()=>{filter=filter===mode?"all":mode;refresh()};
async function copyText(text,label){
  const st=document.getElementById("copy-status"),fb=document.getElementById("copy-fallback");
  fb.hidden=true;
  try{await navigator.clipboard.writeText(text);st.textContent=label;return true}catch{}
  fb.value=text;fb.hidden=false;fb.focus();fb.select();
  let ok=false;try{ok=Boolean(document.execCommand("copy"))}catch{}
  if(ok){fb.hidden=true;st.textContent=label;return true}
  st.textContent="Select and copy from the box below.";return false;
}
document.getElementById("copy").onclick=()=>{
  const lines=boxes.filter(x=>x.checked).map(x=>x.dataset.copy);
  if(!lines.length){document.getElementById("copy-status").textContent="Check items first.";return}
  copyText(lines.join("\\n"),"Copied "+lines.length+" line(s) — paste to PaperBoy to save.");
};
document.querySelectorAll(".pb-copy-one").forEach(btn=>{
  btn.onclick=()=>copyText(btn.dataset.copyText,"Copied command.");
});
refresh()</script></body></html>"""


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Render PaperBoy's inline HTML briefing and plain-text parity reply.")
    parser.add_argument("snapshot", type=Path, help="Path to today.json produced by collect_briefing.py")
    parser.add_argument("--out", type=Path, required=True, help="Output HTML path (must not already exist)")
    parser.add_argument("--previous", type=Path, default=None, help="Optional previous briefing today.json for diffing")
    parser.add_argument("--dismissals", type=Path, default=DEFAULT_DISMISSALS, help="Optional memory/dismissals.md path")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Optional memory/briefing-config.md path")
    parser.add_argument("--timezone", default=None, help="Optional IANA timezone (default: config or host-local)")
    args = parser.parse_args(argv)
    try:
        cfg = parse_briefing_config(args.config)
        tz_name = args.timezone or cfg.get("timezone")
        dismissals_text = args.dismissals.read_text(encoding="utf-8") if args.dismissals and args.dismissals.is_file() else ""
        page, reply = render(
            load(args.snapshot),
            dismissals_text,
            load(args.previous) if args.previous else None,
            tz_name=tz_name,
        )
        private(args.out, page, bounded=False)
        print(reply)
        return 0
    except Exception as exc:
        detail = redact(str(exc))[:160]
        print(f"briefing rejected: {type(exc).__name__}" + (f": {detail}" if detail else ""), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
