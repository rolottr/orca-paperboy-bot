#!/usr/bin/env python3
"""Read-only, cross-platform Orca morning briefing collector with live PR/git/item verification."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _secrets import has_embedded_secret, redact_text


def resolve_orca_cmd():
    """Resolve Orca CLI executable across macOS, Linux (orca-ide), and Windows (orca.cmd)."""
    env_cmd = os.getenv("ORCA_CLI_COMMAND")
    if env_cmd:
        return shutil.which(env_cmd) or env_cmd
    candidates = ("orca-ide", "orca") if sys.platform.startswith("linux") else ("orca", "orca.cmd")
    for cand in candidates:
        found = shutil.which(cand)
        if found:
            return found
    return candidates[0]


def display_orca_cmd():
    env_cmd = os.getenv("ORCA_CLI_COMMAND")
    if env_cmd:
        return os.path.basename(env_cmd)
    if sys.platform.startswith("linux") and shutil.which("orca-ide"):
        return "orca-ide"
    return "orca"


ORCA = resolve_orca_cmd()
DEFAULT_CONFIG = Path("memory/briefing-config.md")
DEFAULT_EXCLUSIONS = Path("memory/unverifiable-sources.md")

REPO = r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*"
PR = re.compile(r"(?:https://github\.com/|pr:)(" + REPO + r")(?:/pull/|#)([1-9]\d*)\b", re.I)
ID = r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*"
REF = re.compile(rf"(?:item:{ID}:[1-9]\d*|chat:{ID}:{ID}|agent:{ID}:{ID}|terminal:{ID}|pr:{REPO}#[1-9]\d*)")
ASK = re.compile(
    r"(?i)\b(approval required|awaiting (?:your )?(?:sign-off|approval)|your decision|"
    r"waiting for you|shall I|should I|do you want|which option|please (?:approve|confirm)|"
    r"can you (?:confirm|choose|approve)|permission required)\b"
)
CLOSED = {"done", "closed", "cancelled", "canceled", "completed"}
OUTCOMES = {"unverified", "observed", "verified", "obsolete"}
AGENT_WAIT_STATES = {"blocked", "waiting", "permission", "needs_input", "needs-input", "awaiting_input"}

_LOG_LOCK = threading.Lock()


def redact(text):
    return redact_text(text) if isinstance(text, str) else text


def safe_ref(ref):
    masked = redact(ref)
    if masked == ref:
        return ref
    return ref.rsplit(":", 1)[0] + ":masked-" + hashlib.sha256(ref.encode()).hexdigest()[:16]


def norm_pr_ref(repo, num):
    return "pr:" + str(repo).lower() + "#" + str(num)


def title(text, limit=120):
    if isinstance(text, dict):
        text = text.get("text") or text.get("question")
    raw = " ".join(str(text or "").split())
    if has_embedded_secret(raw):
        return "[sensitive title withheld]"
    return redact(raw).replace("|", "–")[:limit]


def detect_self_bot_id(bot_home=None):
    """Read local bot.json id if running inside PaperBoy's home so PaperBoy never reports itself."""
    cand = Path(bot_home or os.getcwd()) / "bot.json"
    if not cand.is_file():
        return None
    try:
        meta = json.loads(cand.read_text(encoding="utf-8"))
        return str(meta["id"]) if isinstance(meta, dict) and meta.get("id") else None
    except Exception:
        return None


def parse_briefing_config(path):
    """Parse optional memory/briefing-config.md cleanly; missing file returns safe defaults."""
    cfg = {
        "environments": None,  # None => auto-discover local + all paired environments
        "stall_nudges": False,
        "timezone": "host-local",
        "toolkit_path": None,
    }
    if not path:
        return cfg
    p = Path(path)
    if not p.is_file():
        return cfg
    for raw in p.read_text(encoding="utf-8").splitlines():
        if ":" not in raw or raw.lstrip().startswith("#"):
            continue
        k, v = raw.split(":", 1)
        kl = re.sub(r"[\s_-]+", " ", k.strip().lower())
        val = v.strip()
        if kl == "environments":
            envs = [x.strip() for x in val.split(",") if x.strip()]
            if envs:
                cfg["environments"] = envs
        elif kl == "stall nudges":
            cfg["stall_nudges"] = val.lower() in {"enabled", "true", "yes", "on"}
        elif kl == "timezone" and val:
            cfg["timezone"] = val
        elif kl == "toolkit path" and val and val.lower() != "none":
            cfg["toolkit_path"] = val
    return cfg


def load_exclusions(path):
    """Load optional repo/source exclusion globs from memory/unverifiable-sources.md. Missing or empty => []."""
    if not path:
        return []
    p = Path(path)
    if not p.is_file():
        return []
    rules = [
        line[2:].split("|")[0].strip()
        for line in p.read_text(encoding="utf-8").splitlines()
        if line.startswith("- ") and line[2:].split("|")[0].strip()
    ]
    if any(not re.fullmatch(r"[\w.*?/-]+", rule) for rule in rules):
        raise ValueError("invalid exclusion list")
    return rules


