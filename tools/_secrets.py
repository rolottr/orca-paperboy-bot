#!/usr/bin/env python3
"""Shared secret and email redaction helpers for PaperBoy's briefing collector and renderer."""

import re

# Full PEM private key block (multiline, JSON-escaped, or truncated mid-key to end of text)
PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----|[\s\S]*)"
)

TOKEN_BOUNDARY_RE_STR = (
    r"(^|[^A-Za-z0-9_]|\\[nrt]|(?:\x1b|\\u001[bB]|\\x1[bB]|\\033)\[[0-9;?]*[A-Za-z])"
)

TOKEN_PREFIX_PRECHECK_RE = re.compile(
    r"polar_oat_|polar_whs_|github_pat_|glpat-|sk-ant-|sk_live_|sk_test_|rk_live_|whsec_|"
    r"xox[abprse]-|xapp-|phx_|gh[posur]_|npm_|hf_|tvly-|vcp_|sk-|AIza|AKIA|ASIA|eyJ|"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
)

REAL_SECRET_RE = re.compile(
    TOKEN_BOUNDARY_RE_STR
    + r"("
    r"polar_oat_[A-Za-z0-9_\-]{12,}|"
    r"polar_whs_[A-Za-z0-9_\-]{12,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|"
    r"glpat-[A-Za-z0-9_\-]{16,}|"
    r"sk-ant-[A-Za-z0-9_\-]{16,}|"
    r"sk_live_[A-Za-z0-9_\-]{16,}|"
    r"sk_test_[A-Za-z0-9_\-]{16,}|"
    r"rk_live_[A-Za-z0-9_\-]{16,}|"
    r"whsec_[A-Za-z0-9_\-]{16,}|"
    r"xox[abprse]-[A-Za-z0-9\-]{12,}|"
    r"xapp-[A-Za-z0-9\-]{12,}|"
    r"phx_[A-Za-z0-9_\-]{16,}|"
    r"gh[posur]_[A-Za-z0-9]{20,}|"
    r"npm_[A-Za-z0-9]{20,}|"
    r"hf_[A-Za-z0-9]{20,}|"
    r"tvly-[A-Za-z0-9_\-]{16,}|"
    r"vcp_[A-Za-z0-9_\-]{16,}|"
    r"sk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{20,}|"
    r"AIza[0-9A-Za-z_\-]{20,}|"
    r"(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])|"
    r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{8,}"
    r")"
)

BEARER_LITERAL_RE = re.compile(
    TOKEN_BOUNDARY_RE_STR
    + r"(Bearer(?:\s+|%20)+(?:\\?[\"']|%22|%27)?)"
    r"(?!\{|\$|<|\[?REDACTED|\[?redacted|placeholder\b|example\b|dummy\b|x{8,}\b|0{8,}\b|YOUR_)"
    r"([A-Za-z0-9._\-+/=]{16,})",
    re.I,
)

EMAIL_RE = re.compile(
    r"""(?<![^\s<>|@:/\\",;()])[^\s<>|@:/\\",;()]+?(@|%40|%2540|&#64;)([\w.-]+(?:\.|%2[eE])[A-Za-z]{2,})\b"""
)
VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:-[\w-]+(?:\.[\w-]+)*)?(?:\+[\w.-]+)?")

# Linear-time (O(N), ReDoS-safe) secret-assignment matchers.
# Uses singular `token(?!s\b)` so LLM counts like `max_tokens=4096` and prose like `Design tokens: ...` are preserved.
_SECRET_KEY = r"[A-Za-z0-9_.-]{0,40}(?:password|passwd|secret|api[_-]?key|access[_-]?key|private[_-]?key|token(?!s\b))[A-Za-z0-9_.-]{0,40}"
_QUOTED_VAL = r"""(?:\\"(?:[^"\r\n])+\\"?|\\'(?:[^'\r\n])+\\'?|"(?:[^"\r\n])+"?|'(?:[^'\r\n])+'?)"""

# 1) Env/query assignments with '=' (handles prefixes/suffixes, inner apostrophes, escaped quotes, and unclosed quotes)
ENV_SECRET_RE = re.compile(
    rf"""(?i)(?<![A-Za-z0-9_])(?:\\?["'])?{_SECRET_KEY}(?:\\?["'])?\s*=\s*(?:{_QUOTED_VAL}|[^\s,"'}}\]]+)"""
)
# 2) Quoted JSON/YAML keys with ':' (handles escaped quotes and truncated values)
JSON_SECRET_RE = re.compile(
    rf"""(?i)(?:\\?["']){_SECRET_KEY}(?:\\?["'])\s*:\s*(?:{_QUOTED_VAL}|[^\s,"'}}\]]+)"""
)
# 3) Unquoted `KEY: <credential>` (including prefixed names like POSTGRES_PASSWORD: ... and client_secret: ...)
#    Matches quoted values (including punctuation/symbols) OR unquoted non-space values containing a digit or
#    credential punctuation ([_/+=]), so prose like "Password: re-enable reset flow" or "Auth token: follow-up on expiry" stays intact.
COLON_SECRET_RE = re.compile(
    rf"""(?i)(?<![A-Za-z0-9_]){_SECRET_KEY}\s*:\s*(?:{_QUOTED_VAL}|(?=[A-Za-z0-9._\-+/=@!#$%^&*]*[0-9_/+=])[A-Za-z0-9._\-+/=@!#$%^&*]{{6,}})"""
)


def redact_text(text):
    """Redact emails (preserving semver prereleases), PEM blocks, secrets, and key=value secret assignments."""
    if not text or not isinstance(text, str):
        return text

    def _replace_email(match):
        if match.group(1) == "@" and VERSION_RE.fullmatch(match.group(2)):
            return match.group(0)
        return "[redacted-email]"

    out = EMAIL_RE.sub(_replace_email, text)
    if TOKEN_PREFIX_PRECHECK_RE.search(out):
        if "PRIVATE KEY-----" in out:
            out = PEM_BLOCK_RE.sub("[redacted-private-key]", out)
        out = REAL_SECRET_RE.sub(lambda m: f"{m.group(1)}[redacted-secret]", out)
    if "bearer" in out.lower():
        out = BEARER_LITERAL_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted-bearer]", out)
    out = ENV_SECRET_RE.sub("[redacted-secret]", out)
    out = JSON_SECRET_RE.sub("[redacted-secret]", out)
    out = COLON_SECRET_RE.sub("[redacted-secret]", out)
    return out


def has_embedded_secret(text):
    """Return True only when text contains an actual secret assignment, PEM block, or token shape."""
    if not text or not isinstance(text, str):
        return False
    return bool(
        ENV_SECRET_RE.search(text)
        or JSON_SECRET_RE.search(text)
        or COLON_SECRET_RE.search(text)
        or REAL_SECRET_RE.search(text)
        or ("PRIVATE KEY-----" in text and PEM_BLOCK_RE.search(text))
        or ("bearer" in text.lower() and BEARER_LITERAL_RE.search(text))
    )
