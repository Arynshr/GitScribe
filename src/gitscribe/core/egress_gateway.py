"""Egress gateway (security.md section 3, ADR 0007).

The single place that decides whether bytes may leave the machine and records
that they did. `egress.py` remains the pure pre-send filter (redaction +
deny-list); this module adds:

- offline switch (`GITSCRIBE_OFFLINE=1` or user-level `egress.offline`)
- endpoint policy: https only, except loopback
- download consent (hooks and CI never download; interactive prompt otherwise)
- one verified, size-capped, atomic download primitive
- an append-only ledger of destination / byte count / time, never payloads

Repo-level config cannot set `egress.*` (config_trust.USER_ONLY_KEYS). Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from gitscribe.core import paths

OFFLINE_ENV = "GITSCRIBE_OFFLINE"
ALLOW_DOWNLOADS_ENV = "GITSCRIBE_ALLOW_DOWNLOADS"
LEDGER_NAME = "egress_ledger.jsonl"
LEDGER_MAX_BYTES = 1_000_000
DEFAULT_MAX_DOWNLOAD_BYTES = 8 * 1024**3
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class EgressDenied(PermissionError):
    """Policy refused an outbound call or download."""


class DownloadError(RuntimeError):
    """A permitted download failed (network, size cap or checksum)."""


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _setting(name: str, cfg: dict | None) -> bool:
    """`egress.<name>` from the already-trusted `cfg`, else from the user-level
    file. Never from repo config."""
    if cfg is not None:
        return bool((cfg.get("egress") or {}).get(name, False))
    from gitscribe.core import config_trust

    path = config_trust.user_config_path()
    if path is None:
        return False
    try:
        return bool((config_trust._read_yaml(path).get("egress") or {}).get(name, False))
    except (OSError, ValueError):
        return False


def _list_setting(name: str, cfg: dict | None) -> list[str]:
    """A list-valued `egress.<name>`: from the trusted `cfg`, else the user-level file."""
    if cfg is not None:
        raw = (cfg.get("egress") or {}).get(name)
    else:
        from gitscribe.core import config_trust

        path = config_trust.user_config_path()
        if path is None:
            return []
        try:
            raw = (config_trust._read_yaml(path).get("egress") or {}).get(name)
        except (OSError, ValueError):
            return []
    return [str(item) for item in raw] if isinstance(raw, list) else []


def never_send_globs(cfg: dict | None = None) -> tuple[str, ...]:
    """User-level extra deny globs (`egress.never_send_globs`). Never read from repo config."""
    return tuple(_list_setting("never_send_globs", cfg))


def never_send_repo(cfg: dict | None = None, start: str | os.PathLike | None = None) -> str | None:
    """The `egress.never_send_repos` entry covering the current repository, or None. An entry covers
    that directory and everything below it, so one line can protect a whole client folder."""
    entries = _list_setting("never_send_repos", cfg)
    if not entries:
        return None
    root = paths.repo_root(start).resolve()
    for entry in entries:
        try:
            base = Path(entry).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if root == base or base in root.parents:
            return entry
    return None


def is_offline(cfg: dict | None = None) -> bool:
    return _truthy(os.environ.get(OFFLINE_ENV)) or _setting("offline", cfg)


def downloads_allowed(cfg: dict | None = None) -> bool:
    return _truthy(os.environ.get(ALLOW_DOWNLOADS_ENV)) or _setting("allow_downloads", cfg)


def is_loopback(host: str | None) -> bool:
    return (host or "").strip("[]").lower() in _LOOPBACK


def validate_endpoint(url: str) -> None:
    """TLS is required except for loopback endpoints (security.md section 4)."""
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname:
        return
    if parsed.scheme == "http" and is_loopback(parsed.hostname):
        return
    raise EgressDenied(f"endpoint {parsed.scheme}://{parsed.hostname} rejected: https required (loopback excepted)")


def guard_llm_call(cfg: dict | None, base_url: str | None = None) -> None:
    """Raise EgressDenied if a hosted-model call must not be made. A loopback endpoint stays on the
    machine, so it is exempt from the never-send repo list (but not from offline mode's other rules)."""
    if is_offline(cfg):
        raise EgressDenied(f"offline mode ({OFFLINE_ENV} / egress.offline): hosted model calls are disabled")
    listed = never_send_repo(cfg)
    if listed is not None and not (base_url and is_loopback(urlparse(base_url).hostname)):
        raise EgressDenied(
            f"this repository is on the never-send list (egress.never_send_repos: {listed}): "
            "nothing is sent to a hosted model"
        )
    if base_url:
        validate_endpoint(base_url)


def payload_bytes(value: object) -> int:
    """UTF-8 size of the text in a (possibly nested) model input. Size only."""
    if isinstance(value, str):
        return len(value.encode("utf-8", "replace"))
    if isinstance(value, (list, tuple)):
        return sum(payload_bytes(item) for item in value)
    content = getattr(value, "content", None)
    return payload_bytes(content) if isinstance(content, str) else 0


# --- ledger -------------------------------------------------------------------


def ledger_path() -> Path:
    return paths.state_file(LEDGER_NAME)


def record(kind: str, destination: str, nbytes: int, *, status: str = "ok", detail: str = "") -> None:
    """Append one ledger line. Never raises: accounting must not break a command.
    Holds destination, size, time and a short label; never payload text."""
    try:
        path = ledger_path()
        paths.ensure_private_dir(path.parent)
        if path.exists() and path.stat().st_size > LEDGER_MAX_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
        line = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": kind,
            "destination": destination,
            "bytes": int(nbytes),
            "status": status,
        }
        if detail:
            line["detail"] = detail[:120]
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(line, sort_keys=True) + "\n")
        paths.secure_file(path)
    except OSError:
        pass


