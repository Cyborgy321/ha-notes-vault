"""Files attached to notes: uploading them, and downloading them again."""

from __future__ import annotations

import errno
import logging
import os
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from aiohttp import ClientError, StreamReader, hdrs, web
from homeassistant.components.http import KEY_HASS, KEY_HASS_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import HomeAssistantView

from .const import FILE_URL, KEEP_FREE, MAX_FILE
from .manager import loaded_manager
from .vault import Incoming, Vault, VaultError

_LOGGER = logging.getLogger(__name__)

#: How much is held in memory between two writes to disk.
PIECE = 1024 * 1024
#: How much comes in between two looks at the room left on the disk.
_CHECK_EVERY = 64 * PIECE


class TooLargeError(Exception):
    """More came in than one file may hold."""


async def async_receive(
    hass: HomeAssistant, vault: Vault, content: StreamReader
) -> Incoming:
    """Write what comes in to disk piece by piece. The caller places or discards it."""
    incoming = await hass.async_add_executor_job(Incoming, vault)
    try:
        buffer = bytearray()
        size = checked = 0
        async for chunk in content.iter_chunked(64 * 1024):
            size += len(chunk)
            if size > MAX_FILE:
                raise TooLargeError  # noqa: TRY301
            buffer.extend(chunk)
            if len(buffer) >= PIECE:
                # Others may be filling the disk at the same time. A note is small
                # enough to always get through.
                if not checked or size - checked >= _CHECK_EVERY:
                    checked = size
                    if await hass.async_add_executor_job(vault.free_space) < KEEP_FREE:
                        raise OSError(errno.ENOSPC, "Not enough free space")  # noqa: TRY301
                await hass.async_add_executor_job(incoming.write, buffer)
                buffer = bytearray()
        await hass.async_add_executor_job(incoming.write, buffer)
    except BaseException:
        # Also when the browser went away or gave up halfway.
        await hass.async_add_executor_job(incoming.discard)
        raise
    return incoming


async def async_send(
    hass: HomeAssistant, request: web.Request, path: Path, headers: dict[str, str]
) -> web.StreamResponse:
    """Send a file in pieces, or the part of it asked for.

    Not `web.FileResponse`: where the system can't send a file by itself, Python fills
    in with a buffer it reuses before all of it is sent, which garbles large files.
    """
    handle = await hass.async_add_executor_job(path.open, "rb")
    try:
        size = (await hass.async_add_executor_job(os.fstat, handle.fileno())).st_size
        start, stop, status = 0, size, HTTPStatus.OK
        # A download that broke off goes on where it was, if it's still the same file.
        wanted = request.headers.get(hdrs.IF_RANGE)
        if hdrs.RANGE in request.headers and wanted in (None, headers[hdrs.ETAG]):
            try:
                start, stop, _ = request.http_range.indices(size)
            except ValueError:
                stop = 0
            if start >= stop:
                return web.Response(
                    status=HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
                    headers={hdrs.CONTENT_RANGE: f"bytes */{size}"},
                )
            status = HTTPStatus.PARTIAL_CONTENT
        response = web.StreamResponse(status=status, headers=headers)
        response.headers[hdrs.ACCEPT_RANGES] = "bytes"
        if status is HTTPStatus.PARTIAL_CONTENT:
            response.headers[hdrs.CONTENT_RANGE] = f"bytes {start}-{stop - 1}/{size}"
        response.content_length = left = stop - start
        await response.prepare(request)
        if request.method == hdrs.METH_HEAD:
            return response
        await hass.async_add_executor_job(handle.seek, start)
        while left and (
            piece := await hass.async_add_executor_job(handle.read, min(left, PIECE))
        ):
            await response.write(piece)
            left -= len(piece)
        await response.write_eof()
    finally:
        await hass.async_add_executor_job(handle.close)
    return response


def _disposition(stored: str, wanted: str) -> str:
    """Have the browser save the file, under the name it had when it was attached."""
    name = "".join(c for c in wanted if c.isprintable() and c not in '/\\:*?"<>|')
    name = name.strip(" .")[:150] or stored
    # What kind of file it is stays what was uploaded, whatever the note calls it.
    suffix = PurePosixPath(stored).suffix
    if PurePosixPath(name).suffix.lower() != suffix:
        name += suffix or ".bin"
    plain = name.encode("ascii", "replace").decode().replace("?", "_")
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"


class NotesVaultFileUploadView(HomeAssistantView):
    """Take a file to attach. The body is the file itself."""

    url = FILE_URL
    name = "api:notes_vault:files"

    async def post(self, request: web.Request) -> web.Response:
        """Store the file and answer with the name notes refer to it by."""
        if not request[KEY_HASS_USER].is_admin:
            return self.json_message(
                "Only administrators can attach files.", HTTPStatus.FORBIDDEN
            )
        hass = request.app[KEY_HASS]
        manager = loaded_manager(hass)
        if manager is None:
            return self.json_message(
                "Notes Vault is not loaded.", HTTPStatus.SERVICE_UNAVAILABLE
            )
        too_large = "That file is too large. The limit is 1 GB."
        no_room = "There isn't enough free space on the Home Assistant disk."
        expected = request.content_length or 0
        if expected > MAX_FILE:
            return self.json_message(too_large, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        free = await hass.async_add_executor_job(manager.vault.free_space)
        if free - expected < KEEP_FREE:
            return self.json_message(no_room, HTTPStatus.INSUFFICIENT_STORAGE)
        try:
            incoming = await async_receive(hass, manager.vault, request.content)
            size = incoming.size
            name = await manager.async_add_file(incoming, request.query.get("name", ""))
        except TooLargeError:
            return self.json_message(too_large, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        except (ConnectionError, ClientError):
            # The browser gave up on it. Nobody is left to read an answer.
            return self.json_message(
                "The upload was interrupted.", HTTPStatus.BAD_REQUEST
            )
        except OSError as err:
            if err.errno == errno.ENOSPC:
                return self.json_message(no_room, HTTPStatus.INSUFFICIENT_STORAGE)
            _LOGGER.exception("Could not store an attached file")
            return self.json_message(
                "The file could not be stored. The Home Assistant log says why.",
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )
        return self.json({"name": name, "size": size})


class NotesVaultFileView(HomeAssistantView):
    """Send one attached file, to anyone signed in, like the note it's on."""

    url = FILE_URL + "/{name}"
    name = "api:notes_vault:file"

    async def get(self, request: web.Request, name: str) -> web.StreamResponse:
        """Send the file, always to be saved and never to be opened in place."""
        hass = request.app[KEY_HASS]
        manager = loaded_manager(hass)
        if manager is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        try:
            path = await hass.async_add_executor_job(manager.vault.attached_file, name)
        except VaultError:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        return await async_send(
            hass,
            request,
            path,
            {
                # The name holds a hash of the content.
                hdrs.ETAG: f'"{name}"',
                hdrs.CONTENT_TYPE: "application/octet-stream",
                hdrs.CONTENT_DISPOSITION: _disposition(
                    name, request.query.get("name", "")
                ),
                hdrs.CACHE_CONTROL: "private, no-cache",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )
