"""The vault on disk: paths, Markdown frontmatter, search and link rewriting.

Nothing in here imports Home Assistant. Every method is blocking file I/O, so the
integration calls them through the executor.
"""

from __future__ import annotations

import codecs
import errno
import hashlib
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

#: Characters Obsidian refuses in a file name, plus the path separators.
_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f]')
_FRONTMATTER = re.compile(
    r"\A---[ \t]*\r?\n(.*?\r?\n)?(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)", re.DOTALL
)

MARKDOWN_SUFFIX = ".md"

#: A byte that isn't UTF-8 is read as Windows would have written it, so that saving a
#: note from an old editor doesn't lose its accents.
_DECODE_ERRORS = "notes_vault_cp1252"
codecs.register_error(
    _DECODE_ERRORS,
    lambda err: (err.object[err.start : err.end].decode("cp1252", "replace"), err.end),
)

#: Where deleted notes and replaced versions go. The same folder Obsidian moves
#: deleted notes to, and hidden, so nothing else in the vault sees it.
TRASH_FOLDER = ".trash"

#: Pictures pasted or dropped into notes. Hidden, so they stay out of the note tree.
IMAGE_FOLDER = ".images"
#: The formats every browser shows, by suffix. No SVG: it can carry scripts.
IMAGE_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "avif": "image/avif",
}
#: A name `add_image` gives out. Anything else in the folder was put there by hand and
#: is neither served nor cleaned up.
# Bounded, or looking for one in a long unbroken run of letters takes forever.
_IMAGE_NAME = re.compile(
    rf"[a-z0-9-]{{1,40}}-[0-9a-f]{{10}}\.(?:{'|'.join(IMAGE_TYPES)})"
)

#: Files attached to notes, out of sight like the pictures.
FILE_FOLDER = ".files"
#: A name `add_file` gives out. The longer hash tells one from a picture's name, so a
#: picture can be attached as a file too.
_FILE_NAME = re.compile(r"[a-z0-9-]{1,40}-[0-9a-f]{16}(?:\.[a-z0-9]{1,10})?")
#: The same in a note, with the name it's shown under. In a table the `|` is escaped.
_FILE_USE = re.compile(rf"({_FILE_NAME.pattern})(?:\\?\|([^\]\n]*))?")

#: Where pictures and files go that no note uses. Nothing in it is deleted by itself.
BIN_FOLDER = ".unused"

#: What every write goes through on its way to its own name, in one rename.
_TEMP_PREFIX, _TEMP_SUFFIX = ".~", ".tmp"
#: How old one has to be to be left over from a crash rather than still arriving.
_TEMP_AGE = 86400


class VaultError(Exception):
    """Base error for vault operations."""


class InvalidPathError(VaultError):
    """The path points outside the vault or is otherwise unusable."""


class NotFoundError(VaultError):
    """The file or folder does not exist."""


class ConflictError(VaultError):
    """The operation clashes with what is on disk (missing parent, existing target)."""


class StaleError(VaultError):
    """The file changed since the version a write was based on."""


@dataclass(slots=True)
class Note:
    """A Markdown file split into its frontmatter and body."""

    frontmatter: dict[str, Any]
    body: str
    #: False when the file has a frontmatter block that is not valid YAML. Such a file
    #: is never rewritten by the generator, so a typo in Obsidian cannot cost the note.
    valid: bool = True
    #: The block that isn't valid YAML, as it is in the file, to be put back on saving.
    raw: str = ""

    def with_body(self, body: str) -> str:
        """Return the file's text with another body, whatever its frontmatter is."""
        return render_note(self.frontmatter, body) if self.valid else self.raw + body


@dataclass(slots=True)
class FileInfo:
    """What a directory listing needs to know about one entry."""

    path: str
    is_dir: bool
    size: int
    mtime: float
    #: A link, which can lead out of the vault.
    is_link: bool = False


@dataclass(slots=True)
class Stored:
    """A picture or file that was added to the vault."""

    name: str
    is_image: bool
    size: int
    #: When it was put in the bin, or None when it isn't in it.
    binned: float | None
    #: The notes using it, each with the name it gives the file, if any.
    uses: dict[str, str]


def safe_name(name: str) -> str:
    """Turn a display name into something usable as an Obsidian file name."""
    cleaned = _UNSAFE_NAME.sub(" ", str(name))
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".")
    return cleaned or "Unnamed"