def read_ledger(limit: int = 100) -> list[dict]:
    path = ledger_path()
    if not path.is_file():
        return []
    rows = []
    for raw in path.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            rows.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return rows


# --- downloads ----------------------------------------------------------------


def _interactive() -> bool:
    return bool(sys.stdin and sys.stderr and sys.stdin.isatty() and sys.stderr.isatty())


def require_download_consent(purpose: str, host: str, cfg: dict | None = None) -> None:
    if is_offline(cfg):
        raise EgressDenied(f"offline mode: not downloading {purpose}")
    if downloads_allowed(cfg):
        return
    if _interactive():
        sys.stderr.write(f"[gitscribe] download {purpose} from {host}? [y/N] ")
        sys.stderr.flush()
        if sys.stdin.readline().strip().lower() in {"y", "yes"}:
            return
        raise EgressDenied(f"download of {purpose} declined")
    raise EgressDenied(
        f"download of {purpose} from {host} needs consent: set {ALLOW_DOWNLOADS_ENV}=1 or "
        "egress.allow_downloads: true in your user-level config"
    )


def fetch_to_file(
    url: str,
    dest: Path,
    *,
    purpose: str,
    expected_sha256: str | None = None,
    timeout: float = 30.0,
    max_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    progress: Callable[[int, int], None] | None = None,
    cfg: dict | None = None,
) -> str:
    """Download `url` to `dest` atomically and return its SHA-256.

    https only. Refuses without consent / when offline. If `expected_sha256` is
    given a mismatch raises DownloadError and nothing is written to `dest`.
    Pass None only for trust-on-first-use callers that pin the returned hash.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise EgressDenied("downloads require an https URL")
    host = parsed.hostname
    try:
        require_download_consent(purpose, host, cfg)
    except EgressDenied:
        record("download", host, 0, status="denied", detail=purpose)
        raise

    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{dest.name}.", dir=dest.parent)
    digest = hashlib.sha256()
    total = 0
    started = time.monotonic()
    try:
        with os.fdopen(fd, "wb") as output, urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - https enforced above
            size_hint = int(response.headers.get("Content-Length") or 0)
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise DownloadError(f"{purpose}: exceeds size cap of {max_bytes} bytes")
                digest.update(chunk)
                output.write(chunk)
                if progress:
                    progress(total, size_hint)
        actual = digest.hexdigest()
        if expected_sha256 is not None and actual != expected_sha256:
            raise DownloadError(f"checksum mismatch for {purpose}")
        os.replace(temporary, dest)
    except (OSError, TimeoutError, urllib.error.URLError, DownloadError) as exc:
        record("download", host, total, status="failed", detail=purpose)
        if isinstance(exc, DownloadError):
            raise
        raise DownloadError(f"{purpose}: {exc}") from exc
    finally:
        Path(temporary).unlink(missing_ok=True)
    record("download", host, total, detail=f"{purpose} ({time.monotonic() - started:.1f}s)")
    return actual
