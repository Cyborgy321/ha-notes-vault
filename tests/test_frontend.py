"""The URL the frontend script is served from."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from custom_components.notes_vault import _script_url
from custom_components.notes_vault.const import FRONTEND_SCRIPT


@pytest.mark.parametrize(
    ("script", "editor", "version"),
    [(1000, 2000, 2000), (2000, 1000, 2000), (1000, None, 1000)],
)
def test_script_url_follows_the_newest_bundle(
    tmp_path: Path, script: int, editor: int | None, version: int
) -> None:
    """A change to either bundle busts the cache; a missing editor is fine."""
    for name, mtime in ((FRONTEND_SCRIPT, script), ("editor.js", editor)):
        if mtime is None:
            continue
        (tmp_path / name).write_text("")
        os.utime(tmp_path / name, (mtime, mtime))
    with patch("custom_components.notes_vault.FRONTEND_DIR", tmp_path):
        assert _script_url().endswith(f"/{FRONTEND_SCRIPT}?v={version}")
