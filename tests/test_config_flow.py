"""The config and options flows."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.notes_vault.const import (
    CONF_BASE_FOLDER,
    CONF_EXCLUDE_DOMAINS,
    CONF_FOLDER,
    CONF_INCLUDE_DIAGNOSTIC,
    DEFAULT_OPTIONS,
    DOMAIN,
)
from custom_components.notes_vault.manager import NotesVault


async def test_user_flow(hass: HomeAssistant) -> None:
    """The folder is normalised and the default filters are stored as options."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER: "../outside"}
    )
    assert result["errors"] == {CONF_FOLDER: "invalid_folder"}

    # www/ is served without authentication: notes there would be public.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER: "www/notes"}
    )
    assert result["errors"] == {CONF_FOLDER: "reserved_folder"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER: "notes/vault/"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_FOLDER: "notes/vault"}
    assert result["options"] == DEFAULT_OPTIONS


async def test_single_instance(hass: HomeAssistant) -> None:
    """There is only ever one vault."""
    MockConfigEntry(domain=DOMAIN, data={CONF_FOLDER: "notes_vault"}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_options_flow(hass: HomeAssistant) -> None:
    """Cleared lists fall back to empty, and the rest is stored as given."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_FOLDER: "notes_vault"}, options=DEFAULT_OPTIONS
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    user_input = {
        key: value
        for key, value in DEFAULT_OPTIONS.items()
        if not isinstance(value, list)
    }
    user_input |= {
        CONF_BASE_FOLDER: "HA/",
        CONF_INCLUDE_DIAGNOSTIC: True,
        CONF_EXCLUDE_DOMAINS: ["update"],
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_BASE_FOLDER] == "HA"
    assert entry.options[CONF_INCLUDE_DIAGNOSTIC] is True
    assert entry.options[CONF_EXCLUDE_DOMAINS] == ["update"]


async def _rename(hass: HomeAssistant, entry: MockConfigEntry, folder: str) -> dict:
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER: folder}
    )
    await hass.async_block_till_done()
    return result


async def test_rename_folder(
    hass: HomeAssistant,
    home: dict,
    manager: NotesVault,
    config_entry: MockConfigEntry,
    vault_dir: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Everything moves, the options stay, and no old folder is left behind."""
    hass.config_entries.async_update_entry(
        config_entry, options={**DEFAULT_OPTIONS, CONF_INCLUDE_DIAGNOSTIC: True}
    )
    await hass.async_block_till_done()
    (vault_dir / "Mine.md").write_text("my words", encoding="utf-8")
    (vault_dir / ".trash").mkdir(exist_ok=True)
    (vault_dir / ".trash" / "Old.md").write_text("old", encoding="utf-8")
    before = {p.relative_to(vault_dir) for p in vault_dir.rglob("*")}

    result = await _rename(hass, config_entry, "Abeloth/")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {CONF_FOLDER: "Abeloth"}
    assert config_entry.options[CONF_INCLUDE_DIAGNOSTIC] is True
    assert config_entry.state is config_entries.ConfigEntryState.LOADED

    renamed = tmp_path / "Abeloth"
    assert not vault_dir.exists()
    assert {p.relative_to(renamed) for p in renamed.rglob("*")} == before
    assert (renamed / "Mine.md").read_text(encoding="utf-8") == "my words"
    assert "has an update listener" not in caplog.text

    # What is written next goes to the new folder.
    await config_entry.runtime_data.async_sync()
    assert config_entry.runtime_data.vault.root == renamed
    assert not vault_dir.exists()


async def test_rename_folder_refused(
    hass: HomeAssistant,
    manager: NotesVault,
    config_entry: MockConfigEntry,
    vault_dir: Path,
    tmp_path: Path,
) -> None:
    """A name that can't be used changes nothing, and the vault keeps working."""
    (vault_dir / "Mine.md").write_text("my words", encoding="utf-8")
    (tmp_path / "Taken").mkdir()
    (tmp_path / "Taken" / "file.txt").write_text("x", encoding="utf-8")
    for folder, error in (
        ("../out", "invalid_folder"),
        ("www/notes", "reserved_folder"),
        ("notes_vault/inner", "inside_vault"),
        ("Taken", "folder_exists"),
    ):
        result = await _rename(hass, config_entry, folder)
        assert result["errors"] == {CONF_FOLDER: error}
        hass.config_entries.flow.async_abort(result["flow_id"])
    with patch.object(Path, "rename", side_effect=PermissionError):
        result = await _rename(hass, config_entry, "Abeloth")
    assert result["errors"] == {CONF_FOLDER: "cannot_rename"}
    assert config_entry.data == {CONF_FOLDER: "notes_vault"}
    assert config_entry.state is config_entries.ConfigEntryState.LOADED
    assert (vault_dir / "Mine.md").exists()

    # The same form takes a second try.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER: "Abeloth"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert (tmp_path / "Abeloth" / "Mine.md").exists()


async def test_rename_folder_edge_cases(
    hass: HomeAssistant,
    manager: NotesVault,
    config_entry: MockConfigEntry,
    vault_dir: Path,
    tmp_path: Path,
) -> None:
    """The same name, an empty folder in the way, and a folder renamed by hand."""
    (vault_dir / "Mine.md").write_text("my words", encoding="utf-8")
    result = await _rename(hass, config_entry, "notes_vault")
    assert result["reason"] == "reconfigure_successful"

    (tmp_path / "Empty").mkdir()
    result = await _rename(hass, config_entry, "Empty")
    assert result["reason"] == "reconfigure_successful"
    assert (tmp_path / "Empty" / "Mine.md").exists()

    result = await _rename(hass, config_entry, "empty")
    assert result["reason"] == "reconfigure_successful"
    assert "empty" in {p.name for p in tmp_path.iterdir()}

    (tmp_path / "empty").rename(tmp_path / "ByHand")
    result = await _rename(hass, config_entry, "ByHand")
    assert result["reason"] == "reconfigure_successful"
    assert (tmp_path / "ByHand" / "Mine.md").exists()
    assert "empty" not in {p.name for p in tmp_path.iterdir()}


async def test_rename_folder_not_loaded(hass: HomeAssistant, tmp_path: Path) -> None:
    """A disabled entry can be renamed too."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_FOLDER: "Abelith"},
        options=DEFAULT_OPTIONS,
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    (tmp_path / "Abelith").mkdir()
    result = await _rename(hass, entry, "Abeloth")
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_FOLDER: "Abeloth"}
    assert [p.name for p in tmp_path.iterdir()] == ["Abeloth"]
