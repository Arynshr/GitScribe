"""Pre-send filter for data leaving the machine (security.md section 3).

Pure functions, stdlib only: secret redaction + a file deny-list. This is the
building block of the egress gateway; every outbound payload must pass through
`prepare_payload` before reaching a provider. Idempotent and deterministic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import PurePath

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("api-key", re.compile(r"\b(?:sk-ant-|sk-|gsk_)[A-Za-z0-9_\-]{20,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
)
_ASSIGNMENT = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY)[A-Z0-9_]*)(\s*[:=]\s*)([\"']?)([^\s\"']{6,})\3"
)

DENY_GLOBS: tuple[str, ...] = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "id_rsa*", "id_ed25519*",
    "id_ecdsa*", "credentials", "credentials.*", ".netrc", ".npmrc", ".pypirc", "*.keystore",
)
_ALLOWED_TEMPLATES = (".env.example", ".env.sample", ".env.template")


@dataclass(frozen=True)
class Redaction:
    text: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def redact(text: str) -> Redaction:
    counts: dict[str, int] = {}

    def sub(kind: str):
        def _r(_m: re.Match[str]) -> str:
            counts[kind] = counts.get(kind, 0) + 1
            return f"[REDACTED:{kind}]"

        return _r

    for kind, pat in _PATTERNS:
        text = pat.sub(sub(kind), text)

    def assign(m: re.Match[str]) -> str:
        if m.group(4).startswith("[REDACTED:"):
            return m.group(0)
        counts["assignment"] = counts.get("assignment", 0) + 1
        return f"{m.group(1)}{m.group(2)}{m.group(3)}[REDACTED:assignment]{m.group(3)}"

    return Redaction(_ASSIGNMENT.sub(assign, text), counts)


def is_denied(path: str, extra_globs: tuple[str, ...] = ()) -> bool:
    """True if a file must never be sent (matches deny globs on any path component)."""
    parts = PurePath(path.replace("\\", "/")).parts
    name = parts[-1] if parts else ""
    if name in _ALLOWED_TEMPLATES:
        return False
    if any(fnmatch(p, g) for p in parts for g in (*DENY_GLOBS, *extra_globs)):
        return True
    # extra globs may be path patterns (`secrets/*`): match every trailing sub-path as well
    suffixes = ["/".join(parts[i:]) for i in range(len(parts))]
    return any(fnmatch(sfx, g) for sfx in suffixes for g in extra_globs if "/" in g)


def prepare_payload(text: str, paths: list[str] | None = None, extra_deny: tuple[str, ...] = ()) -> Redaction:
    """Gate for an outgoing payload: refuses denied files, then redacts secrets."""
    for p in paths or []:
        if is_denied(p, extra_deny):
            raise PermissionError(f"refusing to send denied file: {p}")
    return redact(text)


def guard_paths(paths: list[str]) -> None:
    """Refuse to include private files in a prompt sent to a hosted model: the built-in deny-list
    plus the user's own `egress.never_send_globs`."""
    from gitscribe.core import egress_gateway

    prepare_payload("", paths, egress_gateway.never_send_globs())
