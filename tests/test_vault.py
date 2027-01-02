"""The file layer: paths, frontmatter, search and link rewriting."""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from custom_components.notes_vault.vault import (
    BIN_FOLDER,
    IMAGE_FOLDER,
    ConflictError,
    InvalidPathError,
    Vault,
    is_image_name,
    parse_note,
    plain_text,
    render_note,
    safe_name,
    wikilink,
)


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    """Return an empty vault."""
    v = Vault(tmp_path / "vault")
    v.ensure()
    return v


@pytest.mark.parametrize("path", ["../x.md", "a/../../x.md", "a/\x00.md"])
def test_paths_cannot_escape(vault: Vault, path: str) -> None:
    """Nothing reaches outside the root, however the path is spelled."""
    with pytest.raises(InvalidPathError):
        vault.resolve(path)


def test_symlink_out_of_vault_is_refused(vault: Vault, tmp_path: Path) -> None:
    """A symlink pointing outside is treated as outside."""
    (tmp_path / "secret").mkdir()
    (vault.root / "link").symlink_to(tmp_path / "secret")
    with pytest.raises(InvalidPathError):
        vault.resolve("link/file.md")


def test_frontmatter_round_trip() -> None:
    """Frontmatter and body split apart and join back without losing either."""
    text = "---\nname: Kitchen\ntags:\n- a\n---\nHello [[light.kitchen]]\n"
    note = parse_note(text)
    assert note.frontmatter == {"name": "Kitchen", "tags": ["a"]}
    assert note.body == "Hello [[light.kitchen]]\n"
    assert parse_note(render_note(note.frontmatter, note.body)) == note


def test_invalid_frontmatter_is_flagged() -> None:
    """Broken YAML is reported rather than silently dropped."""
    note = parse_note("---\nname: [unclosed\n---\nbody\n")
    assert not note.valid
    assert note.body == "body\n"


def test_no_frontmatter() -> None:
    """A plain Markdown file is all body."""
    note = parse_note("# Title\n")
    assert note.frontmatter == {}
    assert note.body == "# Title\n"


def test_safe_name() -> None:
    """Characters Obsidian rejects in file names are replaced."""
    assert safe_name("Living room: lamp #2 [left]") == "Living room lamp 2 left"
    assert safe_name("...") == "Unnamed"


def test_wikilink() -> None:
    """Links use the full path and keep a readable label."""
    assert wikilink("HA/Devices/Lamp.md") == "[[HA/Devices/Lamp|Lamp]]"
    assert wikilink("Lamp.md") == "[[Lamp]]"


def test_write_needs_parent_when_asked(vault: Vault) -> None:
    """WebDAV writes refuse missing parents; everything else creates them."""
    with pytest.raises(ConflictError):
        vault.write_text("missing/x.md", "x", make_parents=False)
    assert vault.write_text("missing/x.md", "x") is True
    assert vault.write_text("missing/x.md", "y") is False
    assert vault.read_text("missing/x.md") == "y"


def test_search_ranks_path_matches_first(vault: Vault) -> None:
    """A hit in the file name beats one in the text."""
    vault.write_text("Boiler.md", "Serviced in March")
    vault.write_text("Log.md", "The boiler was serviced")
    vault.write_text(".obsidian/boiler.md", "hidden")
    results = vault.search("boiler serviced")
    assert [r["path"] for r in results] == ["Boiler.md", "Log.md"]
    assert results[1]["snippet"] == "The boiler was serviced"


def test_rewrite_links(vault: Vault) -> None:
    """Both link spellings follow a rename; similar names are left alone."""
    vault.write_text(
        "Note.md",
        "[[light.a]] [[light.a|A]] [[HA/Entities/light.a#x]] [[light.ab]]",
    )
    changed = vault.rewrite_links({"HA/Entities/light.a": "HA/Entities/light.b"})
    assert changed == ["Note.md"]
    assert vault.read_text("Note.md") == (
        "[[light.b]] [[light.b|A]] [[HA/Entities/light.b#x]] [[light.ab]]"
    )


