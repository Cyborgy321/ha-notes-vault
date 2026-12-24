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
    (root / "a.md").write_bytes(b"one\ntwo\nthree\nfour\n")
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


def test_versions(history: History, root: Path) -> None:
    """Every text of a file is there, from before it was renamed too."""
    assert history.versions(root, "a.md") == []
    history.record(root, "2026-01-02T03:04:05+02:00")
    (root / "x.md").write_text("other")
    (root / "a.md").rename(root / "[x].md")
    history.record(root)
    (root / "[x].md").write_bytes("one\ntwo\nthree\nfünf\0\n".encode())
    history.record(root)
    versions = history.versions(root, "[x].md")
    assert [v.data for v in versions] == [
        "one\ntwo\nthree\nfünf\0\n".encode(),
        *[(root / "[x].md").read_bytes().replace("fünf\0".encode(), b"four")] * 2,
    ]
    assert versions[-1].time == "2026-01-02T03:04:05+02:00"
    (root / "[x].md").unlink()
    history.record(root)
    assert len(history.versions(root, "[x].md")) == 3
    assert history.versions(root, "never.md") == []


async def test_versions_over_the_websocket(
    hass: HomeAssistant,
    home: dict,
    manager: NotesVault,
    vault_dir: Path,
    hass_ws_client,
) -> None:
    """The texts a note has had, without the updates of its frontmatter."""
    client = await hass_ws_client(hass)

    async def _call(command: str, **data) -> dict:
        await client.send_json_auto_id({"type": f"notes_vault/{command}", **data})
        return await client.receive_json()

    assert (await _call("info"))["result"]["history"] is True
    await manager.async_set_file("Mine.md", "one\ntwo")
    first = (await _call("history", path="Mine.md"))["result"]["versions"]
    assert [(v["added"], v["removed"], v["current"]) for v in first] == [(2, 0, True)]
    await manager.async_set_file("Mine.md", "one\nthree\n[[Mine]]")
    await _call("history", path="Mine.md")
    path = vault_dir / "Mine.md"
    path.write_text("---\nmine: 1\n---\n" + path.read_text())
    versions = (await _call("history", path="Mine.md"))["result"]["versions"]
    assert [(v["added"], v["removed"], v["current"]) for v in versions] == [
        (2, 1, True),
        (2, 0, False),
    ]
    assert "note" not in versions[0]

    old = await _call("version", path="Mine.md", version=versions[1]["id"])
    assert old["result"]["note"] == "one\ntwo"
    new = await _call("version", path="Mine.md", version=versions[0]["id"])
    assert new["result"]["links"]["Mine"]["path"] == "Mine.md"
    assert not (await _call("version", path="Mine.md", version="0" * 40))["success"]
    assert not (await _call("history", path="../x.md"))["success"]

    entity_id = home["light"].entity_id
    before = (await _call("history", entity_id=entity_id))["result"]["versions"]
    await _call("set", entity_id=entity_id, note="mine")
    after = (await _call("history", entity_id=entity_id))["result"]["versions"]
    assert len(after) == len(before) + 1
    assert (await _call("history", entity_id="light.none"))["success"] is False


async def test_versions_are_for_administrators(
    hass: HomeAssistant,
    manager: NotesVault,
    hass_ws_client,
    hass_read_only_access_token: str,
) -> None:
    """Text that was taken out of a note may have been taken out for a reason."""
    client = await hass_ws_client(hass, hass_read_only_access_token)
    for command in ({"type": "history"}, {"type": "version", "version": "x"}):
        await client.send_json_auto_id(
            {**command, "type": f"notes_vault/{command['type']}", "path": "a.md"}
        )
        assert (await client.receive_json())["error"]["code"] == "unauthorized"
