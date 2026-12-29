"""Exporting: a note, or a folder with everything in it, as one download."""

from __future__ import annotations

import logging
import time
import zipfile
from collections.abc import Iterator
from contextlib import suppress
from http import HTTPStatus
from pathlib import Path, PurePosixPath

from aiohttp import hdrs, web
from homeassistant.components.http import KEY_HASS, KEY_HASS_USER
from homeassistant.helpers.http import HomeAssistantView

from .const import EXPORT_URL
from .files import PIECE, _disposition
from .manager import loaded_manager
from .vault import (
    MARKDOWN_SUFFIX,
    FileInfo,
    NotFoundError,
    Vault,
    VaultError,
    decode,
)

_LOGGER = logging.getLogger(__name__)

#: Where pictures and files go in the zip. Not the hidden folders they have in the
#: vault: Obsidian doesn't look in those, and people don't see them.
ATTACHMENTS = "attachments"


class _Outbox:
    """What the zip has written and nobody has taken yet.

    It can't be rewound, which has the zip note sizes after each file, not before.
    """

    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> int:
        self.data += data
        return len(data)

    def flush(self) -> None:
        """Have nothing to do, as the zip calls it."""

    def take(self) -> bytes:
        data, self.data = bytes(self.data), bytearray()
        return data


def _member(name: str, mtime: float, *, packed: bool) -> zipfile.ZipInfo:
    """Describe one file in the zip."""
    # The years a zip can hold. A clock that was off must not stop the export.
    stamp = max(time.localtime(mtime)[:6], (1980, 1, 1, 0, 0, 0))
    stamp = min(stamp, (2107, 12, 31, 23, 59, 58))
    # A name that isn't text can't be written as such.
    info = zipfile.ZipInfo(name.encode("utf-8", "replace").decode(), stamp)
    info.external_attr = 0o644 << 16
    # Pictures and most files are compressed already, and trying again keeps a
    # Raspberry Pi busy. Level 0 rather than "stored", which some phones can't read
    # from a zip whose sizes come last.
    info.compress_type = zipfile.ZIP_DEFLATED
    info.compress_level = 6 if packed else 0
    return info


def _entries(vault: Vault, folder: str) -> Iterator[FileInfo]:
    """Yield everything below a folder, empty folders too, but nothing hidden."""
    stack = [folder]
    while stack:
        try:
            listed = vault.list_dir(stack.pop())
        except NotFoundError:
            continue  # Deleted or moved since.
        for entry in listed:
            if PurePosixPath(entry.path).name.startswith(".") or vault.leaves(entry):
                continue
            if entry.is_dir:
                stack.append(entry.path)
            yield entry


def _pack(
    archive: zipfile.ZipFile, out: _Outbox, path: Path, name: str, *, packed: bool
) -> Iterator[bytes]:
    """Add one file, handing over the zip so far whenever there's a piece of it."""
    with suppress(FileNotFoundError), path.open("rb") as source:
        info = _member(name, path.stat().st_mtime, packed=packed)
        # Says beforehand whether it takes the notation for very large files.
        info.file_size = left = path.stat().st_size
        with archive.open(info, "w") as target:
            while left and (data := source.read(min(left, PIECE))):
                target.write(data)
                left -= len(data)
                if len(out.data) >= PIECE:
                    yield out.take()


