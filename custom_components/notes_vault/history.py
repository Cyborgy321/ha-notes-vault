"""A local Git log of every change to the notes.

The repository is kept outside the vault, in `.storage`. In it, a sync client or an
action that writes files could reach it, and it would clash with a repository of the
user's own. Nothing is ever pushed anywhere. Imports nothing from Home Assistant;
everything here blocks, so call it through the executor.
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

#: Text is logged. Pictures and attached files aren't: a log keeps every version, and
#: the files can be up to 1 GB each. Later lines win.
_EXCLUDE = """\
*
!*/
!*.md
!*.base
!*.canvas
!*.txt
.trash/
.images/
.files/
.unused/
.obsidian/
"""

_CONFIG = {
    "user.name": "Notes Vault",
    "user.email": "notes-vault@localhost",
    "core.hooksPath": os.devnull,
    "core.autocrlf": "false",
    "core.fileMode": "false",
    "commit.gpgSign": "false",
    # Tidying up in the background could outlive Home Assistant.
    "gc.autoDetach": "false",
    "maintenance.autoDetach": "false",
}

_VERBS = {"A": "Add", "D": "Delete", "R": "Rename"}

#: A lock this old, in seconds, was left by a Git that didn't get to finish.
_STALE_LOCK = 600
_TIMEOUT = 600
_MAX_LISTED = 200
#: How far back the versions of one note go.
_MAX_VERSIONS = 200


class HistoryError(Exception):
    """Git could not record the changes."""


class GitMissingError(HistoryError):
    """There is no Git here."""


def _describe(changes: list[tuple[str, ...]]) -> str:
    """Return the message for a set of changes, each a status and its paths."""
    lines = [
        f"{_VERBS.get(status[0], 'Change')} {' to '.join(paths)}"
        for status, *paths in changes
    ]
    if len(lines) == 1:
        return lines[0]
    verbs = {line.split(" ", 1)[0] for line in lines}
    verb = verbs.pop() if len(verbs) == 1 else "Change"
    more = len(lines) - _MAX_LISTED
    listed = "\n".join(lines[:_MAX_LISTED]) + (f"\nand {more} more" if more > 0 else "")
    return f"{verb} {len(lines)} files\n\n{listed}"


@dataclass(slots=True)
class Version:
    """A file as it was at one entry in the log."""

    id: str
    time: str
    data: bytes


class History:
    """The log of one vault."""

    def __init__(self, git_dir: Path) -> None:
        """Set up the log. Nothing is created until something is recorded."""
        self.git_dir = git_dir

    def _git(self, root: Path, *args: str, text: str = "", when: str = "") -> bytes:
        # Neither the user's settings nor another repository's have a say in this one.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env |= {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
        }
        if when:
            env |= {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        config = [part for k, v in _CONFIG.items() for part in ("-c", f"{k}={v}")]
        command = [
            "git",
            f"--git-dir={self.git_dir}",
            f"--work-tree={root}",
            *config,
            *args,
        ]
        try:
            done = subprocess.run(
                command,
                cwd=root,
                env=env,
                input=text.encode(errors="surrogateescape"),
                capture_output=True,
                timeout=_TIMEOUT,
                check=False,
            )
        except FileNotFoundError as err:
            raise GitMissingError("Git is not installed") from err
        except (OSError, subprocess.TimeoutExpired) as err:
            raise HistoryError(str(err)) from err
        if done.returncode:
            raise HistoryError(done.stderr.decode(errors="replace").strip())
        return done.stdout

    def _prepare(self, root: Path) -> None:
        """Create the repository, or clear what a power cut left behind."""
        if not (self.git_dir / "HEAD").is_file():
            self.git_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._git(root, "init", "--quiet", "--initial-branch=main", "--template=")
        info = self.git_dir / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text(_EXCLUDE, encoding="utf-8")
        for name in ("index.lock", "HEAD.lock", "refs/heads/main.lock"):
            lock = self.git_dir / name
            try:
                if time.time() - lock.stat().st_mtime > _STALE_LOCK:
                    lock.unlink()
            except FileNotFoundError:
                continue

    def record(self, root: Path, when: str = "") -> str | None:
        """Record what changed in the vault since the last time.

        `when` is the time to log it under, in ISO format. Returns the message, or
        None if nothing changed.
        """
        if not root.is_dir():
            # On a disk that's away, say. That isn't every note being deleted.
            raise HistoryError(f"{root} is not there")
        try:
            self._prepare(root)
        except OSError as err:
            raise HistoryError(str(err)) from err
        self._git(root, "add", "--all")
        out = self._git(
            root, "diff", "--cached", "--name-status", "-z", "--find-renames"
        )
        parts = iter(out.decode(errors="replace").split("\0"))
        changes = [
            (status, *(next(parts) for _ in range(2 if status[0] in "RC" else 1)))
            for status in parts
            if status
        ]
        if not changes:
            return None
        message = _describe(changes)
        self._git(
            root,
            *("commit", "--quiet", "--no-verify", "--cleanup=verbatim", "--file=-"),
            text=message + "\n",
            when=when,
        )
        return message

    def versions(self, root: Path, path: str) -> list[Version]:
        """Return the versions of a file, the newest first, renames followed."""
        if (
            not (self.git_dir / "refs" / "heads" / "main").is_file()
            and not (self.git_dir / "packed-refs").is_file()
        ):
            return []
        out = self._git(
            root,
            *("--literal-pathspecs", "log", "--follow", f"-{_MAX_VERSIONS}"),
            *("--format=%x01%H%x00%aI", "--name-status", "-z", "--", path),
        )
        found = []
        for entry in out.decode(errors="surrogateescape").split("\1")[1:]:
            commit, when, *rest = (part.strip("\n") for part in entry.split("\0"))
            status, *paths = [part for part in rest if part]
            if status != "D":
                found.append((commit, when, paths[-1]))
        if not found:
            return []
        wanted = "".join(f"{commit}:{name}\n" for commit, _, name in found)
        blobs = self._git(root, "cat-file", "--batch", text=wanted)
        versions = []
        at = 0
        for commit, when, _ in found:
            end = blobs.index(b"\n", at)
            size = int(blobs[at:end].rsplit(b" ", 1)[1])
            versions.append(Version(commit, when, blobs[end + 1 : end + 1 + size]))
            at = end + size + 2
        return versions