def record(log, target, rc=None, status="unverified", ref="", why=""):
    entry = [redact(target), rc, status, int(time.time()), safe_ref(ref), why]
    with _LOG_LOCK:
        log.append(entry)
    return entry


def execute(args):
    env = dict(
        os.environ,
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GH_PROMPT_DISABLED="1",
        GH_NO_UPDATE_NOTIFIER="1",
    )
    try:
        p = subprocess.run(args, capture_output=True, timeout=15, env=env, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, ""
    except subprocess.TimeoutExpired:
        return None, b"", "timeout"
    except OSError:
        return None, b"", "unavailable"


def probe(args, log, target, ref="", key=None):
    rc, raw, why = execute(args)
    entry = record(log, target, rc, ref=ref, why=why or "command failed")
    if rc != 0:
        return None
    try:
        data = json.loads(raw)
        if args[0] == ORCA:
            if data.get("ok") is False:
                raise ValueError
            data = data["result"]
        if not isinstance(data, dict):
            raise ValueError
        if key == "item":
            item = data["item"]
            if not item.get("status") or str(item["number"]) != ref.split(":")[-1]:
                raise ValueError
            obsolete = bool(item.get("closedAt")) or item["status"] in CLOSED
        elif key == "pr":
            if data.get("state") not in {"OPEN", "MERGED", "CLOSED"}:
                raise ValueError
            obsolete = data["state"] != "OPEN"
        else:
            if key and not isinstance(data.get(key), list):
                raise ValueError
            obsolete = False
        with _LOG_LOCK:
            entry[2], entry[5] = ("obsolete" if obsolete else "verified"), ""
        return data
    except (ValueError, KeyError, TypeError, AttributeError):
        with _LOG_LOCK:
            entry[5] = "invalid response"
        return None


def _ws_tag(label, path=""):
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", title(label, 42) or "workspace").strip("-") or "workspace"
    if path:
        digest = hashlib.sha256(str(path).encode("utf-8", errors="replace")).hexdigest()[:6]
        return f"{cleaned}#{digest}"
    return cleaned


def ancestry(repo, branch, base, log=None, ws_label="workspace"):
    args = ["git", "-C", str(repo), "merge-base", "--is-ancestor", "--", branch, base]
    rc, _, why = execute(args)
    status = {0: "obsolete", 1: "verified"}.get(rc, "unverified")
    if log is not None:
        tag = ws_label if "#" in ws_label else _ws_tag(ws_label, repo)
        record(log, f"git[{tag}] merge-base --is-ancestor {branch} {base}", rc, status, why=why)
    return status


def check_branch(path, branch, base, log, ws_label="workspace"):
    tag = _ws_tag(ws_label, path)
    status = ancestry(path, branch, base, log, ws_label=tag)
    if status == "unverified":
        return "unverified", False

    rl_args = ["git", "-C", str(path), "rev-list", "--count", base + ".." + branch, "--"]
    rc, raw, why = execute(rl_args)
    count = raw.strip()
    if rc != 0 or not count.isdigit() or (int(count) == 0) != (status == "obsolete"):
        record(log, f"git[{tag}] rev-list --count {base}..{branch}", rc, "unverified", why=why or "unexpected count")
        return "unverified", False
    record(log, f"git[{tag}] rev-list --count {base}..{branch}", rc, status, why="")

    st_args = ["git", "-C", str(path), "status", "--porcelain"]
    st_rc, st_raw, st_why = execute(st_args)
    if st_rc != 0:
        record(log, f"git[{tag}] status --porcelain", st_rc, "unverified", why=st_why or "status failed")
        return "unverified", False
    dirty = bool(st_raw.strip())
    st_outcome = "verified" if (dirty or status != "obsolete") else "obsolete"
    record(log, f"git[{tag}] status --porcelain", st_rc, st_outcome, why="")

    if status == "verified":
        return "verified", dirty
    if dirty:
        return "dirty_no_commits", True

    # Clean worktree with 0 unmerged commits: distinguish fresh zero-commit branch (HEAD == base) from merged branch
    b_rc, b_sha, b_why = execute(["git", "-C", str(path), "rev-parse", "--verify", branch])
    m_rc, m_sha, m_why = execute(["git", "-C", str(path), "rev-parse", "--verify", base])
    if b_rc != 0 or m_rc != 0 or not b_sha.strip() or not m_sha.strip():
        record(log, f"git[{tag}] rev-parse --verify {branch} {base}", b_rc or m_rc, "unverified", why=b_why or m_why or "rev-parse failed")
        return "unverified", False
    if b_sha.strip() == m_sha.strip():
        record(log, f"git[{tag}] rev-parse --verify {branch} {base}", 0, "verified", why="")
        return "no_commits", False
    record(log, f"git[{tag}] rev-parse --verify {branch} {base}", 0, "obsolete", why="")
    return "obsolete", False


def timestamp(value):
    """Parse Unix sec/ms or ISO-8601 timestamps safely on Python 3.9+ (including 1- or 7-digit fractional seconds)."""
    try:
        if isinstance(value, str) and not value.isdigit():
            s = value.strip().replace("Z", "+00:00")
            # Python 3.9 fromisoformat only accepts 0, 3, or 6 fractional digits
            s = re.sub(
                r"\.(\d+)(?=[+-]\d\d:\d\d|$)",
                lambda m: "." + (m.group(1) + "000000")[:6],
                s,
            )
            return datetime.fromisoformat(s).timestamp()
        n = float(value)
        return n / 1000 if n > 10**11 else n
    except (TypeError, ValueError, OverflowError):
        return 0


def stalled(item, events, now):
    """Flag an active item as stalled if owner answered, status is active (not waiting/planned/needs_you), and silent >4h.

    Returns (is_stalled, answer_at, last_touch, bot_replied_after).
    """
    status = str(item.get("status") or "").replace("-", "_").lower()
    if status in CLOSED or status in {"needs_you", "waiting", "planned", "scheduled"}:
        return False, 0, 0, False
    answer = timestamp(item.get("answeredAt"))
    moved = timestamp(item.get("lastActivityAt") or item.get("updatedAt"))
    for event in events:
        at = timestamp(event.get("at"))
        if (event.get("actor") or {}).get("kind") == "owner" and (
            event.get("kind") == "answered" or (event.get("data") or {}).get("answers")
        ):
            answer = max(at, answer)
        moved = max(moved, at)
    if not answer:
        return False, 0, moved, False
    last_touch = max(moved, answer)
    bot_replied_after = bool(moved > answer + 300)
    return bool(now - last_touch > 14400), answer, last_touch, bot_replied_after


def read(env, args, log, key, ref=""):
    return probe([ORCA, *args, "--environment", env, "--json"], log, env + " " + shlex.join(args), ref, key)


def pages(env, args, key, log):
    seen = set()
    extra = []
    while True:
        page = read(env, [*args, *extra], log, key)
        if page is None:
            return
        if key == "bots":
            for unreach in page.get("unreachable") or []:
                label = unreach.get("name") or unreach.get("id") or str(unreach) if isinstance(unreach, dict) else str(unreach)
                record(log, f"{env} unreachable:{label}", why="unreachable environment")
        yield from page[key]
        cursor = page.get("nextCursor")
        if cursor and key == "items" and cursor not in seen:
            seen.add(cursor)
            extra = ["--cursor", cursor]
        elif (
            page.get("truncated")
            and key in {"worktrees", "terminals"}
            and not extra
            and isinstance(page.get("totalCount"), int)
        ):
            extra = ["--limit", str(page["totalCount"])]
        else:
            if cursor or page.get("truncated") or page.get("hasMore"):
                record(log, env + " " + shlex.join(args), why="incomplete pagination")
            return


def bot_rows(pair, log):
    env, uid, bot = pair
    items = list(pages(env, ["bot", "item", "list", "--bot", uid, "--limit", "100"], "items", log))
    chats = list(pages(env, ["bot", "chats", "--bot", uid], "chats", log))
    return env, uid, bot, items, chats


def pr_args(repo, n):
    return ["gh", "pr", "view", str(n), "-R", str(repo).lower(), "--json", "state,updatedAt,title,statusCheckRollup"]


def summarize_checks(rollup):
    if not rollup:
        return "No CI checks listed"
    failing = 0
    pending = 0
    passing = 0
    for chk in rollup:
        if not isinstance(chk, dict):
            continue
        concl = str(chk.get("conclusion") or chk.get("state") or "").upper()
        status = str(chk.get("status") or "").upper()
        if concl in {"FAILURE", "TIMED_OUT", "ERROR", "ACTION_REQUIRED", "CANCELLED"}:
            failing += 1
        elif status in {"QUEUED", "IN_PROGRESS", "PENDING"} or concl in {"PENDING", ""}:
            pending += 1
        else:
            passing += 1
    if failing:
        return f"{failing} CI check{'s' if failing != 1 else ''} failing"
    if pending:
        return f"{pending} CI check{'s' if pending != 1 else ''} still running"
    return f"All {passing} CI check{'s' if passing != 1 else ''} passing"


def pr_row(pair, rules, offline, log):
    repo_raw, n = pair
    repo = str(repo_raw).lower()
    ref = norm_pr_ref(repo, n)
    args = pr_args(repo, n)
    if offline or any(fnmatchcase(repo, rule.lower()) for rule in rules):
        record(log, shlex.join(args), ref=ref, why="offline" if offline else "excluded")
        data = None
    else:
        data = probe(args, log, shlex.join(args), ref, "pr")
    if data and data["state"] != "OPEN":
        return ref, None
    row = dict(
        t=title(data.get("title")) if data else f"{repo} #{n}",
        repo=repo,
        pr_num=str(n),
        v=(data or {}).get("updatedAt") or "unknown",
        s="verified" if data else "unverified",
        url="https://github.com/" + repo + "/pull/" + str(n),
    )
    if data:
        row["ci"] = summarize_checks(data.get("statusCheckRollup"))
        if not data.get("statusCheckRollup"):
            row["caveat"] = "No CI checks are listed."
    return ref, row


def is_local_abs_path(path):
    if not path or not isinstance(path, str):
        return False
    return path.startswith("/") or bool(re.match(r"^[A-Za-z]:[\\/]", path))


def resolve_environments(local_only, requested_envs, log):
    """Discover local + paired Orca environments dynamically via `orca environment list --json`."""
    if local_only:
        return ["local"], {}
    paired = probe([ORCA, "environment", "list", "--json"], log, "environment list", key="environments")
    env_entries = [p for p in (paired or {}).get("environments", []) if isinstance(p, dict) and p.get("id")]
    by_id = {str(p["id"]): str(p.get("name") or p["id"]) for p in env_entries}
    by_name = {str(p.get("name") or p["id"]): str(p["id"]) for p in env_entries}

    if requested_envs is None:
        envs = ["local"] + [str(p["id"]) for p in env_entries]
        return envs, by_id

    envs = []
    seen = set()
    for raw in requested_envs:
        if raw == "local":
            eid = "local"
        elif raw in by_id:
            eid = raw
        elif raw in by_name:
            eid = by_name[raw]
        else:
            record(log, raw, why="missing pairing")
            continue
        if eid not in seen:
            seen.add(eid)
            envs.append(eid)
    return envs or ["local"], by_id


def _load_previous_refs(previous_path):
    """Return set of previous item:/pr: refs from a prior today.json snapshot so vanished refs get live-verified."""
    if not previous_path:
        return set()
    p = Path(previous_path)
    if not p.is_file():
        return set()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        refs = set(d.get("cards", {}).keys())
        for i in range(d.get("cards_parts", 0)):
            part = json.loads(Path(f"{p}.cards{i}").read_text(encoding="utf-8"))
            for ref, _ in part:
                refs.add(ref)
        return {r for r in refs if r.startswith(("item:", "pr:"))}
    except Exception:
        return set()


def collect(
    local=False,
    offline=False,
    exclusions_path=DEFAULT_EXCLUSIONS,
    config_path=DEFAULT_CONFIG,
    requested_envs=None,
    self_bot_id=None,
    previous_path=None,
):
    log, cards, decisions, open_refs = [], {}, set(), set()
    workspaces, pairs, items, prs = [], [], {}, set()
    waiting_sessions = {}  # (env, session_id) -> wait info from worktree ps --agent-wait
    cfg = parse_briefing_config(config_path)
    rules = load_exclusions(exclusions_path)
    eff_envs = requested_envs if requested_envs is not None else cfg["environments"]
    skip_bot_id = self_bot_id if self_bot_id is not None else detect_self_bot_id()
    now = int(time.time())
    for rule in rules:
        record(log, rule, why="known source gap")

    envs, env_labels = resolve_environments(local, eff_envs, log)
    truncated_chats = 0

    for env in envs:
        bots = list(pages(env, ["bot", "list"], "bots", log))
        for b in bots:
            if b.get("server"):
                continue
            if skip_bot_id and str(b.get("id")) == str(skip_bot_id):
                continue
            pairs.append((env, b["id"], title(b.get("name") or b["id"])))

        trees = list(pages(env, ["worktree", "ps", "--since", "14d", "--agent-wait"], "worktrees", log))
        bases = {t["repoId"]: t.get("branch") for t in trees if t.get("defaultBranch") and t.get("repoId")}
        seen = set()
        for tree in trees:
            # Capture blocked/waiting agents surfaced by --agent-wait (even before chat listing)
            for ag in tree.get("agents") or []:
                if not isinstance(ag, dict):
                    continue
                ag_state = str(ag.get("state") or "").lower()
                ag_wait = ag.get("agentWait")
                if ag_state in AGENT_WAIT_STATES or ag_wait:
                    sid = ag.get("orcaSessionId") or ag.get("sessionId")
                    reason = ""
                    if isinstance(ag_wait, dict):
                        reason = ag_wait.get("reason") or ag_wait.get("message") or ag_wait.get("prompt") or ""
                    elif isinstance(ag_wait, str):
                        reason = ag_wait
                    info = {
                        "workspace": title(tree.get("displayName") or "Workspace"),
                        "state": ag_state or "waiting",
                        "reason": title(reason, 220) if reason else f"Agent is {ag_state or 'waiting for input'}.",
                        "at": ag.get("updatedAt") or tree.get("updatedAt") or now,
                    }
                    if sid:
                        waiting_sessions[(env, str(sid))] = info

            if not (tree.get("unread") or tree.get("isActive") or tree.get("agents")):
                continue
            if tree["worktreeId"] in seen:
                continue
            seen.add(tree["worktreeId"])
            for repo_raw, num in PR.findall(json.dumps([tree.get("linkedPR"), tree.get("linkedItems")])):
                prs.add((repo_raw.lower(), num))
            path, branch = tree.get("path"), tree.get("branch")
            base = bases.get(tree.get("repoId"))
            kind = tree.get("workspaceKind") or "git"
            ws = dict(
                t=title(tree.get("displayName")),
                environment=env,
                kind=kind,
                branch_name=branch.replace("refs/heads/", "") if isinstance(branch, str) else "",
            )
            if (
                env == "local"
                and tree.get("hostId", "local") == "local"
                and kind == "git"
                and branch
                and base
                and branch != base
                and is_local_abs_path(path)
                and all(re.fullmatch(r"refs/heads/[\w./-]+", r) for r in (branch, base))
            ):
                before = len(log)
                b_state, is_dirty = check_branch(path, branch, base, log, ws_label=ws["t"])
                ws["branch"] = b_state
                if is_dirty:
                    ws["dirty"] = True
                ws["checks"] = [p[0] for p in log[before:]]
            workspaces.append(ws)

        for t in pages(env, ["terminal", "list"], "terminals", log):
            if not t.get("connected") or t.get("orphaned"):
                continue
            ref = "terminal:" + t["handle"]
            if ref in cards and cards[ref]["environment"] != env:
                raise ValueError("terminal collision")
            cards[ref] = dict(
                t=title(t.get("title")),
                v=str(t.get("lastOutputAt") or "unknown"),
                environment=env,
                s="observed",
            )

    if not pairs:
        raise ValueError("no bots")

    def current_item(ref):
        _, env, number = ref.split(":")
        args = ["bot", "item", "show", number]
        result = read(env, args, log, "item", ref)
        if not result:
            return ref, None
        page = result
        seen_c = set()
        while page and page.get("nextCursor"):
            cursor = page["nextCursor"]
            if not isinstance(cursor, str) or cursor in seen_c:
                record(log, env + " item events", why="incomplete pagination")
                return ref, result  # Preserve page-1 item state so closed items never cause probe parity failure
            seen_c.add(cursor)
            page = read(env, args + ["--after", cursor], log, "events")
            if not page:
                return ref, result
            if str(page.get("item", {}).get("number")) != number:
                record(log, env + " item events", why="item changed")
                return ref, result
            result.setdefault("events", []).extend(page["events"])
        return ref, result

    matched_wait_keys = set()
    with ThreadPoolExecutor(max_workers=6) as pool:
        for env, uid, bot, listed, chats in pool.map(lambda p: bot_rows(p, log), pairs):
            for item in listed:
                items["item:" + env + ":" + str(item["number"])] = (item, bot)
            for chat in chats:
                if chat.get("closed") or chat.get("self"):
                    continue
                said = str(chat.get("lastSaid") or "")
                chat_at = timestamp(chat.get("lastActivityAt"))
                if len(said) >= 200 and chat_at > now - 14 * 86400:
                    truncated_chats += 1
                wait_key = (env, str(chat["id"]))
                wait_info = waiting_sessions.get(wait_key)
                if wait_info:
                    matched_wait_keys.add(wait_key)
                ask = bool(wait_info) or bool(ASK.search(said))
                if not (
                    ask
                    or said.rstrip().endswith("?")
                    or timestamp(chat.get("lastActivityAt")) > now - 86400
                ):
                    continue
                ref = "chat:" + env + ":" + str(chat["id"])
                row = dict(
                    t=title(chat.get("title") or "Untitled chat"),
                    v=str(chat.get("lastActivityAt") or "unknown"),
                    s="observed",
                    bot=bot,
                    uid=uid,
                    environment=env,
                )
                if ask:
                    decisions.add(ref)
                    row["question"] = wait_info["reason"] if wait_info else title(redact(said)[-220:], 220)
                    row["recommendation"] = (
                        "Open the chat to review and respond."
                        if not wait_info
                        else f"Unblock {bot} ({wait_info['state']})."
                    )
                cards[ref] = row

        # Surface any blocked/waiting workspace agents not tied to a listed bot chat
        for (env, sid), info in sorted(waiting_sessions.items()):
            if (env, sid) in matched_wait_keys or not re.fullmatch(ID, sid):
                continue
            ref = "agent:" + env + ":" + sid
            decisions.add(ref)
            cards[ref] = dict(
                t=info["workspace"],
                v=str(info["at"]),
                s="observed",
                bot="",
                workspace=info["workspace"],
                environment=env,
                question=info["reason"],
                recommendation="Review the waiting agent in Orca.",
            )

        for ref, result in pool.map(current_item, sorted(items)):
            listed, bot = items[ref]
            item = result["item"] if result else listed
            if item.get("closedAt") or item["status"] in CLOSED:
                continue
            open_refs.add(ref)
            found = [
                (r.lower(), n)
                for r, n in PR.findall(json.dumps([item.get(k) for k in ("description", "links", "title", "question", "wait")]))
            ]
            prs.update(found)
            status = item["status"].replace("-", "_")
            row = dict(
                t=title(item["title"]),
                v=str(item.get("version") or "unknown"),
                state=status,
                bot=bot,
                environment=ref.split(":")[1],
                s="verified" if result else "unverified",
            )
            if item.get("lastActivityAt"):
                row["at"] = item["lastActivityAt"]
            if item.get("snoozedUntil"):
                row["wake"] = item["snoozedUntil"]
            if status == "needs_you" or item.get("question"):
                decisions.add(ref)
                row["question"] = title(item.get("question"), 220)
                for key in ("recommendation", "caveat"):
                    if item.get(key):
                        row[key] = title(item[key])
            if result:
                is_stalled, ans_at, touch_at, bot_after = stalled(item, result.get("events", []), now)
                if is_stalled:
                    row["stalled"] = True
                    row["answered_at"] = ans_at
                    row["at"] = touch_at
                    if bot_after:
                        row["bot_replied_after"] = True
            if found:
                row["prs"] = sorted({norm_pr_ref(repo, n) for repo, n in found})
            cards[ref] = row

        for ref, row in pool.map(lambda p: pr_row(p, rules, offline, log), sorted(prs)):
            if row:
                cards[ref] = row

        # Live-verify vanished item:/pr: refs from the previous briefing without crashing on still-open or failed probes
        def verify_vanished_item(ref):
            _, env, number = ref.split(":")
            target = f"{env} bot item show {number}"
            rc, raw, why = execute([ORCA, "bot", "item", "show", number, "--environment", env, "--json"])
            if rc != 0:
                record(log, target, rc=rc, status="unverified", why=f"vanished {ref} unreadable: {why or 'probe failed'}")
                return ref, None
            try:
                envelope = json.loads(raw)
                if not isinstance(envelope, dict) or not envelope.get("ok") or not isinstance(envelope.get("result"), dict):
                    raise ValueError("invalid envelope")
                data = envelope["result"]
                item = data["item"]
                if not isinstance(item, dict) or not item.get("status"):
                    raise ValueError("missing item")
            except (ValueError, KeyError, TypeError):
                record(log, target, rc=rc, status="unverified", why=f"vanished {ref}: invalid response")
                return ref, None
            if item.get("closedAt") or item.get("status") in CLOSED:
                record(log, target, rc=0, status="obsolete", ref=ref, why="")
                return ref, None
            # Still open — restore card and record verified probe
            record(log, target, rc=0, status="verified", ref=ref, why="")
            return ref, data

        def verify_vanished_pr(pair):
            repo_raw, n = pair
            repo = str(repo_raw).lower()
            ref = norm_pr_ref(repo, n)
            args = pr_args(repo, n)
            target = shlex.join(args)
            if offline or any(fnmatchcase(repo, rule.lower()) for rule in rules):
                record(log, target, status="unverified", why=f"vanished {ref}: {'offline' if offline else 'excluded'}")
                return ref, None
            rc, raw, why = execute(args)
            if rc != 0:
                record(log, target, rc=rc, status="unverified", why=f"vanished {ref}: {why or 'probe failed'}")
                return ref, None
            try:
                data = json.loads(raw)
                if not isinstance(data, dict) or "state" not in data:
                    raise ValueError("missing state")
            except (ValueError, TypeError):
                record(log, target, rc=rc, status="unverified", why=f"vanished {ref}: invalid response")
                return ref, None
            if data["state"] != "OPEN":
                record(log, target, rc=0, status="obsolete", ref=ref, why="")
                return ref, None
            # Still open — restore PR card and record verified probe
            record(log, target, rc=0, status="verified", ref=ref, why="")
            row = dict(
                t=title(data.get("title")) or f"{repo} #{n}",
                repo=repo,
                pr_num=str(n),
                v=data.get("updatedAt") or "unknown",
                s="verified",
                url="https://github.com/" + repo + "/pull/" + str(n),
                ci=summarize_checks(data.get("statusCheckRollup")),
            )
            if not data.get("statusCheckRollup"):
                row["caveat"] = "No CI checks are listed."
            return ref, row

        prev_refs = _load_previous_refs(previous_path)
        vanished_items = sorted(r for r in prev_refs if r.startswith("item:") and r not in items and r.split(":")[1] in envs)
        vanished_prs = []
        seen_prs = {norm_pr_ref(r, n) for r, n in prs}
        for r in sorted(prev_refs):
            if r.startswith("pr:") and r not in seen_prs:
                body = r[3:]
                if "#" in body:
                    repo_s, num_s = body.rsplit("#", 1)
                    vanished_prs.append((repo_s.lower(), num_s))
        if vanished_items:
            for ref, data in pool.map(verify_vanished_item, vanished_items):
                if not data:
                    continue
                item = data["item"]
                open_refs.add(ref)
                status = str(item.get("status") or "open").replace("-", "_")
                row = dict(
                    t=title(item.get("title")),
                    v=str(item.get("version") or "unknown"),
                    state=status,
                    bot=title(item.get("botName") or item.get("bot") or ""),
                    environment=ref.split(":")[1],
                    s="verified",
                )
                if item.get("lastActivityAt"):
                    row["at"] = item["lastActivityAt"]
                if item.get("snoozedUntil"):
                    row["wake"] = item["snoozedUntil"]
                if status == "needs_you" or item.get("question"):
                    decisions.add(ref)
                    row["question"] = title(item.get("question"), 220)
                is_stalled, ans_at, touch_at, bot_after = stalled(item, data.get("events", []), now)
                if is_stalled:
                    row["stalled"] = True
                    row["answered_at"] = ans_at
                    row["at"] = touch_at
                    if bot_after:
                        row["bot_replied_after"] = True
                cards[ref] = row
        if vanished_prs:
            for ref, row in pool.map(verify_vanished_pr, vanished_prs):
                if row:
                    cards[ref] = row

    if truncated_chats:
        record(
            log,
            f"chat previews ({truncated_chats} truncated at 200 chars)",
            rc=0,
            status="observed",
            why="chat preview truncated at 200 chars; questions at the end of long replies may require opening the chat",
        )

    for row in cards.values():
        if row.get("prs"):
            notes = []
            for ref in row["prs"]:
                pr = cards.get(ref)
                short_pr = ref[3:]
                if not pr:
                    notes.append(f"PR {short_pr} is already merged or closed — recheck if this is still blocked.")
                elif pr["s"] == "unverified":
                    notes.append(f"PR {short_pr} could not be checked live.")
                else:
                    ci_txt = pr.get("ci") or pr.get("caveat") or "Check CI before merging"
                    notes.append(f"PR {short_pr} is open · {ci_txt}.")
                    if not row.get("url") and pr.get("url"):
                        row["url"] = pr["url"]
                        row["pr_num"] = pr.get("pr_num") or short_pr.rsplit("#", 1)[-1]
            row["caveat"] = " ".join([row.get("caveat", ""), *notes]).strip()

    snapshot = dict(
        cards=cards,
        workspaces=workspaces,
        open=sorted(open_refs),
        decisions=sorted(decisions),
        env_labels=env_labels,
        orca_cli=display_orca_cmd(),
        errors=sum(r[2] == "unverified" for r in log),
        local_only=local,
        as_of=now,
    )
    snapshot, log = sanitize(snapshot, sorted(log, key=lambda x: (x[0], x[3])))
    validate(snapshot, log)
    return snapshot, log


def sanitize(snapshot, log):
    def clean(value):
        if isinstance(value, str):
            return redact(value)
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            return {
                k: clean(v)
                for k, v in value.items()
                if k not in ("focus", "url") or redact(unquote(v or "")) == unquote(v or "")
            }
        return value

    cards = {safe_ref(ref): clean(row) for ref, row in snapshot["cards"].items()}
    if len(cards) != len(snapshot["cards"]):
        raise ValueError("redaction collision")
    return (
        clean(
            dict(
                snapshot,
                cards=cards,
                open=list(map(safe_ref, snapshot["open"])),
                decisions=list(map(safe_ref, snapshot["decisions"])),
            )
        ),
        clean(log),
    )


def validate(d, log):
    rows = d["cards"]
    if sorted(d["open"]) != sorted(r for r in rows if r.startswith("item:")):
        raise ValueError("open parity")
    choices = set(d["decisions"])
    if (
        len(choices) != len(d["decisions"])
        or not choices <= rows.keys()
        or any(
            r not in choices and (v.get("state") in {"needs_you", "needs-you"} or v.get("question"))
            for r, v in rows.items()
        )
    ):
        raise ValueError("decision parity")
    if d["errors"] != sum(p[2] == "unverified" for p in log):
        raise ValueError("coverage mismatch")
    evidence, git = {}, {}
    for target, rc, status, at, ref, why in log:
        git_one = rc == 1 and target.startswith("git") and " merge-base --is-ancestor " in target
        if (
            not target
            or not at
            or status not in OUTCOMES
            or (status not in {"unverified", "observed"} and rc != 0 and not (git_one and status == "verified"))
        ):
            raise ValueError("invalid probe")
        if target.startswith("git"):
            git[target] = status
        if ref:
            if ref.startswith("item:"):
                _, env, n = ref.split(":")
                expected = env + " bot item show " + n
            elif ref.startswith("pr:"):
                expected = shlex.join(pr_args(*ref[3:].split("#")))
            else:
                raise ValueError("unexpected evidence")
            if target != expected or not REF.fullmatch(ref):
                raise ValueError("wrong probe target")
            if ref in evidence:
                raise ValueError("duplicate probe")
            evidence[ref] = status
            if (status == "obsolete") == (ref in rows):
                raise ValueError("probe parity")
    for ref, row in rows.items():
        if not REF.fullmatch(ref) or row.get("state") in CLOSED or not row.get("v"):
            raise ValueError("invalid card")
        if row.get("s") not in OUTCOMES or (
            row["s"] not in {"unverified", "observed"} and evidence.get(ref) != row["s"]
        ):
            raise ValueError("missing evidence")
        if ref.startswith(("item:", "pr:")) and ref not in evidence:
            raise ValueError("missing probe")
        if any(pr not in evidence for pr in row.get("prs", [])):
            raise ValueError("missing PR check")
        if re.search(r"[|\s]", str(row["v"])):
            raise ValueError("invalid version")
    for ws in d.get("workspaces", []):
        br = ws.get("branch")
        if br == "obsolete" and ws.get("dirty"):
            raise ValueError("dirty obsolete branch")
        if br in ("verified", "obsolete", "no_commits", "dirty_no_commits"):
            checks = ws.get("checks", [])
            if (
                len(checks) < 3
                or " merge-base " not in checks[0]
                or " rev-list " not in checks[1]
                or " status --porcelain" not in checks[2]
            ):
                raise ValueError("missing git evidence")
            if br == "obsolete":
                if len(checks) < 4 or " rev-parse " not in checks[3] or any(git.get(c) != "obsolete" for c in checks[:4]):
                    raise ValueError("missing obsolete git evidence")
            elif any(git.get(c) not in ("verified", "obsolete") for c in checks[:3]):
                raise ValueError("missing git evidence")


def private(path, data, bounded=True):
    if bounded and len(data.encode("utf-8")) >= 25000:
        raise ValueError("snapshot too large")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    if not sys.platform.startswith("win"):
        try:
            os.chmod(str(path), 0o600)
        except OSError:
            pass


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def save(path, snapshot, log):
    snapshot, log = sanitize(snapshot, log)
    validate(snapshot, log)
    for name in ("coverage", "workspaces", "cards", "open", "decisions"):
        if name != "coverage" and len(encode(snapshot).encode("utf-8")) < 25000:
            break
        if name == "coverage":
            rows = log
        elif name == "cards":
            rows, snapshot[name] = sorted(snapshot[name].items()), {}
        else:
            rows, snapshot[name] = snapshot.get(name, []), []
        part, batch, size = 0, [], 2
        for row in rows:
            length = len(encode(row).encode("utf-8")) + 1
            if size + length >= 25000 and batch:
                private(f"{path}.{name}{part}", encode(batch))
                part, batch, size = part + 1, [], 2
            batch.append(row)
            size += length
        private(f"{path}.{name}{part}", encode(batch))
        snapshot[name + "_parts"] = part + 1
    private(path, encode(snapshot))


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Collect and live-verify PaperBoy's read-only Orca morning briefing.")
    parser.add_argument("--out", type=Path, required=True, help="Output JSON snapshot path (must not already exist)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Optional memory/briefing-config.md path")
    parser.add_argument("--exclusions", type=Path, default=DEFAULT_EXCLUSIONS, help="Optional memory/unverifiable-sources.md path")
    parser.add_argument("--previous", type=Path, default=None, help="Optional prior today.json so vanished refs are live-verified")
    parser.add_argument("--self-bot-id", default=None, help="Override PaperBoy's own bot UUID to skip self-reporting")
    parser.add_argument("--env", action="append", default=None, help="Limit scan to specific environment ID or name (repeatable)")
    parser.add_argument("--local-only", action="store_true", help="Scan local Orca only (skip paired environments)")
    parser.add_argument("--offline", action="store_true", help="Skip GitHub probes while still reading local/paired Orca")
    args = parser.parse_args(argv)
    try:
        snapshot, log = collect(
            local=args.local_only,
            offline=args.offline,
            exclusions_path=args.exclusions,
            config_path=args.config,
            requested_envs=args.env,
            self_bot_id=args.self_bot_id,
            previous_path=args.previous,
        )
        save(args.out, snapshot, log)
        print(
            json.dumps(
                dict(
                    cards=len(snapshot["cards"]),
                    open=len(snapshot["open"]),
                    decisions=len(snapshot["decisions"]),
                    errors=snapshot["errors"],
                )
            )
        )
        return 2 if snapshot["errors"] else 0
    except Exception as exc:
        detail = redact(str(exc))[:160]
        print(f"collection incomplete: {type(exc).__name__}" + (f": {detail}" if detail else ""), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