def is_image_name(name: str) -> bool:
    """Return whether this is the name of a picture `add_image` stored."""
    return _IMAGE_NAME.fullmatch(name) is not None


def is_file_name(name: str) -> bool:
    """Return whether this is the name of a file `add_file` stored."""
    return _FILE_NAME.fullmatch(name) is not None


def _is_temp(name: str) -> bool:
    return name.startswith(_TEMP_PREFIX) and name.endswith(_TEMP_SUFFIX)


def _slug(name: str) -> str:
    """Turn a file name into something safe in an address and in a note."""
    slug = re.sub(r"[^a-z0-9]+", "-", PurePosixPath(name).stem.lower())
    return slug.strip("-")[:40].strip("-")


class Incoming:
    """A file on its way in, written to disk as it arrives rather than held in memory."""

    def __init__(self, vault: Vault) -> None:
        """Start an empty file, out of sight in the root of the vault."""
        vault.ensure()
        fd, tmp = tempfile.mkstemp(
            dir=vault.root, prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX
        )
        self._handle = os.fdopen(fd, "wb")
        self._vault = vault
        self._name = Path(tmp).name
        self._hash = hashlib.sha256()
        self.size = 0

    @property
    def path(self) -> Path:
        """Where it is. The vault's folder can be renamed while a file comes in."""
        return self._vault.root / self._name

    @property
    def digest(self) -> str:
        """The hash of what came in."""
        return self._hash.hexdigest()

    def write(self, data: bytes | bytearray) -> None:
        """Add a piece."""
        self._handle.write(data)
        self._hash.update(data)
        self.size += len(data)

    def move_to(self, target: Path) -> None:
        """Give the finished file its place."""
        self._handle.close()
        try:
            self.path.replace(target)
        except OSError as err:
            # A folder in the vault can be another disk.
            if err.errno != errno.EXDEV:
                raise
            shutil.move(self.path, target)

    def discard(self) -> None:
        """Forget it. Safe after `move_to`."""
        with suppress(OSError):  # A full disk fails the last write again on close.
            self._handle.close()
        self.path.unlink(missing_ok=True)


