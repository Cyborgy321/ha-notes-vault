"""Ways a note could be lost or changed without the user asking for it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.notes_vault.const import KIND_ENTITY
from custom_components.notes_vault.manager import NotesVault
from custom_components.notes_vault.vault import ConflictError, Vault

ENTITIES = "Home Assistant/Entities"


async def _set_note(hass: HomeAssistant, entity_id: str, note: str, **more) -> None:
    await hass.services.async_call(
        "notes_vault",
        "set_note",
        {"entity_id": entity_id, "note": note, **more},
        blocking=True,
    )


def _trash(vault_dir: Path) -> list[str]:
    return [p.read_text() for p in vault_dir.glob(".trash/*") if p.is_file()]


def _link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        # A junction, which needs no administrator like a symlink does.
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target)


async def test_impossible_date_stops_nothing(
    manager: NotesVault, home: dict, vault_dir: Path
) -> None:
    """A date like 30 February is a ValueError rather than a YAML one."""
    text = "---\ndate: 2024-02-30\n---\nx\n"
    (vault_dir / "d.md").write_text(text, newline="\n")
    await manager.async_rescan()
    assert (KIND_ENTITY, home["light"].id) in manager.index
    assert (await manager.async_get_file("d.md"))["note"] == "x"


@pytest.mark.parametrize("head", ["tags: [oops\nmine: keep\n", "date: 2024-02-30\n"])
async def test_saving_keeps_broken_frontmatter(
    manager: NotesVault, vault_dir: Path, head: str
) -> None:
    """It isn't shown, so losing it on saving would go unnoticed."""
    (vault_dir / "a.md").write_text(f"---\n{head}---\nbody\n")
    await manager.async_set_file("a.md", "edited")
    assert (vault_dir / "a.md").read_text() == f"---\n{head}---\nedited\n"


async def test_appending_keeps_broken_frontmatter(
    hass: HomeAssistant, manager: NotesVault, home: dict, vault_dir: Path
) -> None:
    """The same for the note on an entity."""
    await manager.async_sync()
    path = vault_dir / ENTITIES / f"{home['light'].entity_id}.md"
    path.write_text("---\nserial: ABC\nbroken: [\n---\nold\n")
    await _set_note(hass, home["light"].entity_id, "new", append=True)
    assert path.read_text() == "---\nserial: ABC\nbroken: [\n---\nold\n\nnew\n"


async def test_text_between_dividers_is_text(
    manager: NotesVault, vault_dir: Path
) -> None:
    """A note can start with a divider."""
    text = "---\nImportant words\n---\nrest"
    result = await manager.async_set_file("hr.md", text)
    assert result["note"] == text
    await manager.async_set_file("hr.md", result["note"])
    assert (vault_dir / "hr.md").read_text() == f"{text}\n"


def test_moving_over_the_folder_it_is_in(tmp_path: Path) -> None:
    """That would delete the file with the folder."""
    vault = Vault(tmp_path)
    vault.write_text("F/a.md", "A")
    vault.write_text("F/G/b.md", "B")
    for src, dst, copy in (
        ("F/a.md", "F", False),
        ("F", "F/G/x", True),
        ("F", "F/G/x", False),
    ):
        with pytest.raises(ConflictError):
            vault.move(src, dst, copy=copy)
    assert sorted(vault.iter_markdown()) == ["F/G/b.md", "F/a.md"]


def test_overwritten_folder_goes_to_the_trash(tmp_path: Path) -> None:
    """Like one that's deleted."""
    vault = Vault(tmp_path)
    vault.write_text("A/a.md", "A")
    vault.write_text("B/b.md", "B")
    assert vault.move("A", "B") is False
    assert list(vault.iter_markdown()) == ["B/a.md"]
    assert vault.read_text(".trash/B/b.md") == "B"


async def test_tag_of_the_users_keeps_a_note(
    hass: HomeAssistant, manager: NotesVault, home: dict, vault_dir: Path
) -> None:
    """A note with nothing but a tag is still one the user made something of."""
    await manager.async_sync()
    path = vault_dir / ENTITIES / f"{home['light'].entity_id}.md"
    path.write_text(path.read_text().replace("tags:\n", "tags:\n- replace-soon\n", 1))
    er.async_get(hass).async_remove(home["light"].entity_id)
    hass.states.async_remove(home["light"].entity_id)
    await manager.async_sync()
    assert "replace-soon" in path.read_text()


async def test_first_note_keeps_an_older_file(
    hass: HomeAssistant, manager: NotesVault, home: dict, vault_dir: Path
) -> None:
    """A note left by an entity that's gone can have the name the new one gets."""
    entity_id = home["diag"].entity_id
    path = vault_dir / ENTITIES / f"{entity_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\nmine: x\n---\nold notes\n")
    await _set_note(hass, entity_id, "new")
    assert "mine: x" in path.read_text()
    assert path.read_text().endswith("---\nnew\n")
    assert any("old notes" in text for text in _trash(vault_dir))