@pytest.mark.parametrize(
    ("old", "new"), [("Laptop", "Alex's Laptop"), ("Alex's Laptop", "Laptop")]
)
def test_rewrite_links_keeps_frontmatter_valid(
    vault: Vault, old: str, new: str
) -> None:
    """A quote in a name, old or new, survives in YAML and in the body."""
    vault.write_text(
        "Note.md",
        render_note({"devices": [f"[[Devices/{old}|x]]"], "n": 1}, f"[[{old}]]\n"),
    )
    assert vault.rewrite_links({f"Devices/{old}": f"Devices/{new}"}) == ["Note.md"]
    note = parse_note(vault.read_text("Note.md"))
    assert note.valid
    assert note.frontmatter == {"devices": [f"[[Devices/{new}|x]]"], "n": 1}
    assert note.body == f"[[{new}]]\n"


def test_rewrite_links_leaves_the_layout_alone(vault: Vault) -> None:
    """Frontmatter that can be edited in place keeps its comments."""
    vault.write_text("Note.md", "---\n# mine\nat: '[[Shed]]'\n---\nText\n")
    vault.rewrite_links({"Shed": "Barn"})
    assert vault.read_text("Note.md") == "---\n# mine\nat: '[[Barn]]'\n---\nText\n"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("- See [[Home Assistant/Areas/Bedroom|Bedroom]]", "See Bedroom"),
        ("Swap [[light.kitchen]] soon", "Swap light.kitchen soon"),
        ("## **Bold** and _it_ with [a link](https://x)", "Bold and it with a link"),
        ("- [ ] check [[Notes/Boiler#Service]]", "check Boiler"),
    ],
)
def test_plain_text(line: str, expected: str) -> None:
    """Snippets read like the rendered note, not its source."""
    assert plain_text(line) == expected


def test_listing_skips_files_that_vanish(tmp_path: Path) -> None:
    """A temporary file renamed away mid-listing is skipped, not an error."""
    vault = Vault(tmp_path)
    vault.ensure()
    vault.write_text("note.md", "x")
    (tmp_path / ".~gone.tmp").write_text("")
    real_scandir = os.scandir

    class Vanished:
        def __init__(self, entry: os.DirEntry) -> None:
            self._entry = entry
            self.name = entry.name
            self.path = entry.path

        def stat(self):
            if self.name == ".~gone.tmp":
                raise FileNotFoundError(self.path)
            return self._entry.stat()

        def is_dir(self):
            return self._entry.is_dir()

        def is_symlink(self):
            return self._entry.is_symlink()

        def is_junction(self):
            return self._entry.is_junction()

    @contextmanager
    def scandir(path):
        with real_scandir(path) as it:
            yield [Vanished(e) for e in it]

    with patch("custom_components.notes_vault.vault.os.scandir", scandir):
        assert [e.path for e in vault.list_dir()] == ["note.md"]


PNG = b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize(
    ("data", "suffix"),
    [
        (PNG, "png"),
        (b"\xff\xd8\xff\xe0", "jpg"),
        (b"GIF89a", "gif"),
        (b"RIFF0000WEBPVP8 ", "webp"),
        (b"\x00\x00\x00\x1cftypavif", "avif"),
        (b"<svg/>", None),
        (b"", None),
    ],
)
def test_add_image_goes_by_content(
    vault: Vault, data: bytes, suffix: str | None
) -> None:
    """The format comes from the bytes, not from what the file was called."""
    name = vault.add_image(data, "Fuse box (1).exe")
    if suffix is None:
        assert name is None
        assert not vault.exists(IMAGE_FOLDER)
    else:
        assert name.startswith("fuse-box-1-")
        assert name.endswith(f".{suffix}")
        assert vault.image_file(name).read_bytes() == data
        assert vault.add_image(data, "Fuse box (1)") == name


@pytest.mark.parametrize("name", ["", "日本.png", "../../x.png", "---.png", "a" * 300])
def test_image_names_are_safe(vault: Vault, name: str) -> None:
    """Whatever a file was called, the stored name is one the cleanup recognises."""
    stored = vault.add_image(PNG, name)
    assert is_image_name(stored)
    assert len(stored) < 60