def image_suffix(data: bytes) -> str | None:
    """Tell a picture's format from its first bytes, whatever the file was called."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "avif"
    return None


def decode(data: bytes) -> str:
    """Return the text of a file, whatever wrote it."""
    return data.decode("utf-8", errors=_DECODE_ERRORS)


def parse_note(text: str) -> Note:
    """Split Markdown into frontmatter and body."""
    text = text.removeprefix("\ufeff")
    match = _FRONTMATTER.match(text)
    if not match:
        return Note({}, text)
    raw = match.group(1) or ""
    body = text[match.end() :]
    try:
        data = yaml.safe_load(raw) if raw.strip() else {}
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        # Not only YAMLError: a date like 2024-02-30 is a ValueError.
        return Note({}, body, valid=False, raw=match.group(0))
    if data is None:
        data = {}
    if not isinstance(data, dict):
        # Text between two dividers, which is part of the note.
        return Note({}, text)
    return Note(data, body)


def render_note(frontmatter: dict[str, Any], body: str) -> str:
    """Join frontmatter and body back into Markdown."""
    if not frontmatter:
        return body
    dumped = yaml.safe_dump(
        frontmatter,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=10_000,
    )
    return f"---\n{dumped}---\n{body}"


_LINK_WITH_LABEL = re.compile(r"!?\[\[([^\]|]+)(?:\|([^\]]*))?\]\]")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def plain_text(line: str) -> str:
    """Reduce one line of Markdown to what a reader sees, for snippets.

    Wikilinks become their label (or the note's name), Markdown links their text, and
    list markers, heading marks, quotes and emphasis go.
    """
    text = _LINK_WITH_LABEL.sub(
        lambda m: m.group(2) or PurePosixPath(m.group(1).split("#")[0]).name, line
    )
    text = _MD_LINK.sub(r"\1", text)
    text = re.sub(r"^\s*(?:[-*+]|\d+\.|>|#{1,6})\s+", "", text)
    text = re.sub(r"^\s*\[[ xX]\]\s+", "", text)
    text = re.sub(r"(\*\*|__|\*|_|`|~~)(.+?)\1", r"\2", text)
    return text.strip()


def link_target(path: str) -> str:
    """Return the vault path without the Markdown suffix, as a wikilink uses it."""
    return path.removesuffix(MARKDOWN_SUFFIX)


def wikilink(path: str, label: str | None = None) -> str:
    """Build an unambiguous wikilink to a vault path."""
    target = link_target(path)
    stem = PurePosixPath(target).name
    if label is None:
        label = stem
    if label == target:
        return f"[[{target}]]"
    return f"[[{target}|{label}]]"


def link_names(targets: list[str]) -> dict[str, str]:
    """Map what a wikilink can say to the note it means, as paths without suffix.

    A full path means that note. A bare name means the first note called that.
    """
    names: dict[str, str] = {}
    for target in sorted(targets):
        names.setdefault(PurePosixPath(target).name, target)
    return names | {target: target for target in targets}


class Vault:
    """A folder of Markdown files, addressed by POSIX paths relative to its root."""

    def __init__(self, root: Path) -> None:
        """Wrap a folder. It is created on first use."""
        self.root = root

    def ensure(self) -> None:
        """Create the root folder if it does not exist."""
        self.root.mkdir(parents=True, exist_ok=True)

    def relocate(self, root: Path) -> None:
        """Rename the root folder, hidden folders and all, and carry on from there.

        One rename rather than a copy, so it either happens or changes nothing. A
        missing old folder means it was already renamed by hand: just follow it.
        """
        if self.root.exists():
            same = root.exists() and root.samefile(self.root)  # Only the case differs.
            if root.exists() and not same:
                if not root.is_dir() or any(root.iterdir()):
                    raise ConflictError(str(root))
                root.rmdir()
            root.parent.mkdir(parents=True, exist_ok=True)
            self.root.rename(root)
        self.root = root

    # -- Paths ---------------------------------------------------------------------

    @staticmethod
    def normalize(path: str) -> str:
        """Normalise a relative path, refusing anything that climbs out of the root."""
        parts: list[str] = []
        for part in path.replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            if part == ".." or "\x00" in part:
                raise InvalidPathError(path)
            parts.append(part)
        return "/".join(parts)

    def resolve(self, path: str) -> Path:
        """Return the absolute path for a vault path, guaranteed to be inside the root."""
        rel = self.normalize(path)
        full = self.root / rel if rel else self.root
        root = self.root.resolve()
        resolved = full.resolve()
        if resolved != root and root not in resolved.parents:
            raise InvalidPathError(path)
        return full

    def leaves(self, entry: FileInfo) -> bool:
        """Return whether a listed entry is a link that leads out of the vault."""
        if not entry.is_link:
            return False
        try:
            self.resolve(entry.path)
        except InvalidPathError:
            return True
        return False

    # -- Plain file operations -----------------------------------------------------

    def exists(self, path: str) -> bool:
        """Return whether the path exists."""
        return self.resolve(path).exists()

    def stat(self, path: str) -> FileInfo:
        """Describe one file or folder."""
        full = self.resolve(path)
        try:
            st = full.stat()
        except FileNotFoundError as err:
            raise NotFoundError(path) from err
        return FileInfo(
            self.normalize(path),
            full.is_dir(),
            0 if full.is_dir() else st.st_size,
            st.st_mtime,
        )

    def list_dir(self, path: str = "") -> list[FileInfo]:
        """List the direct children of a folder."""
        full = self.resolve(path)
        if not full.is_dir():
            raise NotFoundError(path)
        base = self.normalize(path)
        entries: list[FileInfo] = []
        with os.scandir(full) as it:
            for entry in it:
                if _is_temp(entry.name):
                    continue
                # Every write goes through a temporary file renamed into place, so
                # one can vanish between the listing and the stat. It was never a
                # note anyway.
                try:
                    st = entry.stat()
                    is_dir = entry.is_dir()
                except FileNotFoundError:
                    continue
                entries.append(
                    FileInfo(
                        f"{base}/{entry.name}" if base else entry.name,
                        is_dir,
                        0 if is_dir else st.st_size,
                        st.st_mtime,
                        entry.is_symlink() or entry.is_junction(),
                    )
                )
        entries.sort(key=lambda e: (not e.is_dir, e.path.lower()))
        return entries

    def walk(
        self, path: str = "", *, include_hidden: bool = False
    ) -> Iterator[FileInfo]:
        """Yield every file below a folder."""
        stack = [path]
        while stack:
            current = stack.pop()
            for entry in self.list_dir(current):
                name = PurePosixPath(entry.path).name
                if not include_hidden and name.startswith("."):
                    continue
                if self.leaves(entry):
                    continue
                if entry.is_dir:
                    stack.append(entry.path)
                else:
                    yield entry

    def iter_markdown(self, path: str = "") -> Iterator[str]:
        """Yield the path of every Markdown file below a folder, skipping hidden ones."""
        for entry in self.walk(path):
            if entry.path.endswith(MARKDOWN_SUFFIX):
                yield entry.path

    def read_bytes(self, path: str) -> bytes:
        """Read a file."""
        full = self.resolve(path)
        if not full.is_file():
            raise NotFoundError(path)
        return full.read_bytes()

    def read_text(self, path: str) -> str:
        """Read a text file."""
        return decode(self.read_bytes(path))

    def _writable(self, path: str, make_parents: bool) -> Path:
        """Return where a file goes, once it can go there."""
        full = self.resolve(path)
        if full == self.root.resolve() or full.is_dir():
            raise ConflictError(path)
        if make_parents:
            full.parent.mkdir(parents=True, exist_ok=True)
        elif not full.parent.is_dir():
            raise ConflictError(path)
        return full

    def place(
        self, incoming: Incoming, path: str, *, make_parents: bool = True
    ) -> bool:
        """Put a file that came in where it goes. Return True if it's a new one."""
        full = self._writable(path, make_parents)
        created = not full.exists()
        incoming.move_to(full)
        return created

    def free_space(self) -> int:
        """Return how many bytes the disk with the vault has left."""
        self.ensure()
        return shutil.disk_usage(self.root).free

    def write_bytes(
        self, path: str, data: bytes | bytearray, *, make_parents: bool = True
    ) -> bool:
        """Write a file atomically. Return True if the file did not exist before."""
        full = self._writable(path, make_parents)
        created = not full.exists()
        fd, tmp = tempfile.mkstemp(
            dir=full.parent, prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            Path(tmp).replace(full)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return created

    def write_text(self, path: str, text: str, *, make_parents: bool = True) -> bool:
        """Write a text file atomically. Return True if it was created."""
        return self.write_bytes(path, text.encode("utf-8"), make_parents=make_parents)

    def mkdir(self, path: str, *, parents: bool = False) -> None:
        """Create a folder."""
        full = self.resolve(path)
        if full.exists():
            raise ConflictError(path)
        if not parents and not full.parent.is_dir():
            raise ConflictError(path)
        full.mkdir(parents=parents)

    def check_unchanged(self, path: str, mtime: float | None) -> None:
        """Refuse a write based on a version of the file that is no longer current.

        `mtime` is the modification time the writer read. None means the writer
        believed the file didn't exist yet.
        """
        full = self.resolve(path)
        current = full.stat().st_mtime if full.is_file() else None
        if current != mtime:
            raise StaleError(path)

    def trash(self, path: str) -> str:
        """Move a file or folder to the trash instead of deleting it.

        Returns where it went. Anything already in the trash is deleted for good.
        """
        rel = self.normalize(path)
        if rel == TRASH_FOLDER or rel.startswith(f"{TRASH_FOLDER}/"):
            self.delete(rel)
            return rel
        full = self.resolve(rel)
        if full.resolve() == self.root.resolve():
            raise InvalidPathError(path)
        if not full.exists():
            raise NotFoundError(path)
        dest = self._trash_path(PurePosixPath(rel).name, is_dir=full.is_dir())
        target = self.resolve(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        full.rename(target)
        # The age the trash is emptied by is the time it was thrown away, not the
        # time the file was last edited.
        os.utime(target)
        return dest

    def keep_version(self, path: str) -> str | None:
        """Copy a file to the trash before it's overwritten. Returns the copy's path."""
        full = self.resolve(path)
        if not full.is_file():
            return None
        stamp = time.strftime("%Y-%m-%d %H-%M-%S")
        name = PurePosixPath(self.normalize(path))
        dest = self._trash_path(f"{name.stem} ({stamp}){name.suffix}", is_dir=False)
        self.write_bytes(dest, full.read_bytes())
        return dest

    def _trash_path(self, name: str, *, is_dir: bool) -> str:
        """Pick a free name in the trash, numbering it when the name is taken."""
        pure = PurePosixPath(name)
        stem, suffix = (name, "") if is_dir else (pure.stem, pure.suffix)
        candidate, n = name, 1
        while self.resolve(f"{TRASH_FOLDER}/{candidate}").exists():
            n += 1
            candidate = f"{stem} {n}{suffix}"
        return f"{TRASH_FOLDER}/{candidate}"

    def empty_trash(self, max_age: float) -> int:
        """Delete what has been in the trash longer than `max_age` seconds."""
        trash = self.resolve(TRASH_FOLDER)
        if not trash.is_dir():
            return 0
        cutoff = time.time() - max_age
        removed = 0
        for entry in trash.iterdir():
            if entry.lstat().st_mtime >= cutoff:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed += 1
        return removed

    def delete(self, path: str) -> None:
        """Delete a file or a folder with everything in it."""
        full = self.resolve(path)
        if full.resolve() == self.root.resolve():
            raise InvalidPathError(path)
        if full.is_dir():
            shutil.rmtree(full)
        elif full.exists():
            full.unlink()
        else:
            raise NotFoundError(path)

    def move(
        self, src: str, dst: str, *, overwrite: bool = True, copy: bool = False
    ) -> bool:
        """Move or copy a file or folder. Return True if the destination was created."""
        source = self.resolve(src)
        target = self.resolve(dst)
        if not source.exists():
            raise NotFoundError(src)
        if (
            source.resolve() == self.root.resolve()
            or target.resolve() == self.root.resolve()
        ):
            raise InvalidPathError(dst)
        if not target.parent.is_dir():
            raise ConflictError(dst)
        if (
            source.resolve() in target.resolve().parents
            or target.resolve() in source.resolve().parents
        ):
            # Into itself, or over the folder that it's in.
            raise ConflictError(dst)
        created = not target.exists()
        if not created:
            if not overwrite:
                raise ConflictError(dst)
            if source.resolve() == target.resolve():
                return False
            if target.is_dir():
                self.trash(dst)
            else:
                target.unlink()
        if copy:
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)
        else:
            source.replace(target)
        return created

    # -- Notes ---------------------------------------------------------------------

    def read_note(self, path: str) -> Note:
        """Read and parse a Markdown file."""
        return parse_note(self.read_text(path))

    def read_frontmatter(self, path: str) -> dict[str, Any]:
        """Parse only the frontmatter, reading as little of the file as possible."""
        full = self.resolve(path)
        with full.open("rb") as handle:
            head = handle.read(64 * 1024)
        text = head.decode("utf-8", errors="replace").removeprefix("\ufeff")
        if not text.startswith("---"):
            return {}
        if len(head) == 64 * 1024:
            text = self.read_text(path)
        return parse_note(text).frontmatter

    def search(
        self,
        query: str,
        *,
        limit: int = 20,
        folder: str = "",
        skip: frozenset[str] = frozenset(),
    ) -> list[dict[str, Any]]:
        """Find notes whose path or content contains every word of the query."""
        words = [w.lower() for w in query.split() if w]
        if not words:
            return []
        results: list[tuple[int, dict[str, Any]]] = []
        for path in self.iter_markdown(folder):
            if path in skip:
                continue
            try:
                text = self.read_text(path)
            except VaultError:
                continue
            haystack = f"{path}\n{text}".lower()
            if not all(w in haystack for w in words):
                continue
            path_hits = sum(w in path.lower() for w in words)
            snippet = ""
            for line in text.splitlines():
                if any(w in line.lower() for w in words):
                    snippet = line.strip()[:200]
                    break
            results.append((path_hits, {"path": path, "snippet": snippet}))
        results.sort(key=lambda r: (-r[0], r[1]["path"]))
        return [r for _, r in results[:limit]]

    # -- Pictures and files --------------------------------------------------------

    def _stored_file(self, folder: str, name: str) -> Path:
        """Return where a picture or file is. One in the bin still works in a note."""
        for place in (folder, BIN_FOLDER):
            full = self.resolve(f"{place}/{name}")
            if full.is_file():
                return full
        raise NotFoundError(name)

    def put_back(self, name: str, now: float | None = None) -> bool:
        """Take a picture or file out of the bin. Return whether it was in it."""
        if not (is_image_name(name) or is_file_name(name)):
            return False
        source = self.resolve(f"{BIN_FOLDER}/{name}")
        if not source.is_file():
            return False
        self._shift(source, IMAGE_FOLDER if is_image_name(name) else FILE_FOLDER, now)
        return True

    def _shift(self, source: Path, folder: str, now: float | None) -> None:
        """Move a picture or file, and note the time. The name says what's in it."""
        target = self.resolve(f"{folder}/{source.name}")
        target.parent.mkdir(exist_ok=True)
        source.replace(target)
        os.utime(target, None if now is None else (now, now))

    def add_image(self, data: bytes, name: str = "") -> str | None:
        """Store a picture and return its name, or None if it isn't one.

        The name carries a hash of the content: the same picture is stored once, and
        a name in a note can be found by looking for it as plain text.
        """
        suffix = image_suffix(data)
        if suffix is None:
            return None
        slug = _slug(name) or "image"
        digest = hashlib.sha256(data).hexdigest()[:10]
        stored = f"{slug}-{digest}.{suffix}"
        path = f"{IMAGE_FOLDER}/{stored}"
        if not self.put_back(stored) and not self.exists(path):
            self.write_bytes(path, data)
        return stored

    def image_file(self, name: str) -> Path:
        """Return where a stored picture is."""
        return self._stored_file(IMAGE_FOLDER, name)

    def add_file(self, incoming: Incoming, name: str = "") -> str:
        """Keep a file that came in, and return the name notes refer to it by.

        Named like a picture, so the same file is stored once here too.
        """
        suffix = PurePosixPath(name).suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
            suffix = ""
        stored = f"{_slug(name) or 'file'}-{incoming.digest[:16]}{suffix}"
        path = f"{FILE_FOLDER}/{stored}"
        if self.put_back(stored) or self.exists(path):
            incoming.discard()
        else:
            self.place(incoming, path)
        return stored

    def attached_file(self, name: str) -> Path:
        """Return where an attached file is."""
        if not is_file_name(name):
            raise NotFoundError(name)
        return self._stored_file(FILE_FOLDER, name)

    def attachments(self, text: str) -> dict[str, Path]:
        """Return where the pictures and files a note uses are, by name."""
        found: dict[str, Path] = {}
        for names, where in (
            (_IMAGE_NAME.findall(text), self.image_file),
            (_FILE_NAME.findall(text), self.attached_file),
        ):
            for name in names:
                with suppress(VaultError):
                    found[name] = where(name)
        return found

    def _stored(self) -> Iterator[tuple[str, FileInfo, bool]]:
        """Yield each picture and file: its name, where it is, and if that's the bin."""
        for folder, is_ours in (
            (IMAGE_FOLDER, is_image_name),
            (FILE_FOLDER, is_file_name),
            (BIN_FOLDER, lambda name: is_image_name(name) or is_file_name(name)),
        ):
            if not self.resolve(folder).is_dir():
                continue
            for entry in self.list_dir(folder):
                name = PurePosixPath(entry.path).name
                if not entry.is_dir and is_ours(name):
                    yield name, entry, folder == BIN_FOLDER

    def _uses(self) -> dict[str, dict[str, str]]:
        """Return the notes using each picture and file, and the name they give it.

        Notes in the trash don't count. A note that can't be read raises, rather than
        passing for one without pictures.
        """
        found: dict[str, dict[str, str]] = {}
        for path in self.iter_markdown():
            text = self.read_text(path)
            for name in _IMAGE_NAME.findall(text):
                found.setdefault(name, {})[path] = ""
            for name, label in _FILE_USE.findall(text):
                notes = found.setdefault(name, {})
                notes[path] = notes.get(path) or label.strip()
        return found

    def stored(self) -> list[Stored]:
        """List every picture and file, in the bin or not."""
        uses = self._uses()
        found: dict[str, Stored] = {}
        for name, entry, binned in self._stored():
            # In both places when a sync app put one back. The bin comes last.
            if name not in found:
                found[name] = Stored(
                    name,
                    is_image_name(name),
                    entry.size,
                    entry.mtime if binned else None,
                    uses.get(name, {}),
                )
        return list(found.values())

    def delete_binned(self, names: list[str]) -> list[str]:
        """Delete these from the bin for good, and return which ones went.

        One that a note uses again by now stays.
        """
        uses = self._uses()
        binned = {name: entry for name, entry, binned in self._stored() if binned}
        gone = [name for name in dict.fromkeys(names) if name in binned]
        gone = [name for name in gone if name not in uses]
        for name in gone:
            self.resolve(binned[name].path).unlink(missing_ok=True)
        return gone

    def prune_unused(
        self, unused: dict[str, float], max_age: float, now: float | None = None
    ) -> dict[str, float]:
        """Put pictures and files no note has used for `max_age` seconds in the bin.

        `unused` is when each was first seen unused, as the last call returned it. One
        in the bin that a note uses again is put back.
        """
        for left in self.root.glob(f"{_TEMP_PREFIX}*{_TEMP_SUFFIX}"):
            # An upload cut off by a crash or a power cut.
            with suppress(OSError):
                if time.time() - left.stat().st_mtime > _TEMP_AGE:
                    left.unlink()
        now = time.time() if now is None else now
        found: dict[str, FileInfo] = {}
        binned: set[str] = set()
        for name, entry, in_bin in self._stored():
            if in_bin:
                binned.add(name)
            else:
                found[name] = entry
        if not found and not binned:
            return {}
        uses = self._uses()
        for name in binned & uses.keys():
            self.put_back(name, now)
        kept: dict[str, float] = {}
        for name in found.keys() - uses.keys():
            since = unused.get(name)
            if now < found[name].mtime:
                # The clock is behind, as on a Raspberry Pi that just started. Its
                # time would make the picture look unused for years once it's right.
                if since is not None:
                    kept[name] = since
                continue
            # A clock that was ahead must not keep a picture around for good.
            since = now if since is None else min(since, now)
            if now - since >= max_age:
                self._shift(self.resolve(found[name].path), BIN_FOLDER, now)
            else:
                kept[name] = since
        return kept

    def rewrite_links(self, renames: dict[str, str]) -> list[str]:
        """Point wikilinks at renamed notes. Keys and values are paths without suffix.

        Called once the files have moved. Both the full-path form and the bare file
        name form are rewritten, so a link written as ``[[light.kitchen]]`` and one
        written as ``[[Home Assistant/Entities/light.kitchen]]`` both follow the
        rename. A bare name that meant another note of that name is left alone.
        """
        if not renames:
            return []
        now = [link_target(path) for path in self.iter_markdown()]
        origin = {new: old for old, new in renames.items()}
        meant_before = link_names([origin.get(path, path) for path in now])
        means_now = link_names(now)
        targets: dict[str, str] = {}
        for old, new in renames.items():
            name, new_name = PurePosixPath(old).name, PurePosixPath(new).name
            if meant_before.get(name, old) == old:
                targets[name] = new_name if means_now.get(new_name, new) == new else new
            targets[old] = new
        pattern = re.compile(
            r"\[\[("
            + "|".join(re.escape(t) for t in sorted(targets, key=len, reverse=True))
            + r")(?=\\?\||[\]#^])"
        )

        def rewrite(value: Any) -> Any:
            if isinstance(value, str):
                return pattern.sub(lambda m: f"[[{targets[m.group(1)]}", value)
            if isinstance(value, list):
                return [rewrite(item) for item in value]
            if isinstance(value, dict):
                return {key: rewrite(item) for key, item in value.items()}
            return value

        # YAML may double an apostrophe, so such a name can be there without matching.
        quoted = any("'" in target for target in targets)
        changed: list[str] = []
        for path in self.iter_markdown():
            text = self.read_text(path)
            updated = rewrite(text)
            if updated == text and not quoted:
                continue
            note = parse_note(text)
            # A name with a quote in it is written differently in YAML, so replacing
            # it as text can miss it or break the block. Only then is the block
            # written afresh, which would cost the user's own comments and layout.
            if note.valid and note.frontmatter:
                wanted = rewrite(note.frontmatter)
                result = parse_note(updated)
                if not result.valid or result.frontmatter != wanted:
                    updated = render_note(wanted, rewrite(note.body))
            if updated != text:
                self.write_text(path, updated)
                changed.append(path)
        return changed
