"""The actions an assistant adds and views pictures with."""

from __future__ import annotations

import base64
from pathlib import Path
from unittest.mock import patch

import aiohttp
import pytest
import voluptuous as vol
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized

from custom_components.notes_vault.const import DOMAIN
from custom_components.notes_vault.manager import NotesVault

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
DATA = base64.b64encode(PNG).decode()
SITE = "https://example.com/pics/Fuse%20Box.png?key=hunter2"


async def _call(hass: HomeAssistant, service: str, context=None, **data):
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True, context=context
    )


async def test_add_from_address_and_view(
    hass: HomeAssistant,
    manager: NotesVault,
    vault_dir: Path,
    aioclient_mock,
    hass_client_no_auth,
) -> None:
    """A downloaded picture gets a link for a note, and an address to view it."""
    client = await hass_client_no_auth()
    aioclient_mock.get(SITE, content=PNG)
    added = await _call(hass, "add_image", url=SITE)
    assert added["name"].startswith("fuse-box-")
    assert added["link"] == f"![[{added['name']}]]"
    assert added["size"] == len(PNG)
    assert (vault_dir / ".images" / added["name"]).read_bytes() == PNG

    for name in (added["name"], added["link"], f"![[{added['name']}|300]]"):
        shown = await _call(hass, "get_image", name=name)
        assert shown["name"] == added["name"]
        assert shown["content_type"] == "image/png"
        assert shown["size"] == len(PNG)
    if shown["url"]:
        assert shown["url"].endswith(shown["path"])
    resp = await client.get(shown["path"])
    assert resp.status == 200
    assert await resp.read() == PNG
    # Good for this picture alone.
    signature = shown["path"].partition("?")[2]
    assert (await client.get(f"/api/config?{signature}")).status == 401


@pytest.mark.parametrize(
    "data", [DATA, f"\n data:image/png;base64,{DATA}", f"{DATA}\n"]
)
async def test_add_from_data(
    hass: HomeAssistant, manager: NotesVault, data: str
) -> None:
    """Base64 works plain, as a data URL and with line breaks."""
    added = await _call(hass, "add_image", data=data, name="Water meter")
    assert added["name"].startswith("water-meter-")


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Dr. Smith's meter", "dr-smith-s-meter"),
        ("On/off switch", "on-off-switch"),
        ("Boiler v2.1.JPEG", "boiler-v2-1"),
        ("...", "image"),
    ],
)
async def test_name_is_kept_whole(
    hass: HomeAssistant, manager: NotesVault, name: str, slug: str
) -> None:
    """A description isn't cut short where a file name would be."""
    added = await _call(hass, "add_image", data=DATA, name=name)
    assert added["name"].rpartition("-")[0] == slug


async def test_add_refuses(
    hass: HomeAssistant, manager: NotesVault, vault_dir: Path, aioclient_mock
) -> None:
    """What isn't a picture, or can't be fetched, says why and stores nothing."""
    text = base64.b64encode(b"<svg/>").decode()
    aioclient_mock.get("https://example.com/404", status=404)
    aioclient_mock.get("https://example.com/slow", exc=TimeoutError())
    aioclient_mock.get("https://example.com/down?key=x", exc=aiohttp.ClientError("x"))
    aioclient_mock.get("https://example.com/page", text="<html>")
    for data, key in (
        ({"data": text}, "not_an_image"),
        ({"data": "not base64!"}, "image_not_base64"),
        ({"url": "https://example.com/404"}, "image_download"),
        ({"url": "https://example.com/slow"}, "image_download"),
        ({"url": "https://example.com/down?key=x"}, "image_download"),
        ({"url": "https://example.com/page"}, "not_an_image"),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await _call(hass, "add_image", **data)
        assert err.value.translation_key == key

    aioclient_mock.get(SITE, content=PNG)
    with (
        patch("custom_components.notes_vault.images.MAX_IMAGE", 5),
        patch("custom_components.notes_vault.services.MAX_IMAGE", 5),
    ):
        for data in ({"data": DATA}, {"url": SITE}):
            with pytest.raises(ServiceValidationError) as err:
                await _call(hass, "add_image", **data)
            assert err.value.translation_key == "image_too_large"

    for data in ({}, {"url": SITE, "data": DATA}, {"url": "file:///etc/passwd"}):
        with pytest.raises(vol.Invalid):
            await _call(hass, "add_image", **data)
    assert not (vault_dir / ".images").exists()


@pytest.mark.parametrize(
    "name", ["../secret.md", "x-0123456789.png", "", ".images/../../secrets.yaml"]
)
async def test_get_unknown(hass: HomeAssistant, manager: NotesVault, name: str) -> None:
    """Only pictures notes can hold are handed out."""
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "get_image", name=name)
    assert err.value.translation_key == "file_not_found"


async def test_needs_an_administrator(
    hass: HomeAssistant, manager: NotesVault, hass_read_only_user
) -> None:
    """Like everything else that writes, or reads beyond one object's note."""
    context = Context(user_id=hass_read_only_user.id)
    for service, data in (("add_image", {"data": DATA}), ("get_image", {"name": "x"})):
        with pytest.raises(Unauthorized):
            await _call(hass, service, context, **data)
