"""The local Git log of changes to the notes."""

from __future__ import annotations

import os
import subprocess
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.notes_vault.const import (
    CONF_HISTORY,
    DEFAULT_OPTIONS,
    HISTORY_DELAY,
    HISTORY_INTERVAL,
)
from custom_components.notes_vault.history import (
    GitMissingError,
    History,
    HistoryError,
)
from custom_components.notes_vault.manager import NotesVault


@pytest.fixture
def options() -> dict:
    """Turn the log on, as it is by default."""
    assert DEFAULT_OPTIONS[CONF_HISTORY] is True
    return dict(DEFAULT_OPTIONS)


def _git(git_dir: Path, *args: str) -> str:
    return subprocess.run(
        ["git", f"--git-dir={git_dir}", "-c", "core.quotePath=false", *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout


def _log(git_dir: Path) -> list[str]:
    return _git(git_dir, "log", "--format=%s").splitlines()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Return a vault with one note."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "a.md").write_text("one\ntwo\nthree\nfour\n")
    return root


@pytest.fixture
def history(tmp_path: Path) -> History:
    """Return a log that doesn't exist yet."""
    return History(tmp_path / "log" / "notes.git")


def test_records_each_kind_of_change(history: History, root: Path) -> None:
    """The message says what happened, and to what."""
    assert history.record(root) == "Add a.md"
    assert history.record(root) is None
    (root / "a.md").write_text("one\ntwo\nthree\n4\n")
    assert history.record(root) == "Change a.md"
    (root / "Ünï").mkdir()
    (root / "a.md").rename(root / "Ünï" / "b c.md")
    assert history.record(root) == "Rename a.md to Ünï/b c.md"
    (root / "x.md").write_text("completely different")
    (root / "Ünï" / "b c.md").write_text("one\ntwo\nthree\nfive\n")
    assert history.record(root) == "Change 2 files\n\nAdd x.md\nChange Ünï/b c.md"
    (root / "x.md").unlink()
    assert history.record(root) == "Delete x.md"
    assert len(_log(history.git_dir)) == 5
    assert _git(history.git_dir, "show", "HEAD~4:a.md") == "one\ntwo\nthree\nfour\n"


def test_logs_text_only(history: History, root: Path) -> None:
    """A log keeps every version for good, so nothing large, and not the trash."""
    for name in (
        "a.png",
        "big.zip",
        "Folder/view.base",
        ".trash/old.md",
        ".images/p.png",
        ".files/f.txt",
        ".obsidian/notes.md",
        "Folder/.trash/x.md",
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    history.record(root)
    assert _git(history.git_dir, "ls-tree", "-r", "--name-only", "HEAD").split() == [
        "Folder/view.base",
        "a.md",
    ]


def test_ignores_a_repository_of_the_users(history: History, root: Path) -> None:
    """The user can have one in the vault, which this one leaves alone."""
    own = root / ".git"
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    before = sorted(p.name for p in own.iterdir())
    with patch.dict(os.environ, {"GIT_DIR": str(own), "GIT_INDEX_FILE": "elsewhere"}):
        history.record(root)
    assert _log(history.git_dir) == ["Add a.md"]
    assert sorted(p.name for p in own.iterdir()) == before


def test_goes_on_after_a_crash(history: History, root: Path) -> None:
    """Git leaves its lock behind if the power goes, and then refuses to work."""
    history.record(root)
    (root / "a.md").write_text("new")
    lock = history.git_dir / "index.lock"
    lock.touch()
    with pytest.raises(HistoryError):
        history.record(root)
    os.utime(lock, (time.time() - 3600,) * 2)
    assert history.record(root) == "Change a.md"


def test_follows_a_renamed_vault(history: History, root: Path) -> None:
    """The log is of the notes, wherever the folder is."""
    history.record(root)
    moved = root.rename(root.with_name("Renamed"))
    assert history.record(moved) is None


def test_errors(history: History, root: Path) -> None:
    """A missing Git is told from a missing vault."""
    with pytest.raises(HistoryError, match="not there") as err:
        history.record(root / "gone")
    assert not isinstance(err.value, GitMissingError)
    with (
        patch(
            "custom_components.notes_vault.history.subprocess.run",
            side_effect=FileNotFoundError,
        ),
        pytest.raises(GitMissingError),
    ):
        history.record(root)


async def _pass(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds + 1))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_changes_are_logged(
    hass: HomeAssistant, home: dict, manager: NotesVault, tmp_path: Path
) -> None:
    """Edits, moves and deletes each reach the log about a minute later."""
    git_dir = tmp_path / ".storage" / "notes_vault.git"
    assert len(_log(git_dir)) == 1
    assert "light.kitchen_ceiling.md" in _git(git_dir, "log", "--stat=300")

    # Autosaves within the minute are one entry.
    await manager.async_set_file("Mine.md", "one")
    await manager.async_set_file("Mine.md", "two")
    await _pass(hass, HISTORY_DELAY)
    assert "+two" in _git(git_dir, "log", "-p", "--", "Mine.md")
    assert "+one" not in _git(git_dir, "log", "-p", "--", "Mine.md")

    await manager.async_move("Mine.md", "Yours.md")
    await _pass(hass, HISTORY_DELAY)
    assert "Rename Mine.md to Yours.md" in _git(git_dir, "log", "-1", "--format=%B")
    await manager.async_delete("Yours.md")
    await _pass(hass, HISTORY_DELAY)
    assert "Delete Yours.md" in _git(git_dir, "log", "-1", "--format=%B")


async def test_changes_to_the_files_are_logged(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, tmp_path: Path
) -> None:
    """Nobody says so when a file is changed over a network share."""
    (vault_dir / "Direct.md").write_text("x")
    await _pass(hass, HISTORY_INTERVAL)
    git_dir = tmp_path / ".storage" / "notes_vault.git"
    assert _log(git_dir)[0] == "Add Direct.md"


async def test_stopping_logs_what_is_waiting(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, tmp_path: Path
) -> None:
    """The last minute isn't lost, on a reload or a restart."""
    git_dir = tmp_path / ".storage" / "notes_vault.git"
    await manager.async_set_file("Mine.md", "one")
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert "+one" in _git(git_dir, "log", "-p", "--", "Mine.md")
    await manager.async_set_file("Mine.md", "two")
    await manager.async_stop()
    assert "+two" in _git(git_dir, "log", "-p", "--", "Mine.md")


async def test_without_git(
    hass: HomeAssistant, manager: NotesVault, caplog: pytest.LogCaptureFixture
) -> None:
    """It's said once, and the notes work as ever."""
    with patch(
        "custom_components.notes_vault.history.subprocess.run",
        side_effect=FileNotFoundError,
    ):
        for text in ("one", "two"):
            await manager.async_set_file("Mine.md", text)
            await _pass(hass, HISTORY_DELAY)
    assert caplog.text.count("Git isn't installed") == 1
    assert (await manager.async_get_file("Mine.md"))["note"] == "two"


@pytest.mark.parametrize("options", [{**DEFAULT_OPTIONS, CONF_HISTORY: False}])
async def test_turned_off(
    hass: HomeAssistant, manager: NotesVault, tmp_path: Path
) -> None:
    """Then there's no repository at all."""
    await manager.async_set_file("Mine.md", "one")
    await _pass(hass, HISTORY_INTERVAL)
    assert not (tmp_path / ".storage" / "notes_vault.git").exists()
