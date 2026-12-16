"""Tool manager: where the scanner binaries come from (security.md section 7, ADR 0011).

Resolution policy (`tools.mode`, user-level config or `GITSCRIBE_TOOLS_MODE`):

* ``auto`` (default): a managed, verified copy wins when one is installed; otherwise the binary on
  PATH is used (and reported as a system binary). Nothing changes for users who never touch this.
* ``managed``: only a managed copy is used; a missing one is `did-not-run`, never a PATH fallback.
* ``system`` (a.k.a. use_system): only PATH. Version-checked and reported, never installed.

A managed binary is executed only after its SHA-256 matches what was pinned. A managed binary that
fails verification is never executed and never silently replaced by a PATH binary.

Pins live in the shipped defaults (no URLs or checksums are shipped: this repository does not
invent them) and in a USER-level lock file. A repository can never add a download URL or a command
(security.md section 5). Downloads go through `egress_gateway.fetch_to_file`: https only, consent
required, offline mode honoured, size-capped, hash-verified, recorded in the egress ledger. For
offline use, install from a file you downloaded and verified yourself (`install_from_file`).

Stdlib only; subprocesses go through `core.proc`.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import platform
import re
import shutil
import sys
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from gitscribe.core import paths, proc

MODE_ENV = "GITSCRIBE_TOOLS_MODE"
MODES = ("auto", "managed", "system")
ARCHIVES = ("none", "tar.gz", "zip")
LOCK_SCHEMA = 1
MAX_BINARY_BYTES = 512 * 1024 * 1024
_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_PIN_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# `install`: "binary" tools can be managed; "pip" tools are Python packages, so GitScribe only
# resolves and version-checks them and prints the install command (it never runs pip for you).
KNOWN_TOOLS: dict[str, dict[str, str]] = {
    "ruff": {"install": "pip", "hint": "pipx install ruff   (or: pip install ruff)"},
    "semgrep": {"install": "pip", "hint": "pipx install semgrep   (or: pip install semgrep)"},
    "osv-scanner": {
        "install": "binary",
        "hint": "install from https://google.github.io/osv-scanner/ or `gitscribe tools pin osv-scanner ...`",
    },
    "betterleaks": {
        "install": "binary",
        "hint": "install from the betterleaks project's releases or `gitscribe tools pin betterleaks ...`",
    },
}


class ToolError(RuntimeError):
    """A tool-manager operation was refused or failed (message is user-facing)."""


# --- lock file -----------------------------------------------------------------------------


def tools_dir() -> Path:
    return paths.user_data_dir() / "tools"


def user_lock_path() -> Path:
    return paths.user_data_dir() / "tools.lock.json"


def _empty_lock() -> dict:
    return {"schema": LOCK_SCHEMA, "tools": {}}


def load_lock() -> dict:
    path = user_lock_path()
    if not path.is_file():
        return _empty_lock()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ToolError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != LOCK_SCHEMA or not isinstance(data.get("tools"), dict):
        raise ToolError(f"{path} is not a schema-{LOCK_SCHEMA} tools lock file")
    return data


def _save_lock(data: dict) -> None:
    path = user_lock_path()
    paths.ensure_private_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    paths.secure_file(tmp)
    os.replace(tmp, path)


def lock_entry(name: str) -> dict:
    _require_known(name)
    return load_lock()["tools"].get(name) or {}


def _require_known(name: str) -> None:
    if name not in KNOWN_TOOLS:
        raise ToolError(f"unknown tool '{name}'. Known: {', '.join(KNOWN_TOOLS)}")


def platform_key() -> str:
    system = {"linux": "linux", "darwin": "darwin", "win32": "windows"}.get(sys.platform, sys.platform)
    machine = platform.machine().lower()
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine)
    return f"{system}-{arch}"


def exe_name(name: str) -> str:
    return name + (".exe" if sys.platform == "win32" else "")


def pin(
    name: str,
    *,
    version: str,
    url: str,
    sha256: str,
    platform_name: str | None = None,
    archive: str = "none",
    member: str | None = None,
    min_version: str | None = None,
) -> Path:
    """Record a pinned artifact in the user-level lock. `sha256` must come from the publisher's
    release page (or your own verification): it is the only thing that makes an install trusted."""
    _require_known(name)
    if KNOWN_TOOLS[name]["install"] != "binary":
        raise ToolError(f"{name} is a Python package; install it with: {KNOWN_TOOLS[name]['hint']}")
    if not _PIN_VERSION_RE.match(version):
        raise ToolError(f"invalid version '{version}'")
    if not url.startswith("https://"):
        raise ToolError("artifact URL must be https")
    digest = sha256.strip().lower()
    if not _SHA256_RE.match(digest):
        raise ToolError("sha256 must be 64 lowercase hex characters")
    if archive not in ARCHIVES:
        raise ToolError(f"archive must be one of: {', '.join(ARCHIVES)}")
    if archive != "none" and not member:
        raise ToolError("--member (path of the binary inside the archive) is required for an archive")
    if member and (PurePosixPath(member).is_absolute() or ".." in PurePosixPath(member).parts):
        raise ToolError("member must be a relative path without '..'")
    lock = load_lock()
    entry = lock["tools"].setdefault(name, {})
    if entry.get("version") not in (None, version):
        entry["artifacts"] = {}  # a new version invalidates the artifacts pinned for the old one
    entry["version"] = version
    if min_version:
        entry["min_version"] = min_version
    entry.setdefault("artifacts", {})[platform_name or platform_key()] = {
        "url": url,
        "sha256": digest,
        "archive": archive,
        "member": member,
    }
    _save_lock(lock)
    return user_lock_path()


# --- policy --------------------------------------------------------------------------------


@functools.lru_cache(maxsize=4)
def _user_mode(path_str: str, mtime_ns: int) -> str | None:
    from gitscribe.core import config_trust

    try:
        data = config_trust._read_yaml(Path(path_str))
    except (OSError, ValueError):
        return None
    value = (data.get("tools") or {}).get("mode")
    return value if value in MODES else None


def mode() -> str:
    """`GITSCRIBE_TOOLS_MODE`, else user-level `tools.mode`, else `auto`. Never read from repo config."""
    env = (os.environ.get(MODE_ENV) or "").strip().lower()
    if env in MODES:
        return env
    from gitscribe.core import config_trust

    path = config_trust.user_config_path()
    if path is not None:
        try:
            found = _user_mode(str(path), path.stat().st_mtime_ns)
        except OSError:
            found = None
        if found:
            return found
    return "auto"


# --- versions ------------------------------------------------------------------------------


def parse_version(text: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.search(text or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None


def detect_version(path: str) -> str | None:
    argv = [path, "--version"]
    if Path(path).stem == "semgrep":
        argv.append("--disable-version-check")
    result = proc.run(argv, timeout=15)
    if not result.ok:
        return None
    found = parse_version(result.stdout) or parse_version(result.stderr)
    if found:
        return ".".join(map(str, found))
    if re.search(r"\bversion\s+dev\b", result.stdout + result.stderr, re.IGNORECASE):
        return "dev"
    return None


# --- managed binaries ----------------------------------------------------------------------


def managed_dir(name: str, version: str, plat: str | None = None) -> Path:
    return tools_dir() / name / version / (plat or platform_key())


def managed_path(name: str, version: str, plat: str | None = None) -> Path:
    return managed_dir(name, version, plat) / exe_name(name)


def _sidecar(binary: Path) -> Path:
    return binary.with_name(binary.name + ".verified.json")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_managed(binary: Path, artifact: dict, deep: bool = False) -> str | None:
    """None when `binary` is the verified install of the pinned artifact, else why not.
    The execution path trusts an unchanged (size, mtime) to stay cheap, which catches accidental
    modification; `deep=True` (`gitscribe tools verify`) always re-hashes the file."""
    sidecar = _sidecar(binary)
    try:
        record = json.loads(sidecar.read_text(encoding="utf-8"))
        st = binary.stat()
    except (OSError, ValueError):
        return "no verification record for the managed binary; reinstall it"
    if record.get("archive_sha256") != artifact.get("sha256"):
        return "the pin changed since this binary was installed; reinstall it"
    if not deep and record.get("size") == st.st_size and record.get("mtime_ns") == st.st_mtime_ns:
        return None
    if _sha256_file(binary) != record.get("binary_sha256"):
        return "the managed binary does not match its recorded SHA-256 (modified after install)"
    record.update(size=st.st_size, mtime_ns=st.st_mtime_ns)
    with suppress(OSError):
        sidecar.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return None


def _safe_member(member: str) -> PurePosixPath:
    p = PurePosixPath(member)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ToolError(f"unsafe archive member path: {member!r}")
    return p


def _copy_capped(src, dest: Path) -> None:
    written = 0
    with dest.open("wb") as out:
        while chunk := src.read(1024 * 1024):
            written += len(chunk)
            if written > MAX_BINARY_BYTES:
                raise ToolError("archive member exceeds the size cap")
            out.write(chunk)


def _extract_binary(artifact_file: Path, archive: str, member: str | None, dest: Path) -> None:
    """Write exactly one regular file out of the archive. Never `extractall`."""
    if archive == "none":
        with artifact_file.open("rb") as src:
            _copy_capped(src, dest)
        return
    wanted = _safe_member(member or "").as_posix()
    import tarfile  # lazy: only an install ever needs the archive modules (ADR 0001)
    import zipfile

    try:
        if archive == "tar.gz":
            with tarfile.open(artifact_file, "r:gz") as tf:
                info = tf.getmember(wanted)
                if not info.isreg():
                    raise ToolError(f"archive member {wanted!r} is not a regular file")
                src = tf.extractfile(info)
                if src is None:
                    raise ToolError(f"cannot read archive member {wanted!r}")
                with src:
                    _copy_capped(src, dest)
        else:
            with zipfile.ZipFile(artifact_file) as zf:
                info = zf.getinfo(wanted)
                if info.is_dir():
                    raise ToolError(f"archive member {wanted!r} is a directory")
                with zf.open(info) as src:
                    _copy_capped(src, dest)
    except KeyError as exc:
        raise ToolError(f"archive has no member {wanted!r}") from exc
    except (tarfile.TarError, zipfile.BadZipFile, OSError) as exc:
        raise ToolError(f"cannot read the archive: {exc}") from exc


def _pinned_artifact(name: str) -> tuple[str, dict]:
    entry = lock_entry(name)
    version = entry.get("version")
    artifact = (entry.get("artifacts") or {}).get(platform_key())
    if not version or not artifact:
        raise ToolError(
            f"{name}: nothing is pinned for {platform_key()}. Pin the publisher's artifact and SHA-256 with "
            f"`gitscribe tools pin {name} --version V --url https://... --sha256 HEX`"
        )
    if not _SHA256_RE.match(str(artifact.get("sha256") or "")):
        raise ToolError(f"{name}: the pin has no valid SHA-256; refusing to install an unverified binary")
    return version, artifact


def _finish_install(name: str, version: str, artifact: dict, archive_file: Path, force: bool) -> Path:
    dest = managed_dir(name, version)
    if dest.exists():
        if not force:
            return dest / exe_name(name)
        shutil.rmtree(dest)
    paths.ensure_private_dir(dest.parent)
    staging = dest.parent / f".{dest.name}.staging-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        binary = staging / exe_name(name)
        _extract_binary(archive_file, artifact.get("archive", "none"), artifact.get("member"), binary)
        if os.name == "posix":
            binary.chmod(0o755)
        st = binary.stat()
        _sidecar(binary).write_text(
            json.dumps(
                {
                    "tool": name,
                    "version": version,
                    "archive_sha256": artifact["sha256"],
                    "binary_sha256": _sha256_file(binary),
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(staging, dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return dest / exe_name(name)


def install(name: str, *, cfg: dict | None = None, force: bool = False) -> Path:
    """Download the pinned artifact (consent, offline and size cap enforced by the egress gateway),
    verify its SHA-256, extract the single binary and record the verification."""
    _require_known(name)
    if KNOWN_TOOLS[name]["install"] != "binary":
        raise ToolError(f"{name} is a Python package; install it with: {KNOWN_TOOLS[name]['hint']}")
    version, artifact = _pinned_artifact(name)
    if managed_dir(name, version).exists() and not force:
        return managed_path(name, version)
    from gitscribe.core import egress_gateway

    staging = paths.ensure_private_dir(tools_dir() / ".downloads")
    archive_file = staging / f"{name}-{version}-{os.getpid()}.part"
    try:
        try:
            egress_gateway.fetch_to_file(
                artifact["url"], archive_file, purpose=f"{name} {version}",
                expected_sha256=artifact["sha256"], cfg=cfg,
            )
        except egress_gateway.EgressDenied as exc:
            raise ToolError(
                f"{exc}. For an offline install, download the artifact yourself, verify it, then run: "
                f"gitscribe tools install {name} --from-file <path>"
            ) from exc
        except egress_gateway.DownloadError as exc:
            raise ToolError(str(exc)) from exc
        return _finish_install(name, version, artifact, archive_file, force)
    finally:
        archive_file.unlink(missing_ok=True)


def install_from_file(name: str, source: Path, *, force: bool = False) -> Path:
    """Offline install: `source` must hash to the pinned SHA-256 or nothing is installed."""
    _require_known(name)
    version, artifact = _pinned_artifact(name)
    try:
        actual = _sha256_file(source)
    except OSError as exc:
        raise ToolError(f"cannot read {source}: {exc}") from exc
    if actual != artifact["sha256"]:
        raise ToolError(f"{source}: SHA-256 does not match the pinned value; nothing was installed")
    return _finish_install(name, version, artifact, source, force)


def remove(name: str) -> bool:
    _require_known(name)
    target = tools_dir() / name
    if not target.exists():
        return False
    shutil.rmtree(target)
    return True


# --- resolution ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Resolution:
    name: str
    source: str  # managed | system | missing | tampered
    path: str | None
    status: str  # ok | differs-from-pin | below-minimum | missing | not-installed | tampered
    version: str | None = None
    pinned_version: str | None = None
    reason: str | None = None

    @property
    def usable(self) -> bool:
        return self.path is not None and self.status in ("ok", "differs-from-pin")

    def as_dict(self) -> dict:
        return {**asdict(self), "usable": self.usable}


def resolve(name: str, *, check_version: bool = False, deep: bool = False) -> Resolution:
    _require_known(name)
    entry = lock_entry(name)
    pinned = entry.get("version")
    policy = mode()

    if policy != "system" and pinned:
        artifact = (entry.get("artifacts") or {}).get(platform_key())
        binary = managed_path(name, pinned)
        if artifact and binary.is_file():
            why = _verify_managed(binary, artifact, deep)
            if why:
                return Resolution(name, "tampered", str(binary), "tampered", pinned_version=pinned, reason=why)
            return Resolution(name, "managed", str(binary), "ok", version=pinned, pinned_version=pinned)

    if policy == "managed":
        return Resolution(
            name, "missing", None, "not-installed", pinned_version=pinned,
            reason=f"{name} is not installed in the managed tool directory (gitscribe tools install {name})",
        )

    found = shutil.which(name)
    if not found:
        return Resolution(name, "missing", None, "missing", pinned_version=pinned, reason=f"{name} not found on PATH")

    minimum = entry.get("min_version")
    version = detect_version(found) if (check_version or minimum) else None
    parsed_version = parse_version(version or "")
    if minimum and (parsed_version is None or parsed_version < (parse_version(minimum) or (0, 0, 0))):
        return Resolution(
            name, "system", found, "below-minimum", version=version, pinned_version=pinned,
            reason=(f"{name} {version} on PATH is older than the minimum {minimum}"
                    if parsed_version else f"{name} version could not be verified against minimum {minimum}"),
        )
    status = "differs-from-pin" if (pinned and version and version != pinned) else "ok"
    return Resolution(name, "system", found, status, version=version, pinned_version=pinned)


def command_name(name: str) -> str:
    """argv[0] for a scanner: the absolute path of a verified managed binary, else the bare name
    (resolved on PATH at execution time, exactly as before the tool manager existed)."""
    r = resolve(name)
    return r.path if (r.source == "managed" and r.usable and r.path) else name


def preflight_reason(name: str) -> str | None:
    """None when `name` can run, else the reason it is reported as did-not-run."""
    r = resolve(name)
    if r.usable:
        return None
    return r.reason or f"{name} not found on PATH"


def status_all(*, check_version: bool = True, deep: bool = False) -> list[Resolution]:
    return [resolve(n, check_version=check_version, deep=deep) for n in KNOWN_TOOLS]
