"""The Pictures and files screen: what's stored, where it's used, and the bin."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.notes_vault.const import FILE_URL, IMAGE_URL
from custom_components.notes_vault.manager import NotesVault
from custom_components.notes_vault.vault import Vault

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
DAY = 86400
CLOCK = "custom_components.notes_vault.vault.time.time"


async def _call(ws, command: str = "", **data) -> dict:
    await ws.send_json_auto_id({"type": f"notes_vault/attachments{command}", **data})
    return await ws.receive_json()


async def _list(ws) -> dict[str, dict]:
    result = (await _call(ws))["result"]
    return {item["name"]: item for item in result["attachments"]}


async def _attach(client, data: bytes, name: str) -> str:
    resp = await client.post(f"{FILE_URL}?name={name}", data=data)
    return (await resp.json())["name"]


async def _wait(manager: NotesVault, days: float) -> None:
    """Have pictures and files looked at now, and again days later."""
    now = time.time() + 60
    for when in (now, now + days * DAY):
        with patch(CLOCK, return_value=when):
            await manager.async_prune_images()


async def test_list(
    hass: HomeAssistant, home: dict, manager: NotesVault, hass_client, hass_ws_client
) -> None:
    """Everything is listed with the notes it's in, and the names they give it."""
    picture = await manager.async_add_image(PNG, "fuse box.png")
    loose = await manager.async_add_image(PNG + b"2", "loose.png")
    file = await _attach(await hass_client(), b"12345", "manual.pdf")
    light = "Home Assistant/Entities/light.kitchen_ceiling.md"
    await manager.async_set_file("B.md", f"![[{picture}|300]] ![[{picture}]]")
    await manager.async_set_file(
        "A.md", f"![[{picture}]]\n\n| a |\n|---|\n| ![[{file}\\|My manual.pdf]] |"
    )
    await manager.async_set_note(("entity", home["light"].id), f"![[{picture}]]")

    ws = await hass_ws_client(hass)
    items = await _list(ws)
    assert set(items) == {picture, loose, file}
    assert items[picture]["notes"] == [
        {"path": "A.md", "name": None},
        {"path": "B.md", "name": None},
        {"path": light, "name": "Ceiling lamp"},
    ]
    assert items[picture]["image"] is True
    assert items[picture]["days_left"] is None
    assert items[file]["image"] is False
    assert items[file]["label"] == "My manual.pdf"
    assert items[file]["size"] == 5
    assert items[loose]["notes"] == []
    assert items[loose]["days_left"] == 5
    assert items[loose]["binned"] is None


async def test_bin_round_trip(
    hass: HomeAssistant,
    manager: NotesVault,
    vault_dir: Path,
    hass_client,
    hass_ws_client,
) -> None:
    """What goes unused can be seen in the bin, put back, and deleted for good."""
    client = await hass_client()
    picture = await manager.async_add_image(PNG, "x.png")
    file = await _attach(client, b"12345", "x.pdf")
    await _wait(manager, 5.1)
    assert sorted(p.name for p in (vault_dir / ".unused").iterdir()) == sorted(
        [picture, file]
    )

    ws = await hass_ws_client(hass)
    items = await _list(ws)
    assert all(i["binned"] and i["days_left"] is None for i in items.values())
    for url in (f"{IMAGE_URL}/{picture}", f"{FILE_URL}/{file}"):
        assert (await client.get(url)).status == 200

    answer = await _call(ws, "/restore", names=[picture, "gone-0123456789.png"])
    assert answer["result"] == {"names": [picture]}
    assert (vault_dir / ".images" / picture).exists()
    assert (await _list(ws))[picture]["days_left"] == 5

    # Only what's in the bin.
    answer = await _call(ws, "/delete", names=[picture, file])
    assert answer["result"] == {"names": [file]}
    assert set(await _list(ws)) == {picture}
    assert (await client.get(f"{FILE_URL}/{file}")).status == 404
    tree = await manager.async_tree()
    assert not [f for f in tree["folders"] if "unused" in f]


async def test_added_again_from_the_bin(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """A file attached again is taken out of the bin, not stored next to it."""
    client = await hass_client()
    file = await _attach(client, b"12345", "x.pdf")
    await _wait(manager, 5.1)
    assert await _attach(client, b"12345", "x.pdf") == file
    assert (vault_dir / ".files" / file).read_bytes() == b"12345"
    assert not list((vault_dir / ".unused").iterdir())
    assert not list(vault_dir.glob(".~*"))


async def test_unreadable_note(
    hass: HomeAssistant, manager: NotesVault, hass_ws_client
) -> None:
    """Nothing is called unused, or deleted, when a note can't be read."""
    picture = await manager.async_add_image(PNG, "x.png")
    await manager.async_set_file("Note.md", "text")
    await _wait(manager, 5.1)
    ws = await hass_ws_client(hass)
    with patch.object(Vault, "read_text", side_effect=OSError("broken")):
        assert "broken" in (await _call(ws))["error"]["message"]
        assert not (await _call(ws, "/delete", names=[picture]))["success"]
    assert picture in await _list(ws)


@pytest.mark.parametrize(
    ("command", "data"),
    [("", {}), ("/restore", {"names": []}), ("/delete", {"names": []})],
)
async def test_administrators_only(
    hass: HomeAssistant,
    manager: NotesVault,
    hass_ws_client,
    hass_read_only_access_token,
    command: str,
    data: dict,
) -> None:
    """Notes by path are only for administrators, so this is too."""
    ws = await hass_ws_client(hass, hass_read_only_access_token)
    assert (await _call(ws, command, **data))["error"]["code"] == "unauthorized"
