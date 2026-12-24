#!/usr/bin/env python3
"""Unit tests for PaperBoy's portable briefing collector, human-first renderer, and secret redaction."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS_DIR)

import _secrets
import collect_briefing
import render_briefing


class TestRedaction(unittest.TestCase):
    def test_redacts_secrets_and_preserves_ordinary_titles(self):
        addr = "alice" + "@customer.invalid"
        self.assertEqual(_secrets.redact_text(f"Contact {addr} for help"), "Contact [redacted-email] for help")
        self.assertEqual(_secrets.redact_text("pkg" + "@1.2.3-beta.1"), "pkg" + "@1.2.3-beta.1")

        # Ordinary titles (including prose with colons, hyphens, and LLM max_tokens) must NOT be withheld (R3/R4)
        for ok_title in (
            "Update password reset flow",
            "Rotate API key for staging",
            "Design tokens: update colours",
            "Password: reset flow broken",
            "Password: re-enable reset flow",
            "Fix auth token: expired handling",
            "Auth token: follow-up on expiry",
            "Raise max_tokens=4096",
            "Fix src/components/dashboard/briefing-card-layout.tsx",
        ):
            self.assertEqual(collect_briefing.title(ok_title), ok_title, f"unexpectedly withheld: {ok_title}")

        # Actual embedded env, colon, quoted, unclosed-quote, inner-quote, and escaped JSON secrets ARE redacted
        for sample, leak in (
            ("DB_" + "PASSWORD=SuperSecret123", "SuperSecret123"),
            ("DB_" + "PASS" + 'WORD="' + "hunter2_unclosed", "hunter2"),
            ("DB_" + "PASS" + 'WORD="' + "it's-hunter2-long\"", "hunter2-long"),
            ("AWS_" + "SECRET_ACCESS_KEY" + "=" + "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXU"),
            ("AWS_" + "SECRET_ACCESS_KEY" + ": " + "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXU"),
            ("POSTGRES_" + "PASS" + "WORD: " + "S3cr3tValue99", "S3cr3tValue99"),
            ("client_" + "sec" + "ret: " + "abc123def456", "abc123def456"),
            ("pass" + 'word: "p' + '@ssw0rd!"', "ssw0rd"),
            ("pass" + "word: hunter2", "hunter2"),
            ("SECRET_" + "KEY=my-signing-secret-99", "my-signing-secret-99"),
            ("tok" + "en=abc123xyz789", "abc123xyz789"),
            ('{"pass' + 'word": "hunter2-secret"}', "hunter2-secret"),
            (r'{\"pass' + r'word\": \"hunter2-escaped\"}', "hunter2-escaped"),
        ):
            out = _secrets.redact_text(sample)
            self.assertIn("[redacted-secret]", out, f"failed to redact {sample}")
            self.assertNotIn(leak, out, f"leaked {leak} in {out}")

        # Linear-time performance (ReDoS guard): 20,000 unbroken chars must finish in <0.25s
        import time as _time
        t0 = _time.monotonic()
        _ = _secrets.redact_text("a" * 20000)
        self.assertLess(_time.monotonic() - t0, 0.25)

        self.assertEqual(
            collect_briefing.title("Deploy with pass" + "word=SuperSecret123"),
            "[sensitive title withheld]",
        )
        # Trailing colon without a value is NOT corrupted or treated as an embedded secret (S3)
        self.assertEqual(collect_briefing.title("Enter the API key:"), "Enter the API key:")

        # Full multiline PEM and truncated PEM (no END line)
        pem_hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
        pem_ftr = "-----END " + "RSA PRIVATE KEY-----"
        body = "MIIEOWIBAAKCAQEASECRETKEYBODYLINE9999999"
        out_full = _secrets.redact_text(f"before\n{pem_hdr}\n{body}\n{pem_ftr}\nafter")
        self.assertNotIn(body, out_full)
        self.assertIn("[redacted-private-key]", out_full)
        self.assertIn("after", out_full)

        out_trunc = _secrets.redact_text(f"err:\n{pem_hdr}\n{body}\nMOREKEYBODY")
        self.assertNotIn(body, out_trunc)
        self.assertNotIn("MOREKEYBODY", out_trunc)
        self.assertIn("[redacted-private-key]", out_trunc)

        for tok in ("ghu_" + "A" * 24, "glpat-" + "B" * 20, "xoxe-" + "C" * 16, "npm_" + "D" * 24):
            out = _secrets.redact_text("val=" + tok)
            self.assertNotIn(tok, out)
            self.assertIn("[redacted-secret]", out)


class TestConfigAndStalled(unittest.TestCase):
    def test_missing_config_and_both_nudge_spellings(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = collect_briefing.parse_briefing_config(os.path.join(td, "missing.md"))
            self.assertIsNone(cfg["environments"])
            self.assertFalse(cfg["stall_nudges"])
            self.assertEqual(collect_briefing.load_exclusions(os.path.join(td, "missing.md")), [])

            cfg_p = Path(td) / "briefing-config.md"
            cfg_p.write_text(
                "# PaperBoy Briefing Config\n"
                "Environments: local, env-remote-1\n"
                "stall_nudges: enabled\n"
                "Timezone: UTC\n",
                encoding="utf-8",
            )
            parsed = collect_briefing.parse_briefing_config(cfg_p)
            self.assertEqual(parsed["environments"], ["local", "env-remote-1"])
            self.assertTrue(parsed["stall_nudges"])
            self.assertEqual(parsed["timezone"], "UTC")

    def test_stalled_fires_even_after_quick_bot_acknowledgement(self):
        now = 1750050000
        ans = now - 20000  # 5.5h ago
        ack = ans + 30     # bot replied "Got it" 30 seconds after owner answered, then went silent >5h
        item = {"status": "working", "answeredAt": ans, "lastActivityAt": ack}
        events = [
            {"actor": {"kind": "owner"}, "kind": "answered", "at": ans},
            {"actor": {"kind": "bot"}, "kind": "commented", "at": ack},
        ]
        is_st, ans_at, touch_at, bot_after = collect_briefing.stalled(item, events, now)
        self.assertTrue(is_st)
        self.assertEqual(ans_at, ans)
        self.assertEqual(touch_at, ack)
        self.assertFalse(bot_after)

        # Bot acted >1h after answer, then went silent >4h: still stalled, bot_replied_after=True (S1)
        later = ans + 4000
        item_later = {"status": "working", "answeredAt": ans, "lastActivityAt": later}
        ev_later = [
            {"actor": {"kind": "owner"}, "kind": "answered", "at": ans},
            {"actor": {"kind": "bot"}, "kind": "commented", "at": later},
        ]
        is_st2, _, _, bot_after2 = collect_briefing.stalled(item_later, ev_later, now)
        self.assertTrue(is_st2)
        self.assertTrue(bot_after2)

        # Not stalled if bot just updated 10 minutes ago
        item_fresh = {"status": "working", "answeredAt": ans, "lastActivityAt": now - 600}
        self.assertFalse(collect_briefing.stalled(item_fresh, events, now)[0])
        # Not stalled if item is back at needs_you, waiting, planned, or scheduled (S1)
        for st in ("needs-you", "waiting", "planned", "scheduled"):
            self.assertFalse(
                collect_briefing.stalled({"status": st, "answeredAt": ans, "lastActivityAt": ack}, events, now)[0],
                f"status={st} should not be flagged stalled",
            )

    def test_timestamp_handles_python39_odd_fractional_digits(self):
        self.assertGreater(collect_briefing.timestamp("2026-12-24T07:00:00.5Z"), 0)
        self.assertGreater(collect_briefing.timestamp("2026-12-24T07:00:00.1234567Z"), 0)


class TestCollectAndRenderEndToEnd(unittest.TestCase):
    def test_end_to_end_live_orca_shapes_agent_wait_vanished_check_and_human_ui(self):
        now = 1750050000
        old_answer = now - 20000
        quick_ack = old_answer + 30

        def fake_execute(args):
            cmd = " ".join(args)
            if "environment list" in cmd:
                return 0, json.dumps({"ok": True, "result": {"environments": []}}).encode(), ""
            if "bot list" in cmd:
                return 0, json.dumps({
                    "ok": True,
                    "result": {
                        "bots": [
                            {"id": "bot-1", "name": "ReleaseBot"},
                            {"id": "bot-self", "name": "PaperBoy"},
                        ],
                        "unreachable": [],
                    },
                }).encode(), ""
            if "worktree ps" in cmd:
                return 0, json.dumps({
                    "ok": True,
                    "result": {
                        "worktrees": [
                            {
                                "worktreeId": "repo-1::/tmp/sample-repo",
                                "repoId": "repo-1",
                                "displayName": "web-app (release/v2.4)",
                                "workspaceKind": "git",
                                "defaultBranch": False,
                                "branch": "refs/heads/release/v2.4",
                                "path": "/tmp/sample-repo",
                                "isActive": True,
                                "hostId": "local",
                                "linkedPR": {"url": "https://github.com/Example-Org/Web-App/pull/7"},
                                "agents": [
                                    {
                                        "orcaSessionId": "chat-9",
                                        "state": "blocked",
                                        "agentWait": {"reason": "Approve deploying v2.4 to staging?"},
                                        "updatedAt": now - 600,
                                    }
                                ],
                            },
                            {
                                "worktreeId": "repo-1::/tmp/sample-main",
                                "repoId": "repo-1",
                                "displayName": "main",
                                "workspaceKind": "git",
                                "defaultBranch": True,
                                "branch": "refs/heads/main",
                                "path": "/tmp/sample-main",
                            },
                            {
                                "worktreeId": "folder:123",
                                "displayName": "scratch-folder",
                                "workspaceKind": "folder",
                                "isActive": True,
                            },
                        ]
                    },
                }).encode(), ""
            if "terminal list" in cmd:
                return 0, json.dumps({"ok": True, "result": {"terminals": []}}).encode(), ""
            if "bot item list" in cmd:
                # Only open items returned by live Orca (item 13 vanished since yesterday)
                return 0, json.dumps({
                    "ok": True,
                    "result": {
                        "items": [
                            {"number": 11, "title": "Approve v2.4 release", "status": "needs-you", "version": 3},
                            {"number": 12, "title": "Restart staging worker", "status": "working", "version": 2},
                        ]
                    },
                }).encode(), ""
            if "bot chats" in cmd:
                # Real Orca chat keys only: closed, home, id, lastActivityAt, lastAsked, lastSaid, self, title
                return 0, json.dumps({
                    "ok": True,
                    "result": {
                        "chats": [
                            {
                                "id": "chat-9",
                                "title": "Staging deploy check",
                                "lastActivityAt": now - 600,
                                "lastAsked": "Run staging deploy",
                                "lastSaid": "Prepared release notes.",
                                "closed": False,
                                "home": False,
                                "self": False,
                            },
                            {
                                "id": "chat-self",
                                "title": "Self chat",
                                "lastActivityAt": now - 100,
                                "lastSaid": "Should I push now?",
                                "closed": False,
                                "home": False,
                                "self": True,
                            },
                        ]
                    },
                }).encode(), ""
            if "bot item show 11" in cmd:
                return 0, json.dumps({
                    "ok": True,
                    "result": {
                        "item": {
                            "number": 11,
                            "title": "Approve v2.4 release",
                            "status": "needs-you",
                            "version": 3,
                            "question": "Ship v2.4 to production?",
                            "lastActivityAt": now - 1200,
                        },
                        "events": [],
                    },
                }).encode(), ""
            if "bot item show 12" in cmd:
                return 0, json.dumps({
                    "ok": True,
                    "result": {
                        "item": {
                            "number": 12,
                            "title": "Restart staging worker",
                            "status": "working",
                            "version": 2,
                            "answeredAt": old_answer,
                            "lastActivityAt": quick_ack,
                        },
                        "events": [
                            {"actor": {"kind": "owner"}, "kind": "answered", "at": old_answer},
                            {"actor": {"kind": "bot"}, "kind": "commented", "at": quick_ack},
                        ],
                    },
                }).encode(), ""
            if "bot item show 13" in cmd:
                return 0, json.dumps({
                    "ok": True,
                    "result": {
                        "item": {"number": 13, "title": "Rotate webhook", "status": "done", "version": 5},
                        "events": [],
                    },
                }).encode(), ""
            if args[0] == "gh":
                return 0, json.dumps({
                    "state": "OPEN",
                    "updatedAt": "2026-12-24T06:00:00Z",
                    "title": "Add streaming visual support",
                    "statusCheckRollup": [{"conclusion": "SUCCESS", "status": "COMPLETED"}],
                }).encode(), ""
            if args[0] == "git" and "merge-base" in cmd:
                return 1, b"", ""
            if args[0] == "git" and "rev-list" in cmd:
                return 0, b"2\n", ""
            if args[0] == "git" and "status" in cmd:
                return 0, b"", ""
            return 1, b"", "unexpected"

        with tempfile.TemporaryDirectory() as td:
            prev_path = Path(td) / "prev.json"
            prev_data = {"cards": {"item:local:13": {"t": "Rotate webhook", "v": "5"}}}
            prev_path.write_text(json.dumps(prev_data), encoding="utf-8")

            out_json = Path(td) / "today.json"
            out_html = Path(td) / "morning.html"
            with mock.patch.object(collect_briefing, "execute", side_effect=fake_execute):
                with mock.patch.object(collect_briefing.time, "time", return_value=now):
                    snap, log = collect_briefing.collect(
                        local=False,
                        offline=False,
                        exclusions_path=Path(td) / "none.md",
                        config_path=Path(td) / "none-cfg.md",
                        self_bot_id="bot-self",
                        previous_path=prev_path,
                    )
            collect_briefing.save(out_json, snap, log)
            loaded = render_briefing.load(out_json)

            self.assertEqual(loaded["open"], ["item:local:11", "item:local:12"])
            # Blocked agent from worktree ps --agent-wait surfaced chat-9; self chat was skipped
            self.assertEqual(loaded["decisions"], ["chat:local:chat-9", "item:local:11"])
            self.assertNotIn("chat:local:chat-self", loaded["cards"])
            self.assertTrue(loaded["cards"]["item:local:12"]["stalled"])
            # Repo slug normalized to lowercase + live CI summarized
            self.assertEqual(loaded["cards"]["pr:example-org/web-app#7"]["ci"], "All 1 CI check passing")
            self.assertEqual(loaded["cards"]["chat:local:chat-9"]["s"], "observed")

            html, reply = render_briefing.render(loaded, "", previous=prev_data, tz_name="UTC")
            render_briefing.private(out_html, html, bounded=False)

            self.assertIn("**2 decisions waiting on you**", reply)
            self.assertIn("[Approve v2.4 release](item:11)", reply)
            self.assertIn("Approve deploying v2.4 to staging?", reply)
            self.assertIn("1 resolved overnight", reply)
            self.assertIn("Closed or merged", html)
            self.assertIn("Rotate webhook", html)
            self.assertIn("Chat snapshot", html)
            self.assertIn("[hidden]{display:none!important}", html)
            self.assertNotIn("Unverified (auth/error)", html)
            self.assertNotIn("/tmp/sample-repo", html)
            self.assertNotIn("scratch-folder", html)

            # Bullet-prefixed dismissal hides matching (ref, version); version bump resurfaces it
            _, reply2 = render_briefing.render(
                loaded, "- item:local:11 | 3 | Approve v2.4 release\n", previous=prev_data, tz_name="UTC"
            )
            self.assertIn("**1 decision waiting on you**", reply2)
            _, reply3 = render_briefing.render(
                loaded, "- item:local:11 | 2 | Approve v2.4 release\n", previous=prev_data, tz_name="UTC"
            )
            self.assertIn("**2 decisions waiting on you**", reply3)

    def test_safe_web_url_allows_only_http_and_https(self):
        self.assertEqual(render_briefing.safe_web_url("javascript:alert(1)"), "")
        self.assertEqual(render_briefing.safe_web_url("orca://pair?code=123"), "")
        self.assertEqual(render_briefing.safe_web_url("vscode://file/tmp/repo"), "")
        self.assertEqual(render_briefing.safe_web_url("https://user:pass@example.org/"), "")
        self.assertEqual(
            render_briefing.safe_web_url("https://github.com/org/repo/pull/1"),
            "https://github.com/org/repo/pull/1",
        )

    def test_vanished_refs_never_crash_across_all_outcomes(self):
        """Blocker 1: vanished PR/item refs that are still open, offline, or unreadable must never crash probe parity."""
        now = 1750050000

        def run_case(offline=False, pr_mode="open", item_mode="open"):
            def fake_execute(args):
                cmd = " ".join(args)
                if "environment list" in cmd:
                    return 0, json.dumps({"ok": True, "result": {"environments": []}}).encode(), ""
                if "bot list" in cmd:
                    return 0, json.dumps({"ok": True, "result": {"bots": [{"id": "b1", "name": "OpsBot"}]}}).encode(), ""
                if "worktree ps" in cmd:
                    return 0, json.dumps({"ok": True, "result": {"worktrees": []}}).encode(), ""
                if "terminal list" in cmd:
                    return 0, json.dumps({"ok": True, "result": {"terminals": []}}).encode(), ""
                if "bot item list" in cmd:
                    return 0, json.dumps({"ok": True, "result": {"items": []}}).encode(), ""
                if "bot chats" in cmd:
                    return 0, json.dumps({"ok": True, "result": {"chats": []}}).encode(), ""
                if "bot item show 99" in cmd:
                    if item_mode == "fail":
                        return 1, b"", "not found"
                    if item_mode == "closed":
                        return 0, json.dumps({"ok": True, "result": {"item": {"number": 99, "title": "Old item", "status": "done", "version": 2}, "events": []}}).encode(), ""
                    return 0, json.dumps({"ok": True, "result": {"item": {"number": 99, "title": "Still open", "status": "in-progress", "version": 2}, "events": []}}).encode(), ""
                if args[0] == "gh":
                    if pr_mode == "fail":
                        return 1, b"", "network error"
                    if pr_mode == "merged":
                        return 0, json.dumps({"state": "MERGED", "updatedAt": "2026-12-24T05:00:00Z", "title": "Merged PR", "statusCheckRollup": []}).encode(), ""
                    return 0, json.dumps({"state": "OPEN", "updatedAt": "2026-12-24T05:00:00Z", "title": "Still open PR", "statusCheckRollup": []}).encode(), ""
                return 1, b"", "unexpected"

            with tempfile.TemporaryDirectory() as td:
                prev_p = Path(td) / "prev.json"
                prev_data = {
                    "cards": {
                        "item:local:99": {"t": "Old item", "v": "1"},
                        "pr:example-org/app#5": {"t": "Old PR", "v": "1"},
                    }
                }
                prev_p.write_text(json.dumps(prev_data), encoding="utf-8")
                out_p = Path(td) / "today.json"
                with mock.patch.object(collect_briefing, "execute", side_effect=fake_execute):
                    with mock.patch.object(collect_briefing.time, "time", return_value=now):
                        snap, log = collect_briefing.collect(
                            local=True, offline=offline,
                            exclusions_path=Path(td) / "x.md",
                            config_path=Path(td) / "c.md",
                            previous_path=prev_p,
                        )
                collect_briefing.save(out_p, snap, log)
                loaded = render_briefing.load(out_p)
                html, reply = render_briefing.render(loaded, "", previous=prev_data, tz_name="UTC")
                return loaded, html, reply

        # 1. Both still open -> restored as verified cards, zero crash
        loaded, _, _ = run_case(offline=False, pr_mode="open", item_mode="open")
        self.assertIn("item:local:99", loaded["cards"])
        self.assertIn("pr:example-org/app#5", loaded["cards"])
        # 2. gh failure + item read failure -> recorded as coverage gaps, zero crash
        loaded_fail, html_fail, _ = run_case(offline=False, pr_mode="fail", item_mode="fail")
        self.assertNotIn("item:local:99", loaded_fail["cards"])
        self.assertEqual(loaded_fail["errors"], 2)
        self.assertIn("No longer open (verify coverage)", html_fail)
        # 3. --offline -> skipped vanished PR cleanly as coverage gap, zero crash
        loaded_off, _, _ = run_case(offline=True, pr_mode="open", item_mode="closed")
        self.assertEqual(loaded_off["errors"], 1)
        # 4. Merged PR + closed item -> 2 resolved overnight
        _, html_done, reply_done = run_case(offline=False, pr_mode="merged", item_mode="closed")
        self.assertIn("2 resolved overnight", reply_done)
        self.assertIn("Closed or merged", html_done)

    def test_branch_checks_dirty_zero_commit_and_failed_probe_no_path_leak(self):
        """Blocker 2 + S4: dirty worktrees and zero-commit branches never say safe to clean up; failed git probes leak no paths."""
        fake_home = "/" + "Users" + "/alice"
        fake_repo = fake_home + "/w/repo"
        fake_broken = fake_home + "/w/broken"
        log = []
        # Dirty worktree with 0 unmerged commits
        with mock.patch.object(collect_briefing, "execute", side_effect=[
            (0, b"", ""), (0, b"0\n", ""), (0, b" M dirty.py\n", ""),
        ]):
            state, dirty = collect_briefing.check_branch(fake_repo, "refs/heads/feat", "refs/heads/main", log, ws_label="repo")
        self.assertEqual(state, "dirty_no_commits")
        self.assertTrue(dirty)

        # Clean zero-commit branch (HEAD == base)
        with mock.patch.object(collect_briefing, "execute", side_effect=[
            (0, b"", ""), (0, b"0\n", ""), (0, b"", ""), (0, b"abc123\n", ""), (0, b"abc123\n", ""),
        ]):
            state2, dirty2 = collect_briefing.check_branch(fake_repo, "refs/heads/fresh", "refs/heads/main", log, ws_label="repo")
        self.assertEqual(state2, "no_commits")
        self.assertFalse(dirty2)

        # Clean merged branch (HEAD != base, is-ancestor == 0)
        with mock.patch.object(collect_briefing, "execute", side_effect=[
            (0, b"", ""), (0, b"0\n", ""), (0, b"", ""), (0, b"abc123\n", ""), (0, b"def456\n", ""),
        ]):
            state3, dirty3 = collect_briefing.check_branch(fake_repo, "refs/heads/merged", "refs/heads/main", log, ws_label="repo")
        self.assertEqual(state3, "obsolete")
        self.assertFalse(dirty3)

        # Failed git probe (exit 128) must NOT leak home path into log
        with mock.patch.object(collect_briefing, "execute", return_value=(128, b"", "not a git repo")):
            state4, _ = collect_briefing.check_branch(fake_broken, "refs/heads/x", "refs/heads/main", log, ws_label="broken")
        self.assertEqual(state4, "unverified")
        self.assertNotIn(fake_home, json.dumps(log))

    def test_same_named_worktrees_do_not_collide_in_validation(self):
        """R1: two worktrees with identical display names (or non-Latin names) in different states must never collide."""
        now = 1750050000
        log = []
        ws1_path = "/tmp/wt-one/web"
        ws2_path = "/tmp/wt-two/web"
        with mock.patch.object(collect_briefing, "execute", side_effect=[
            # ws1 ("web"): clean obsolete
            (0, b"", ""), (0, b"0\n", ""), (0, b"", ""), (0, b"aaa111\n", ""), (0, b"bbb222\n", ""),
            # ws2 ("web"): dirty unmerged
            (1, b"", ""), (0, b"3\n", ""), (0, b" M app.py\n", ""),
        ]):
            b1 = len(log)
            st1, d1 = collect_briefing.check_branch(ws1_path, "refs/heads/f1", "refs/heads/main", log, ws_label="web")
            c1 = [p[0] for p in log[b1:]]
            b2 = len(log)
            st2, d2 = collect_briefing.check_branch(ws2_path, "refs/heads/f2", "refs/heads/main", log, ws_label="web")
            c2 = [p[0] for p in log[b2:]]

        self.assertEqual((st1, d1), ("obsolete", False))
        self.assertEqual((st2, d2), ("verified", True))
        self.assertNotEqual(c1[2], c2[2])  # status --porcelain keys are distinct by path hash
        snap = {
            "as_of": now, "orca_cli": "orca", "env_labels": {"local": "Local"}, "local_only": True,
            "errors": 0, "cards": {}, "open": [], "decisions": [],
            "workspaces": [
                {"t": "web", "kind": "git", "branch": st1, "branch_name": "f1", "checks": c1},
                {"t": "web", "kind": "git", "branch": st2, "dirty": True, "branch_name": "f2", "checks": c2},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            out_p = Path(td) / "today.json"
            collect_briefing.save(out_p, snap, log)
            loaded = render_briefing.load(out_p)
            html, _ = render_briefing.render(loaded, "", tz_name="UTC")
            self.assertIn("Clean · no unmerged commits", html)
            self.assertIn("Unmerged local branch · uncommitted changes", html)

    def test_vanished_item_null_result_does_not_crash(self):
        """Nit 1: malformed {"ok": true, "result": {"item": null}} becomes a coverage gap instead of AttributeError."""
        now = 1750050000
        def fake_execute(args):
            cmd = " ".join(args)
            if "bot list" in cmd:
                return 0, json.dumps({"ok": True, "result": {"bots": [{"id": "b1", "name": "OpsBot"}]}}).encode(), ""
            if "worktree ps" in cmd:
                return 0, json.dumps({"ok": True, "result": {"worktrees": []}}).encode(), ""
            if "terminal list" in cmd:
                return 0, json.dumps({"ok": True, "result": {"terminals": []}}).encode(), ""
            if "bot item list" in cmd:
                return 0, json.dumps({"ok": True, "result": {"items": []}}).encode(), ""
            if "bot chats" in cmd:
                return 0, json.dumps({"ok": True, "result": {"chats": []}}).encode(), ""
            if "bot item show 88" in cmd:
                return 0, json.dumps({"ok": True, "result": {"item": None}}).encode(), ""
            if "bot item show 89" in cmd:
                return 0, json.dumps({"ok": True, "result": {"item": {}}}).encode(), ""
            return 1, b"", "unexpected"

        with tempfile.TemporaryDirectory() as td:
            prev_p = Path(td) / "prev.json"
            prev_p.write_text(json.dumps({"cards": {
                "item:local:88": {"t": "Null item", "v": "1"},
                "item:local:89": {"t": "Empty item", "v": "1"},
            }}), encoding="utf-8")
            with mock.patch.object(collect_briefing, "execute", side_effect=fake_execute):
                with mock.patch.object(collect_briefing.time, "time", return_value=now):
                    snap, log = collect_briefing.collect(
                        local=True, offline=True,
                        exclusions_path=Path(td) / "x.md",
                        config_path=Path(td) / "c.md",
                        previous_path=prev_p,
                    )
            self.assertEqual(snap["errors"], 2)
            self.assertEqual(snap["cards"], {})
            collect_briefing.save(Path(td) / "today.json", snap, log)

    def test_save_preserves_cards_with_api_key_colon_title_and_stalled_decision_kpi_parity(self):
        """S3 + S6: saving never double-redacts JSON; stalled decision still counts in Needs decision KPI tile."""
        now = 1750050000
        snap = {
            "as_of": now,
            "orca_cli": "orca",
            "env_labels": {"local": "Local"},
            "local_only": True,
            "errors": 0,
            "cards": {
                "item:local:1": {
                    "t": "Enter the API key:",
                    "v": "2",
                    "s": "verified",
                    "state": "needs_you",
                    "bot": "OpsBot",
                    "environment": "local",
                    "stalled": True,
                    "answered_at": now - 20000,
                    "at": now - 16000,
                    "bot_replied_after": True,
                    "question": "Confirm staging key rotation?",
                },
                "item:local:2": {
                    "t": "Follow up second card",
                    "v": "1",
                    "s": "verified",
                    "state": "in_progress",
                    "bot": "OpsBot",
                    "environment": "local",
                },
            },
            "open": ["item:local:1", "item:local:2"],
            "decisions": ["item:local:1"],
            "workspaces": [],
        }
        log = [
            ["local bot item show 1", 0, "verified", now, "item:local:1", ""],
            ["local bot item show 2", 0, "verified", now, "item:local:2", ""],
        ]
        with tempfile.TemporaryDirectory() as td:
            out_p = Path(td) / "today.json"
            collect_briefing.save(out_p, snap, log)
            loaded = render_briefing.load(out_p)
            self.assertEqual(sorted(loaded["cards"].keys()), ["item:local:1", "item:local:2"])
            html, reply = render_briefing.render(loaded, "", tz_name="UTC")
            self.assertIn("**1 decision waiting on you**", reply)
            # KPI tile MUST show 1 (not 0) and never say "All clear"
            self.assertIn('<span class="pb-kpi-n">1</span><span class="pb-kpi-l">Needs decision</span>', html)
            self.assertNotIn("All clear", html)


if __name__ == "__main__":
    unittest.main()
