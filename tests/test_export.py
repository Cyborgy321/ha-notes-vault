"""Exporting a note, a folder with everything in it, or the whole vault."""

from __future__ import annotations

import io
import os
import re
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp import ClientError
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockUser

from custom_components.notes_vault.const import EXPORT_URL, FILE_URL, IMAGE_URL
from custom_components.notes_vault.export import zip_pieces
from custom_components.notes_vault.manager import NotesVault
from custom_components.notes_vault.vault import InvalidPathError, NotFoundError, Vault

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


def _write(vault_dir: Path, notes: dict[str, str]) -> None:
    for path, text in notes.items():
        (vault_dir / path).parent.mkdir(parents=True, exist_ok=True)
        (vault_dir / path).write_text(text, encoding="utf-8", newline="")


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.testzip() is None
        assert len(set(archive.namelist())) == len(archive.namelist())
        return {name: archive.read(name) for name in archive.namelist()}


async def _export(client, path: str) -> tuple[str, dict[str, bytes]]:
    resp = await client.get(EXPORT_URL, params={"path": path})
    assert resp.status == 200, await resp.text()
    assert resp.headers["Content-Type"] == "application/zip"
    return resp.headers["Content-Disposition"], _unzip(await resp.read())


async def test_note_alone(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """A note with nothing attached is the file itself, frontmatter and all."""
    text = "---\ntags: [a]\n---\nKøkken\r\n"
    _write(vault_dir, {"Garden/Tø 1.5.md": text})
    client = await hass_client()
    resp = await client.get(EXPORT_URL, params={"path": "Garden/Tø 1.5.md"})
    assert await resp.read() == text.encode()
    assert resp.headers["Content-Type"].startswith("text/markdown")
    assert "UTF-8''T%C3%B8%201.5.md" in resp.headers["Content-Disposition"]


async def test_note_with_attachments(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """A note's pictures and files come along, and one that's gone doesn't matter."""
    client = await hass_client()
    data = os.urandom(2_500_000)
    resp = await client.post(FILE_URL, params={"name": "manual.pdf"}, data=data)
    file = (await resp.json())["name"]
    resp = await client.post(IMAGE_URL, params={"name": "a.png"}, data=PNG)
    image = (await resp.json())["name"]
    text = f"![[{image}|300]] [[{file}|Manual]] [[gone-0123456789abcdef.pdf]]"
    _write(vault_dir, {"Garden/Pump v1.2.md": text})
    header, found = await _export(client, "Garden/Pump v1.2.md")
    assert 'filename="Pump v1.2.zip"' in header
    assert found == {
        "Pump v1.2.md": text.encode(),
        f"attachments/{file}": data,
        f"attachments/{image}": PNG,
    }


async def test_folder(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """A folder holds all that's under it, and nothing that's beside it or hidden."""
    client = await hass_client()
    resp = await client.post(IMAGE_URL, params={"name": "a.png"}, data=PNG)
    image = (await resp.json())["name"]
    _write(
        vault_dir,
        {
            "House/Garden/a.md": f"![[{image}]]",
            "House/Garden/Deep/er/b.md": f"again ![[{image}]]",
            "House/Garden/board.canvas": "{}",
            "House/Garden/.hidden/c.md": "no",
            "House/Garden/.secret.md": "no",
            "House/Garden 2/d.md": "no",
            "House/e.md": "no",
        },
    )
    (vault_dir / "House/Garden/Empty").mkdir()
    header, found = await _export(client, "House/Garden")
    assert 'filename="Garden.zip"' in header
    assert set(found) == {
        "Garden/",
        "Garden/a.md",
        "Garden/board.canvas",
        "Garden/Deep/",
        "Garden/Deep/er/",
        "Garden/Deep/er/b.md",
        "Garden/Empty/",
        f"Garden/attachments/{image}",
    }
    # From the top folder, the same again one level further down.
    _, found = await _export(client, "House")
    assert {"House/Garden/a.md", "House/Garden 2/d.md", "House/e.md"} <= set(found)


async def test_whole_vault(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """Without a path it's everything, still without the trash."""
    _write(vault_dir, {"a.md": "a", ".trash/old.md": "no", ".obsidian/x.json": "no"})
    header, found = await _export(await hass_client(), "")
    assert 'filename="notes_vault.zip"' in header
    assert found["notes_vault/a.md"] == b"a"
    assert any(name.startswith("notes_vault/Home Assistant/") for name in found)
    assert not [name for name in found if "/." in name]


@pytest.mark.parametrize(
    "path", ["nope.md", "Nope", "../secrets.yaml", ".trash", ".files/x", "x.canvas"]
)
async def test_nothing_to_export(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client, path: str
) -> None:
    """What isn't there, isn't a note, or is hidden or outside is not found."""
    _write(vault_dir, {".trash/old.md": "x", ".files/x": "x", "x.canvas": "{}"})
    resp = await (await hass_client()).get(EXPORT_URL, params={"path": path})
    # Home Assistant itself refuses an address with "../" in it.
    assert resp.status == (400 if ".." in path else 404)


async def test_administrators_only(
    hass: HomeAssistant, manager: NotesVault, hass_client, hass_admin_user: MockUser
) -> None:
    """The panel is for administrators, and so is a copy of everything in it."""
    client = await hass_client()
    hass_admin_user.groups = []
    assert (await client.get(EXPORT_URL)).status == 403


async def test_signed_export(
    hass: HomeAssistant,
    manager: NotesVault,
    vault_dir: Path,
    hass_client,
    hass_client_no_auth,
    hass_ws_client,
) -> None:
    """The browser asks first, then downloads through a signed address."""
    _write(vault_dir, {"A & B/a.md": "a"})
    resp = await (await hass_client()).head(EXPORT_URL, params={"path": "A & B"})
    assert resp.status == 200
    assert not await resp.read()
    assert await async_setup_component(hass, "auth", {})
    ws = await hass_ws_client(hass)
    path = f"{EXPORT_URL}?path=A%20%26%20B"
    await ws.send_json_auto_id({"type": "auth/sign_path", "path": path, "expires": 60})
    signed = (await ws.receive_json())["result"]["path"]
    client = await hass_client_no_auth()
    found = _unzip(await (await client.get(signed)).read())
    assert found == {"A & B/": b"", "A & B/a.md": b"a"}
    # The address is good for that folder only.
    other = re.sub(r"path=[^&]*", "path=", signed)
    assert other != signed
    assert (await client.get(other)).status == 401


async def test_failing_halfway(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """A disk that fails breaks the download off, rather than leaving notes out."""
    _write(vault_dir, {"G/a.md": "a", "G/b.md": "b"})
    client = await hass_client()
    with (
        patch(
            "custom_components.notes_vault.export._pack", side_effect=OSError("disk")
        ),
        pytest.raises(ClientError),
    ):
        await (await client.get(EXPORT_URL, params={"path": "G"})).read()


def test_changes_meanwhile(tmp_path: Path) -> None:
    """Notes deleted during an export are left out, and an odd clock is no trouble."""
    _write(tmp_path, {"G/a.md": "a", "G/b.md": "b", "G/Sub/c.md": "c"})
    os.utime(tmp_path / "G/b.md", (0, 0))
    vault = Vault(tmp_path)
    leaves = vault.leaves

    def _leaves(entry) -> bool:
        if entry.path == "G/a.md":
            (tmp_path / "G/a.md").unlink()
            (tmp_path / "G/Sub/c.md").unlink()
            (tmp_path / "G/Sub").rmdir()
        return leaves(entry)

    with patch.object(vault, "leaves", _leaves):
        found = _unzip(b"".join(zip_pieces(vault, "G")))
    assert found == {"G/": b"", "G/Sub/": b"", "G/b.md": b"b"}
    with pytest.raises(NotFoundError):
        next(zip_pieces(vault, "Gone"))
    with pytest.raises(InvalidPathError):
        next(zip_pieces(vault, "../x"))


def test_sent_in_pieces(tmp_path: Path) -> None:
    """A large vault goes out bit by bit instead of filling the memory."""
    data = os.urandom(5_000_000)
    (tmp_path / "big.bin").write_bytes(data)
    pieces = list(zip_pieces(Vault(tmp_path), ""))
    assert max(map(len, pieces)) < 2_500_000
    assert _unzip(b"".join(pieces))[f"{tmp_path.name}/big.bin"] == data
