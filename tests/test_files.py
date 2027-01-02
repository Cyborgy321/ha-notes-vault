"""Attached files: uploading, downloading, and cleaning up the ones no note uses."""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.notes_vault.const import FILE_URL
from custom_components.notes_vault.files import _disposition
from custom_components.notes_vault.manager import NotesVault
from custom_components.notes_vault.vault import Incoming, Vault, is_file_name

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
DAY = 86400
CLOCK = "custom_components.notes_vault.vault.time.time"
FILES = "custom_components.notes_vault.files"


def _files(vault_dir: Path) -> list[str]:
    folder = vault_dir / ".files"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def _temps(vault_dir: Path) -> list[Path]:
    return list(vault_dir.rglob(".~*"))


async def _attach(client, data: bytes, name: str) -> str:
    resp = await client.post(FILE_URL, params={"name": name}, data=data)
    assert resp.status == 200, await resp.text()
    return (await resp.json())["name"]


async def test_attach_and_download(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """A file comes back as it was sent, to be saved under the name it had."""
    client = await hass_client()
    data = os.urandom(2_500_000)
    resp = await client.post(FILE_URL, params={"name": "Boiler manual.PDF"}, data=data)
    answer = await resp.json()
    name = answer["name"]
    assert answer["size"] == len(data)
    assert name.startswith("boiler-manual-")
    assert name.endswith(".pdf")
    assert _files(vault_dir) == [name]
    assert not _temps(vault_dir)

    resp = await client.get(f"{FILE_URL}/{name}", params={"name": "Boiler manual.PDF"})
    assert await resp.read() == data
    assert resp.headers["Content-Type"] == "application/octet-stream"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert (
        'attachment; filename="Boiler manual.PDF"'
        in resp.headers["Content-Disposition"]
    )
    # The same file again is stored once.
    assert await _attach(client, data, "Boiler manual.pdf") == name
    assert _files(vault_dir) == [name]
    assert not _temps(vault_dir)
    assert not [f for f in (await manager.async_tree())["folders"] if "files" in f]


@pytest.mark.parametrize(
    ("wanted", "header"),
    [
        ("", 'filename="x-'),
        ("Boiler (2024).TXT", 'filename="Boiler (2024).TXT"'),
        ("Køkken.txt", "filename=\"K_kken.txt\"; filename*=UTF-8''K%C3%B8kken.txt"),
        ('a"\r\nSet-Cookie: b.txt', 'filename="aSet-Cookie b.txt"'),
        ("../../etc/passwd", 'filename="etcpasswd.txt"'),
        ("run.exe", 'filename="run.exe.txt"'),
    ],
)
def test_download_name(wanted: str, header: str) -> None:
    """Whatever a note calls a file, its kind stays and the header stays whole."""
    value = _disposition("x-0123456789abcdef.txt", wanted)
    assert value.startswith("attachment; ")
    assert header in value
    assert not {"\r", "\n"} & set(value)


async def test_resumed_download(
    hass: HomeAssistant, manager: NotesVault, hass_client
) -> None:
    """A download that broke off goes on from where it was."""
    client = await hass_client()
    data = os.urandom(1_500_000)
    url = f"{FILE_URL}/{await _attach(client, data, 'x.bin')}"
    etag = (await client.get(url)).headers["ETag"]

    async def part(wanted: str, **headers: str) -> tuple[int, bytes, str | None]:
        resp = await client.get(url, headers={"Range": wanted, **headers})
        return resp.status, await resp.read(), resp.headers.get("Content-Range")

    end = f"bytes 1200000-1499999/{len(data)}"
    assert await part("bytes=1200000-") == (206, data[1_200_000:], end)
    assert await part("bytes=1200000-", **{"If-Range": etag}) == (
        206,
        data[1_200_000:],
        end,
    )
    assert (await part("bytes=5-9"))[:2] == (206, data[5:10])
    assert (await part("bytes=-10"))[:2] == (206, data[-10:])
    # Not of another version, and not what isn't there.
    assert (await part("bytes=5-", **{"If-Range": '"old"'}))[:2] == (200, data)
    assert (await part("bytes=9999999-"))[0] == 416


async def test_signed_download(
    hass: HomeAssistant,
    manager: NotesVault,
    hass_client,
    hass_client_no_auth,
    hass_ws_client,
) -> None:
    """The browser downloads through a signed address, which covers the name too."""
    name = await _attach(await hass_client(), b"text", "x.txt")
    assert await async_setup_component(hass, "auth", {})
    ws = await hass_ws_client(hass)
    path = f"{FILE_URL}/{name}?name=My%20%26%20file.txt"
    await ws.send_json_auto_id({"type": "auth/sign_path", "path": path, "expires": 60})
    signed = (await ws.receive_json())["result"]["path"]
    client = await hass_client_no_auth()
    resp = await client.get(signed)
    assert resp.status == 200
    assert 'filename="My & file.txt"' in resp.headers["Content-Disposition"]
    assert (await client.get(f"{FILE_URL}/{name}")).status == 401


async def test_what_is_refused(
    hass: HomeAssistant,
    manager: NotesVault,
    vault_dir: Path,
    hass_client,
    hass_read_only_access_token,
) -> None:
    """Only administrators attach, up to a size, and only while there's room."""
    reader = await hass_client(hass_read_only_access_token)
    assert (await reader.post(FILE_URL, data=b"x")).status == 403

    async def pieces():
        yield b"123"
        yield b"456"

    client = await hass_client()
    with patch(f"{FILES}.MAX_FILE", 4):
        assert (await client.post(FILE_URL, data=b"12345")).status == 413
        # Without a length up front it's noticed on the way.
        assert (await client.post(FILE_URL, data=pieces())).status == 413
    with patch.object(Vault, "free_space", return_value=1000):
        assert (await client.post(FILE_URL, data=b"x")).status == 507
    with patch.object(Incoming, "write", side_effect=OSError(28, "No space left")):
        assert (await client.post(FILE_URL, data=b"x")).status == 507
    with patch.object(Vault, "add_file", side_effect=OSError(5, "I/O error")):
        assert (await client.post(FILE_URL, data=b"x")).status == 500
    assert _files(vault_dir) == []
    assert not _temps(vault_dir)

    (vault_dir / "secret.md").write_text("x")
    for name in ("secret.md", "x-0123456789abcdef.pdf", "..%2Fsecret.md"):
        assert (await client.get(f"{FILE_URL}/{name}")).status in (400, 404)


async def test_size(
    hass: HomeAssistant,
    manager: NotesVault,
    hass_client,
    hass_ws_client,
    hass_read_only_access_token,
) -> None:
    """Anyone who can see a note can see how large its files are, or that one's gone."""
    name = await _attach(await hass_client(), b"12345", "x.bin")
    ws = await hass_ws_client(hass, hass_read_only_access_token)
    for wanted, size in ((name, 5), ("gone-0123456789abcdef", None), ("../x", None)):
        await ws.send_json_auto_id({"type": "notes_vault/file", "name": wanted})
        assert (await ws.receive_json())["result"] == {"size": size}


async def test_unused_file_goes_after_five_days(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """Files go the way pictures do, and a picture can be a file of its own."""
    client = await hass_client()
    used = await _attach(client, b"used", "used.pdf")
    loose = await _attach(client, b"loose", "loose")
    as_file = await _attach(client, PNG, "photo.png")
    picture = await manager.async_add_image(PNG, "photo.png")
    assert as_file != picture
    await manager.async_set_file(
        "Notes/Boiler.md",
        f"![[{used}|Used.pdf]]\n\n| a |\n|---|\n| ![[{as_file}\\|p]] |",
    )
    now = time.time() + 60
    for days, left in ((0, 3), (4.9, 3), (5.1, 2)):
        with patch(CLOCK, return_value=now + days * DAY):
            await manager.async_prune_images()
        assert len(_files(vault_dir)) == left
    assert _files(vault_dir) == sorted([used, as_file])
    assert loose not in _files(vault_dir)
    assert not list((vault_dir / ".images").iterdir())
    binned = sorted(p.name for p in (vault_dir / ".unused").iterdir())
    assert binned == sorted([loose, picture])


async def test_leftovers_of_a_crash_go(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path
) -> None:
    """Half a file is cleaned up after a day, and nobody sees it until then."""
    old, new = vault_dir / ".~old.tmp", vault_dir / ".~new.tmp"
    for path in (old, new):
        path.write_bytes(b"half")
    os.utime(old, (time.time() - 2 * DAY,) * 2)
    assert not [e for e in manager.vault.list_dir() if ".~" in e.path]
    await manager.async_prune_images()
    assert not old.exists()
    assert new.exists()


async def test_folder_renamed_while_a_file_comes_in(
    manager: NotesVault, tmp_path: Path
) -> None:
    """The file ends up in the renamed vault."""
    incoming = Incoming(manager.vault)
    incoming.write(b"first ")
    if os.name != "nt":  # Windows won't rename a folder with an open file in it.
        manager.vault.relocate(tmp_path / "Renamed")
    incoming.write(b"second")
    name = await manager.async_add_file(incoming, "x.txt")
    assert manager.vault.attached_file(name).read_bytes() == b"first second"


async def test_not_read_as_text(
    hass: HomeAssistant, manager: NotesVault, hass_client
) -> None:
    """An assistant asking for the text of an attached file is turned down."""
    name = await _attach(await hass_client(), b"x", "x.pdf")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "notes_vault",
            "read_file",
            {"path": f".files/{name}"},
            blocking=True,
            return_response=True,
        )


def test_file_names() -> None:
    """Names are told apart from pictures and from anything else."""
    assert is_file_name("a-0123456789abcdef.pdf")
    assert is_file_name("a-0123456789abcdef")
    for name in ("a-0123456789.png", "a-0123456789abcdef.p/f", "../a", "a.pdf"):
        assert not is_file_name(name)