def zip_pieces(vault: Vault, path: str) -> Iterator[bytes]:
    """Yield a zip of a note or folder, piece by piece. Runs in the executor.

    Made while it's sent, so the disk needs no room for it. Every file is replaced in
    one rename when it changes, so each is whole, whatever happens meanwhile.
    """
    is_dir = vault.stat(path).is_dir
    if is_dir:
        # In a folder of its own, so unpacking it doesn't strew notes about.
        top = f"{PurePosixPath(path).name if path else vault.root.name}/"
        entries, skip = _entries(vault, path), len(path) + 1 if path else 0
    else:
        top = ""
        entries, skip = iter([vault.stat(path)]), len(path) - len(Path(path).name)
    out = _Outbox()
    attached: dict[str, Path] = {}
    names: set[str] = set()
    with zipfile.ZipFile(out, "w") as archive:
        if is_dir:
            archive.mkdir(top)
        for entry in entries:
            name = top + entry.path[skip:]
            names.add(name)
            if entry.is_dir:
                archive.mkdir(name.encode("utf-8", "replace").decode())
                continue
            full = vault.resolve(entry.path)
            if name.endswith(MARKDOWN_SUFFIX):
                with suppress(FileNotFoundError):
                    attached |= vault.attachments(decode(full.read_bytes()))
            yield from _pack(archive, out, full, name, packed=True)
        for stored, full in sorted(attached.items()):
            name = f"{top}{ATTACHMENTS}/{stored}"
            if name not in names:
                yield from _pack(archive, out, full, name, packed=False)
    yield out.take()


def _look_up(vault: Vault, path: str) -> tuple[str, bytes | None]:
    """Return what the download is called, and its text if it's one note by itself."""
    path = vault.normalize(path)
    if any(part.startswith(".") for part in path.split("/")):
        raise NotFoundError(path)
    if vault.stat(path).is_dir:
        return f"{PurePosixPath(path).name if path else vault.root.name}.zip", None
    if not path.endswith(MARKDOWN_SUFFIX):
        raise NotFoundError(path)
    data = vault.read_bytes(path)
    name = PurePosixPath(path).name
    if vault.attachments(decode(data)):
        return f"{name.removesuffix(MARKDOWN_SUFFIX)}.zip", None
    return name, data


class NotesVaultExportView(HomeAssistantView):
    """Send a note, a folder, or the whole vault when no path is given."""

    url = EXPORT_URL
    name = "api:notes_vault:export"

    async def head(self, request: web.Request) -> web.StreamResponse:
        """Say whether there is something to export, which the UI asks first."""
        return await self.get(request)

    async def get(self, request: web.Request) -> web.StreamResponse:
        """Send a note as it is, or a zip when there's more to it than one file."""
        if not request[KEY_HASS_USER].is_admin:
            return self.json_message(
                "Only administrators can export notes.", HTTPStatus.FORBIDDEN
            )
        hass = request.app[KEY_HASS]
        manager = loaded_manager(hass)
        if manager is None:
            return self.json_message(
                "Notes Vault is not loaded.", HTTPStatus.SERVICE_UNAVAILABLE
            )
        vault, path = manager.vault, request.query.get("path", "")
        try:
            name, note = await hass.async_add_executor_job(_look_up, vault, path)
        except VaultError:
            return self.json_message(
                "There is no such note or folder.", HTTPStatus.NOT_FOUND
            )
        suffix = PurePosixPath(name).suffix
        headers = {
            hdrs.CONTENT_TYPE: "application/zip"
            if note is None
            else "text/markdown; charset=utf-8",
            hdrs.CONTENT_DISPOSITION: _disposition(f"notes{suffix}", name),
            hdrs.CACHE_CONTROL: "private, no-store",
            "X-Content-Type-Options": "nosniff",
        }
        if note is not None:
            return web.Response(body=note, headers=headers)
        response = web.StreamResponse(headers=headers)
        await response.prepare(request)
        if request.method == hdrs.METH_HEAD:
            return response
        pieces = zip_pieces(vault, vault.normalize(path))
        try:
            while (
                piece := await hass.async_add_executor_job(next, pieces, None)
            ) is not None:
                await response.write(piece)
        except (OSError, VaultError) as err:
            # Leaving it unfinished is what tells the browser that it failed. When it's
            # the browser that went away, there's nothing to report.
            if not isinstance(err, ConnectionError):
                _LOGGER.exception("Could not export %s", path or "the vault")
            raise
        finally:
            # Still busy with a piece if Home Assistant is stopping: it ends by itself.
            with suppress(ValueError):
                await hass.async_add_executor_job(pieces.close)
        await response.write_eof()
        return response
