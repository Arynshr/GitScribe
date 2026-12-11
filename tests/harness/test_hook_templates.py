"""The hooks `gitscribe init` installs must match the generated templates."""

from __future__ import annotations

import shutil
import subprocess  # noqa: S404
from pathlib import Path

import pytest

from gitscribe.validation import hook

HOOK_DIR = Path(hook.__file__).resolve().parents[1] / "hooks"


@pytest.mark.parametrize("name", sorted(hook.INIT_HOOK_TEXTS))
def test_static_hook_matches_template(name):
    assert (HOOK_DIR / f"{name}.sh").read_text(encoding="utf-8") == hook.INIT_HOOK_TEXTS[name], (
        f"{name}.sh drifted from validation/hook.py; regenerate it from INIT_HOOK_TEXTS"
    )


@pytest.mark.parametrize("name", sorted(hook.INIT_HOOK_TEXTS))
def test_hooks_carry_fail_open_guard_and_current_version(name):
    text = (HOOK_DIR / f"{name}.sh").read_text(encoding="utf-8")
    assert hook._FAIL_OPEN_GUARD in text
    assert f"# gitscribe-hook-version: {hook.HOOK_VERSION}" in text
    assert "10) exit 10" in text  # only the policy-block code blocks


@pytest.mark.skipif(not shutil.which("sh") or not shutil.which("bash"), reason="needs sh and bash")
@pytest.mark.parametrize("name", sorted(hook.INIT_HOOK_TEXTS))
def test_hook_scripts_parse(name):
    path = str(HOOK_DIR / f"{name}.sh")
    assert subprocess.run(["bash", "-n", path], check=False).returncode == 0  # noqa: S603,S607
