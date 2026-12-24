"""Actions for reading and writing the vault.

These are what an MCP server for Home Assistant, a script or an automation uses. Most
return response data, so an assistant can read a note, search the vault and write back
without needing file access to the Home Assistant host.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import asdict
from datetime import timedelta
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.service import async_register_admin_service
from yarl import URL

from .const import DOMAIN, IMAGE_URL
from .images import MAX_IMAGE, async_read_image
from .manager import LockedFolderError, NotesVault, loaded_manager
from .vault import (
    IMAGE_FOLDER,
    IMAGE_TYPES,
    MARKDOWN_SUFFIX,
    ConflictError,
    FileInfo,
    InvalidPathError,
    NotFoundError,
    is_file_name,
    is_image_name,
)

ATTR_ENTITY_ID = "entity_id"
ATTR_DEVICE_ID = "device_id"
ATTR_AREA_ID = "area_id"
ATTR_NOTE = "note"
ATTR_APPEND = "append"
ATTR_PATH = "path"
ATTR_CONTENT = "content"
ATTR_QUERY = "query"
ATTR_LIMIT = "limit"
ATTR_FOLDER = "folder"
ATTR_RECURSIVE = "recursive"
ATTR_URL = "url"
ATTR_DATA = "data"
ATTR_NAME = "name"

#: How long a site gets to send a picture.
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=60)
#: How long the address get_image returns works, in seconds. Anyone who has it can
#: open it, so just long enough to fetch the picture.
IMAGE_LINK_SECONDS = 300

TARGET_SCHEMA = {
    vol.Exclusive(ATTR_ENTITY_ID, "target"): cv.entity_id,
    vol.Exclusive(ATTR_DEVICE_ID, "target"): cv.string,
    vol.Exclusive(ATTR_AREA_ID, "target"): cv.string,
}

GET_NOTE_SCHEMA = vol.Schema(TARGET_SCHEMA)
GET_TEMPLATE_SCHEMA = vol.Schema({**TARGET_SCHEMA, vol.Optional("template"): cv.string})
LIST_TEMPLATES_SCHEMA = vol.Schema(
    {vol.Optional("applies_to"): vol.In(["entity", "device", "area"])}
)
SET_NOTE_SCHEMA = vol.Schema(
    {
        **TARGET_SCHEMA,
        vol.Required(ATTR_NOTE): cv.string,
        vol.Optional(ATTR_APPEND, default=False): cv.boolean,
    }
)
READ_FILE_SCHEMA = vol.Schema({vol.Required(ATTR_PATH): cv.string})
WRITE_FILE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PATH): cv.string,
        vol.Required(ATTR_CONTENT): cv.string,
        vol.Optional(ATTR_APPEND, default=False): cv.boolean,
    }
)
DELETE_FILE_SCHEMA = vol.Schema({vol.Required(ATTR_PATH): cv.string})
LIST_FILES_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_FOLDER, default=""): cv.string,
        vol.Optional(ATTR_RECURSIVE, default=False): cv.boolean,
    }
)
SEARCH_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_QUERY): cv.string,
        vol.Optional(ATTR_LIMIT, default=20): vol.All(
            vol.Coerce(int), vol.Range(1, 200)
        ),
        vol.Optional(ATTR_FOLDER, default=""): cv.string,
    }
)
ADD_IMAGE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Exclusive(ATTR_URL, "source"): cv.url,
            vol.Exclusive(ATTR_DATA, "source"): cv.string,
            vol.Optional(ATTR_NAME): cv.string,
        }
    ),
    cv.has_at_least_one_key(ATTR_URL, ATTR_DATA),
)
GET_IMAGE_SCHEMA = vol.Schema({vol.Required(ATTR_NAME): cv.string})


def _manager(hass: HomeAssistant) -> NotesVault:
    if manager := loaded_manager(hass):
        return manager
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="not_loaded"
    )


def _target(manager: NotesVault, data: dict[str, Any]):
    return manager.resolve_target(
        entity_id=data.get(ATTR_ENTITY_ID),
        device_id=data.get(ATTR_DEVICE_ID),
        area_id=data.get(ATTR_AREA_ID),
    )


def _bad_path(path: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="invalid_path",
        translation_placeholders={"path": path},
    )


def _not_found(path: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="file_not_found",
        translation_placeholders={"path": path},
    )


def _image_error(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )


async def _download_image(hass: HomeAssistant, url: str) -> bytes:
    """Fetch a picture for the add_image action."""
    try:
        async with async_get_clientsession(hass).get(
            url, timeout=DOWNLOAD_TIMEOUT
        ) as resp:
            if resp.status != 200:
                raise _image_error("image_download", error=f"HTTP {resp.status}")
            data = await async_read_image(resp.content)
    except TimeoutError as err:
        raise _image_error("image_download", error="timeout") from err
    except (aiohttp.ClientError, ValueError) as err:
        # The kind of error only: its text can repeat a key from the address.
        raise _image_error("image_download", error=type(err).__name__) from err
    if data is None:
        raise _image_error("image_too_large")
    return data


def _decode_image(text: str) -> bytes:
    """Decode a picture sent as Base64, plain or as a data URL."""
    text = text.strip()
    if text.startswith("data:"):
        text = text.partition(",")[2]
    if len(text) > MAX_IMAGE * 3 // 2:
        raise _image_error("image_too_large")
    try:
        data = base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError) as err:
        raise _image_error("image_not_base64") from err
    if len(data) > MAX_IMAGE:
        raise _image_error("image_too_large")
    return data


def _picture_title(text: str) -> str:
    """Return what a picture was called, without what would pass for a path.

    The vault reads a name as a file's, where "Dr. Smith's meter" ends at the dot.
    """
    stem, dot, suffix = text.strip().rpartition(".")
    if dot and suffix.lower() in {*IMAGE_TYPES, "jpeg"}:
        text = stem
    return re.sub(r"[./\\]+", " ", text)


def _image_name(text: str) -> str:
    """Return the name in what a note holds, `![[name.png|300]]`, or a plain one."""
    text = text.strip().removeprefix("!").removeprefix("[[").removesuffix("]]")
    return text.partition("|")[0].strip().removeprefix(f"{IMAGE_FOLDER}/")


def _write_file(manager: NotesVault, path: str, content: str, append: bool) -> bool:
    """Write a file for the write_file action. Runs in the executor.

    Appending adds a line break if the file doesn't end with one. Overwriting keeps
    the previous version in the trash, since an assistant can't take it back.
    """
    vault = manager.vault
    full = vault.resolve(path)
    if full.is_dir() or any(parent.is_file() for parent in full.parents):
        raise ConflictError(path)
    if append and vault.exists(path):
        existing = vault.read_text(path)
        sep = "" if not existing or existing.endswith("\n") else "\n"
        return vault.write_text(path, existing + sep + content)
    if vault.exists(path) and vault.read_text(path) != content:
        vault.keep_version(path)
    return vault.write_text(path, content)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""

    async def get_note(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        return await manager.async_get_note(_target(manager, call.data))

    async def set_note(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        result = await manager.async_set_note(
            _target(manager, call.data),
            call.data[ATTR_NOTE],
            append=call.data[ATTR_APPEND],
            source="service",
            # An assistant replacing a note can't take back what it overwrote, so
            # the previous version goes to the trash.
            keep_previous=True,
        )
        return result if call.return_response else None

    async def read_file(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        path = call.data[ATTR_PATH]
        if is_file_name(path.rsplit("/", 1)[-1]):
            # An attached file isn't text, and can be too large to answer with.
            raise _bad_path(path)
        try:
            text = await hass.async_add_executor_job(manager.vault.read_text, path)
            info = await hass.async_add_executor_job(manager.vault.stat, path)
        except InvalidPathError as err:
            raise _bad_path(path) from err
        except NotFoundError as err:
            raise _not_found(path) from err
        return {"path": info.path, "content": text, "mtime": info.mtime}

    async def write_file(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        path = call.data[ATTR_PATH]
        content = call.data[ATTR_CONTENT]

        try:
            async with manager.lock:
                created = await hass.async_add_executor_job(
                    _write_file, manager, path, content, call.data[ATTR_APPEND]
                )
                if created:
                    await hass.async_add_executor_job(manager.index_file, path)
        except (InvalidPathError, ConflictError) as err:
            raise _bad_path(path) from err
        norm = manager.vault.normalize(path)
        manager.file_changed(norm, "service")
        return {"path": norm, "created": created} if call.return_response else None

    async def delete_file(call: ServiceCall) -> None:
        manager = _manager(hass)
        path = call.data[ATTR_PATH]
        try:
            # The same path as the panel's delete, so the generated folders stay
            # protected from an assistant too.
            await manager.async_delete(path)
        except LockedFolderError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="locked_folder",
                translation_placeholders={"path": path},
            ) from err
        except InvalidPathError as err:
            raise _bad_path(path) from err
        except NotFoundError as err:
            raise _not_found(path) from err

    async def list_files(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        folder = call.data[ATTR_FOLDER]

        def _list() -> list[dict[str, Any]]:
            if call.data[ATTR_RECURSIVE]:
                entries = list(manager.vault.walk(folder))
            else:
                entries = [
                    e
                    for e in manager.vault.list_dir(folder)
                    if not e.path.rsplit("/", 1)[-1].startswith(".")
                ]
            return [asdict(e) for e in entries]

        try:
            files = await hass.async_add_executor_job(_list)
        except InvalidPathError as err:
            raise _bad_path(folder) from err
        except NotFoundError as err:
            raise _not_found(folder) from err
        return {"folder": manager.vault.normalize(folder), "files": files}

    async def search(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        try:
            results = await hass.async_add_executor_job(
                lambda: manager.vault.search(
                    call.data[ATTR_QUERY],
                    limit=call.data[ATTR_LIMIT],
                    folder=call.data[ATTR_FOLDER],
                    skip=frozenset({manager.index_path}),
                )
            )
        except InvalidPathError as err:
            raise _bad_path(call.data[ATTR_FOLDER]) from err
        except NotFoundError as err:
            raise _not_found(call.data[ATTR_FOLDER]) from err
        for result in results:
            result["link"] = "[[" + result["path"].removesuffix(MARKDOWN_SUFFIX) + "]]"
        return {"results": results}

    async def sync(call: ServiceCall) -> ServiceResponse:
        stats = await _manager(hass).async_rescan()
        return dict(stats) if call.return_response else None

    only = SupportsResponse.ONLY
    optional = SupportsResponse.OPTIONAL
    hass.services.async_register(DOMAIN, "get_note", get_note, GET_NOTE_SCHEMA, only)
    _async_setup_template_services(hass)
    _async_setup_image_services(hass)
    # Everything that writes, or reads beyond a single object's note, needs an
    # administrator: the vault can hold anything, not just notes on entities.
    for name, func, schema, response in (
        ("set_note", set_note, SET_NOTE_SCHEMA, optional),
        ("read_file", read_file, READ_FILE_SCHEMA, only),
        ("write_file", write_file, WRITE_FILE_SCHEMA, optional),
        ("delete_file", delete_file, DELETE_FILE_SCHEMA, SupportsResponse.NONE),
        ("list_files", list_files, LIST_FILES_SCHEMA, only),
        ("search", search, SEARCH_SCHEMA, only),
        ("sync", sync, vol.Schema({}), optional),
    ):
        async_register_admin_service(hass, DOMAIN, name, func, schema, response)


@callback
def _async_setup_template_services(hass: HomeAssistant) -> None:
    """Register the template actions. Open to every user, like get_note."""

    async def get_template(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        result = await manager.async_template(
            _target(manager, call.data), call.data.get("template")
        )
        if result is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_template",
                translation_placeholders={"name": call.data.get("template") or ""},
            )
        return result

    async def list_templates(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        return {"templates": await manager.async_templates(call.data.get("applies_to"))}

    only = SupportsResponse.ONLY
    hass.services.async_register(
        DOMAIN, "get_template", get_template, GET_TEMPLATE_SCHEMA, only
    )
    hass.services.async_register(
        DOMAIN, "list_templates", list_templates, LIST_TEMPLATES_SCHEMA, only
    )


@callback
def _async_setup_image_services(hass: HomeAssistant) -> None:
    """Register the picture actions. For administrators: see async_setup_services."""

    async def add_image(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        name = call.data.get(ATTR_NAME, "")
        if url := call.data.get(ATTR_URL):
            data = await _download_image(hass, url)
            name = name or URL(url).name
        else:
            data = await hass.async_add_executor_job(
                _decode_image, call.data[ATTR_DATA]
            )
        stored = await manager.async_add_image(data, _picture_title(name))
        if stored is None:
            raise _image_error("not_an_image")
        return {"name": stored, "link": f"![[{stored}]]", "size": len(data)}

    async def get_image(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        name = _image_name(call.data[ATTR_NAME])

        def _stat() -> FileInfo:
            manager.vault.image_file(name)
            return manager.vault.stat(f"{IMAGE_FOLDER}/{name}")

        if not is_image_name(name):
            raise _not_found(name)
        try:
            info = await hass.async_add_executor_job(_stat)
        except (InvalidPathError, NotFoundError) as err:
            raise _not_found(name) from err
        path = async_sign_path(
            hass, f"{IMAGE_URL}/{name}", timedelta(seconds=IMAGE_LINK_SECONDS)
        )
        try:
            base = get_url(hass)
        except NoURLAvailableError:
            base = None
        return {
            "name": name,
            "url": f"{base}{path}" if base else None,
            "path": path,
            "expires_in": IMAGE_LINK_SECONDS,
            "content_type": IMAGE_TYPES[name.rsplit(".", 1)[-1]],
            "size": info.size,
        }

    for name, func, schema in (
        ("add_image", add_image, ADD_IMAGE_SCHEMA),
        ("get_image", get_image, GET_IMAGE_SCHEMA),
    ):
        async_register_admin_service(
            hass, DOMAIN, name, func, schema, SupportsResponse.ONLY
        )
