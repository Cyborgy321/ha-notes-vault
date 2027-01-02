"""Pictures: uploading, showing, and cleaning up the ones no note uses."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.notes_vault.const import IMAGE_URL
from custom_components.notes_vault.manager import NotesVault

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
DAY = 86400
CLOCK = "custom_components.notes_vault.vault.time.time"


def _images(vault_dir: Path) -> list[str]:
    folder = vault_dir / ".images"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


async def test_upload_and_show(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, hass_client
) -> None:
    """A picture is stored out of sight and comes back as it was sent."""
    client = await hass_client()
    resp = await client.post(f"{IMAGE_URL}?name=Fuse%20Box.PNG", data=PNG)
    assert resp.status == 200
    name = (await resp.json())["name"]
    assert name.startswith("fuse-box-")
    assert _images(vault_dir) == [name]

    resp = await client.get(f"{IMAGE_URL}/{name}")
    assert resp.status == 200
    assert await resp.read() == PNG
    assert resp.headers["Content-Type"] == "image/png"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Disposition" not in resp.headers

    resp = await client.get(f"{IMAGE_URL}/{name}?download=1")
    assert await resp.read() == PNG
    assert resp.headers["Content-Disposition"].startswith(
        f'attachment; filename="{name}"'
    )

    tree = await manager.async_tree()
    assert not [f for f in tree["folders"] if "images" in f]


async def test_signed_address_needs_no_header(
    hass: HomeAssistant,
    manager: NotesVault,
    hass_client_no_auth,
    hass_ws_client,
) -> None:
    """A page shows pictures through a signed address, and only through that."""
    name = await manager.async_add_image(PNG, "x.png")
    assert await async_setup_component(hass, "auth", {})
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {"type": "auth/sign_path", "path": f"{IMAGE_URL}/{name}", "expires": 60}
    )
    signed = (await ws.receive_json())["result"]["path"]
    client = await hass_client_no_auth()
    assert (await client.get(signed)).status == 200
    assert (await client.get(f"{IMAGE_URL}/{name}")).status == 401


async def test_what_is_refused(
    hass: HomeAssistant,
    manager: NotesVault,
    vault_dir: Path,
    hass_client,
    hass_read_only_access_token,
) -> None:
    """Only administrators add pictures, only pictures are taken, up to a size."""
    reader = await hass_client(hass_read_only_access_token)
    assert (await reader.post(IMAGE_URL, data=PNG)).status == 403

    client = await hass_client()
    assert (await client.post(IMAGE_URL, data=b"<svg onload=x>")).status == 415
    with patch("custom_components.notes_vault.images.MAX_IMAGE", 4):
        assert (await client.post(IMAGE_URL, data=PNG)).status == 413
    assert _images(vault_dir) == []

    (vault_dir / "secret.md").write_text("x")
    for name, status in (
        ("..%2Fsecret.md", 400),  # Home Assistant's own filter
        ("secret.md", 404),
        ("x-0123456789.png", 404),
    ):
        assert (await client.get(f"{IMAGE_URL}/{name}")).status == status


@pytest.mark.parametrize(
    ("days", "kept"), [(4.9, True), (5.1, False)], ids=["before", "after"]
)
async def test_unused_picture_goes_after_five_days(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, days: float, kept: bool
) -> None:
    """A picture goes to the bin once no note has used it for five days."""
    used = await manager.async_add_image(PNG, "used.png")
    loose = await manager.async_add_image(PNG + b"2", "loose.png")
    await manager.async_set_file("Notes/Fuses.md", f"![[{used}]]")
    now = time.time() + 60
    with patch(CLOCK, return_value=now):
        await manager.async_prune_images()
    with patch(CLOCK, return_value=now + days * DAY):
        await manager.async_prune_images()
    assert _images(vault_dir) == sorted([used, loose] if kept else [used])
    assert (vault_dir / ".unused" / loose).exists() is not kept


async def test_adding_a_picture_again_starts_its_days_over(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path
) -> None:
    """One pasted again just before its time is up isn't deleted under the note."""
    now = time.time() + 60
    name = await manager.async_add_image(PNG, "x.png")
    with patch(CLOCK, return_value=now):
        await manager.async_prune_images()
    assert await manager.async_add_image(PNG, "x.png") == name
    with patch(CLOCK, return_value=now + 6 * DAY):
        await manager.async_prune_images()
    assert _images(vault_dir) == [name]