async def test_replaced_entity_takes_the_note_over(
    hass: HomeAssistant, manager: NotesVault, home: dict, vault_dir: Path
) -> None:
    """The new one has the note, so it isn't marked as removed."""
    registry = er.async_get(hass)
    entity_id = home["light"].entity_id
    await manager.async_sync()
    await _set_note(hass, entity_id, "old bulb")
    registry.async_remove(entity_id)
    hass.states.async_remove(entity_id)
    new = registry.async_get_or_create(
        "light", "hue", "new", suggested_object_id="kitchen_ceiling"
    )
    assert new.entity_id == entity_id
    await manager.async_sync()
    assert (await manager.async_sync())["updated"] == 0
    text = (vault_dir / ENTITIES / f"{entity_id}.md").read_text()
    assert "ha_removed" not in text
    assert "old bulb" in text


async def test_copy_does_not_take_over(
    hass: HomeAssistant, manager: NotesVault, home: dict, vault_dir: Path
) -> None:
    """Sync clients leave copies, with the same frontmatter, next to a note."""
    entity_id = home["light"].entity_id
    await manager.async_sync()
    await _set_note(hass, entity_id, "original")
    path = vault_dir / ENTITIES / f"{entity_id}.md"
    path.with_name(f"{entity_id} 1.md").write_text(path.read_text())
    await manager.async_rescan()
    assert manager.index[KIND_ENTITY, home["light"].id] == f"{ENTITIES}/{entity_id}.md"


async def test_renaming_leaves_links_to_a_namesake(
    manager: NotesVault, vault_dir: Path
) -> None:
    """`[[todo]]` means A/todo here, so renaming B/todo is none of its business."""
    for path, text in (
        ("A/todo.md", "a"),
        ("B/todo.md", "b"),
        ("ref.md", "[[todo]] [[A/todo]]"),
        ("tab.md", "| [[B/todo\\|B]] |"),
    ):
        await manager.async_set_file(path, text)
    assert (await manager.async_get_file("tab.md"))["links"]["B/todo"]["path"] == (
        "B/todo.md"
    )
    backlinks = (await manager.async_get_file("B/todo.md"))["backlinks"]
    assert [link["path"] for link in backlinks] == ["tab.md"]
    await manager.async_move("B/todo.md", "B/done.md")
    assert (vault_dir / "ref.md").read_text() == "[[todo]] [[A/todo]]\n"
    assert (vault_dir / "tab.md").read_text() == "| [[B/done\\|B]] |\n"
    # A new name another note has already is written in full.
    await manager.async_set_file("ref.md", "[[done]]")
    await manager.async_move("B/done.md", "B/todo.md")
    assert (vault_dir / "ref.md").read_text() == "[[B/todo]]\n"


async def test_link_out_of_the_vault_is_passed_over(
    manager: NotesVault, vault_dir: Path, tmp_path: Path
) -> None:
    """It can't be followed, and mustn't stop everything else."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "o.md").write_text("o")
    _link(vault_dir / "linked", outside)
    await manager.async_set_file("in.md", "x")
    tree = await manager.async_tree()
    assert "in.md" in [note["path"] for note in tree["notes"]]
    assert "linked" not in tree["folders"]
    await manager.async_rescan()


async def test_bom_and_other_encodings(manager: NotesVault, vault_dir: Path) -> None:
    """Files from old Windows editors keep their frontmatter and accents."""
    (vault_dir / "bom.md").write_bytes(b"\xef\xbb\xbf---\na: 1\n---\nx\n")
    assert (await manager.async_get_file("bom.md"))["frontmatter"] == {"a": 1}
    (vault_dir / "old.md").write_bytes(b"caf\xe9 \xc3\xa9")
    await manager.async_set_file(
        "old.md", (await manager.async_get_file("old.md"))["note"]
    )
    assert (vault_dir / "old.md").read_text(encoding="utf-8") == "café é\n"


async def test_actions_explain_a_wrong_path(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path
) -> None:
    """Rather than failing with an unknown error."""
    await manager.async_set_file("F/a.md", "x")
    for action, data in (
        ("search", {"query": "x", "folder": "nope"}),
        ("write_file", {"path": "F", "content": "x"}),
        ("write_file", {"path": "F", "content": "x", "append": True}),
        ("write_file", {"path": "F/a.md/b.md", "content": "x"}),
    ):
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                "notes_vault",
                action,
                data,
                blocking=True,
                return_response=action == "search",
            )