def test_prune_unused(vault: Vault) -> None:
    """Pictures count as used from anywhere but the trash, and get their days."""
    used, loose, trashed = (
        vault.add_image(PNG + bytes([n]), f"{n}.png") for n in range(3)
    )
    vault.write_bytes(f"{IMAGE_FOLDER}/mine.png", PNG)
    for name in (used, loose, trashed):
        os.utime(vault.image_file(name), (500, 500))
    vault.write_text("Deep/Note.md", f"| a |\n|---|\n| ![[{used}\\|300]] |")
    vault.write_text("Old.md", f"![[{trashed}]]")
    vault.trash("Old.md")

    unused = vault.prune_unused({}, 100, now=1000)
    assert unused == {loose: 1000, trashed: 1000}
    # Used again: its days start over the next time.
    vault.write_text("New.md", f"![[{loose}]]")
    unused = vault.prune_unused(unused, 100, now=1099)
    assert unused == {trashed: 1000}
    vault.delete("New.md")
    unused = vault.prune_unused(unused, 100, now=1100)
    assert unused == {loose: 1100}
    left = {e.path.rsplit("/", 1)[-1] for e in vault.list_dir(IMAGE_FOLDER)}
    assert left == {used, loose, "mine.png"}
    assert [e.path for e in vault.list_dir(BIN_FOLDER)] == [f"{BIN_FOLDER}/{trashed}"]


def test_bin(vault: Vault) -> None:
    """What's in the bin stays there, works in a note, and goes back once used."""
    name = vault.add_image(PNG, "x.png")
    os.utime(vault.image_file(name), (500, 500))
    home, binned = (vault.root / f / name for f in (IMAGE_FOLDER, BIN_FOLDER))
    assert vault.prune_unused({name: 600}, 100, now=1000) == {}
    assert binned.exists() and not home.exists()
    assert vault.prune_unused({}, 100, now=10**9) == {}
    assert vault.image_file(name) == binned
    assert vault.stored()[0].binned == 1000

    # Used again: it can't be deleted any more, and the next look puts it back.
    vault.write_text("Note.md", f"![[{name}]]")
    assert vault.delete_binned([name]) == []
    assert vault.prune_unused({}, 100, now=2000) == {}
    assert home.exists() and not binned.exists()

    # Out of use again, and its days start over.
    vault.delete("Note.md")
    assert vault.prune_unused({}, 100, now=3000) == {name: 3000}
    assert vault.prune_unused({name: 3000}, 100, now=3100) == {}
    # Added again: the same picture, not a second one.
    assert vault.add_image(PNG, "x.png") == name
    assert home.exists() and not binned.exists()


def test_bin_only_takes_its_own(vault: Vault) -> None:
    """Names lead nowhere else, and only what's in the bin is deleted."""
    name = vault.add_image(PNG, "x.png")
    vault.write_text("Note.md", "text")
    vault.write_bytes(f"{BIN_FOLDER}/mine.png", PNG)
    for bad in (name, "../Note.md", "mine.png", "", "gone-0123456789.png"):
        assert vault.delete_binned([bad]) == []
        assert not vault.put_back(bad)
    assert vault.image_file(name).exists()
    assert vault.exists("Note.md") and vault.exists(f"{BIN_FOLDER}/mine.png")


def test_prune_unused_with_a_wrong_clock(vault: Vault) -> None:
    """A clock that's behind, then right again, doesn't use up a picture's days."""
    name = vault.add_image(PNG, "x.png")
    os.utime(vault.image_file(name), (5000, 5000))
    assert vault.prune_unused({}, 100, now=10) == {}
    assert vault.prune_unused({name: 6000}, 100, now=10) == {name: 6000}
    assert vault.prune_unused({name: 6000}, 100, now=6050) == {name: 6000}
    # Seen by a clock that was ahead: counted from now.
    assert vault.prune_unused({name: 9999}, 100, now=6050) == {name: 6050}


def test_prune_unused_is_quick_on_long_runs(vault: Vault) -> None:
    """A pasted dump must not hold everything up."""
    vault.add_image(PNG, "x.png")
    vault.write_text("Dump.md", "-" * 200_000 + "a" * 200_000)
    started = time.perf_counter()
    vault.prune_unused({}, 100)
    assert time.perf_counter() - started < 5


def test_prune_unused_keeps_all_when_a_note_is_unreadable(vault: Vault) -> None:
    """A failed read must not look like a note without pictures."""
    name = vault.add_image(PNG, "x.png")
    vault.write_text("Note.md", f"![[{name}]]")
    with patch.object(Vault, "read_text", side_effect=OSError), pytest.raises(OSError):
        vault.prune_unused({name: 0}, 1, now=1000)
    assert vault.image_file(name).exists()
