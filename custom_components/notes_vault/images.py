"""Pictures in notes: uploading them, and serving them back to the browser."""

from __future__ import annotations

from http import HTTPStatus

from aiohttp import StreamReader, hdrs, web
from homeassistant.components.http import KEY_HASS, KEY_HASS_USER
from homeassistant.helpers.http import HomeAssistantView

from .const import IMAGE_URL
from .files import disposition
from .manager import loaded_manager
from .vault import IMAGE_TYPES, VaultError, is_image_name

#: Upper bound for one picture. A photo straight off a phone fits with room to spare.
MAX_IMAGE = 25 * 1024 * 1024


async def async_read_image(content: StreamReader) -> bytes | None:
    """Read a picture as it comes in, or return None once it's over the limit."""
    data = bytearray()
    async for chunk in content.iter_chunked(64 * 1024):
        data.extend(chunk)
        if len(data) > MAX_IMAGE:
            return None
    return bytes(data)


class NotesVaultUploadView(HomeAssistantView):
    """Take a pasted or dropped picture. The body is the file itself."""

    url = IMAGE_URL
    name = "api:notes_vault:images"

    async def post(self, request: web.Request) -> web.Response:
        """Store the picture and answer with the name notes refer to it by."""
        if not request[KEY_HASS_USER].is_admin:
            return self.json_message(
                "Only administrators can add pictures.", HTTPStatus.FORBIDDEN
            )
        manager = loaded_manager(request.app[KEY_HASS])
        if manager is None:
            return self.json_message(
                "Notes Vault is not loaded.", HTTPStatus.SERVICE_UNAVAILABLE
            )
        # Read in pieces: Home Assistant caps request.read() below a phone photo.
        data = await async_read_image(request.content)
        if data is None:
            return self.json_message(
                "That picture is too large. The limit is 25 MB.",
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            )
        name = await manager.async_add_image(data, request.query.get("name", ""))
        if name is None:
            return self.json_message(
                "That isn't a picture that can be shown. "
                "Use PNG, JPEG, GIF, WebP or AVIF.",
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            )
        return self.json({"name": name})


class NotesVaultImageView(HomeAssistantView):
    """Serve one picture, to anyone signed in: notes show outside the panel too."""

    url = IMAGE_URL + "/{name}"
    name = "api:notes_vault:image"

    async def get(self, request: web.Request, name: str) -> web.StreamResponse:
        """Send the picture."""
        hass = request.app[KEY_HASS]
        manager = loaded_manager(hass)
        if manager is None or not is_image_name(name):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        try:
            path = await hass.async_add_executor_job(manager.vault.image_file, name)
        except VaultError:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        headers = {
            hdrs.CONTENT_TYPE: IMAGE_TYPES[name.rsplit(".", 1)[-1]],
            # The name holds a hash of the content, so it never changes.
            hdrs.CACHE_CONTROL: "private, max-age=2592000, immutable",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'",
        }
        if "download" in request.query:
            # An app showing this page may only save what it's told to save.
            headers[hdrs.CONTENT_DISPOSITION] = disposition(name, name)
        return web.FileResponse(path, headers=headers)
