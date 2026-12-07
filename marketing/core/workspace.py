"""A client's folder: what an agent sees as "/"."""

import contextlib
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from deepagents import FilesystemPermission
from deepagents.backends import FilesystemBackend
from deepagents.backends.filesystem import _raise_if_symlink_loop
from deepagents.backends.protocol import (
    PERMISSION_DENIED,
    DeleteResult,
    EditResult,
    FileUploadResponse,
    WriteResult,
)

from marketing.core import settings

CLIENT_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
# Windows device names: a folder with one of these names cannot be used there.
RESERVED_NAMES = {"con", "nul", "aux", "prn",
                  *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
MAX_BRAND_CHARS = 20_000  # brand.md is copied into three prompts
# deepagents writes its own offloads here (middleware/filesystem.py,
# middleware/summarization.py), straight to the backend.
OFFLOAD_FOLDERS = ("large_tool_results", "conversation_history")
LONG_PATH_PREFIX = "\\\\?\\"  # Windows' \\?\ prefix, e.g. \\?\C:\clients\acme


class RunLocked(RuntimeError):
    """The same agent is already running for this client."""


def _lock_file(handle) -> None:
    """Take a non-blocking exclusive lock on byte 0 of `handle`; OSError if taken."""
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(handle) -> None:
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class Workspace:
    """The folder of one client. Agents never see another client's folder."""

    def __init__(self, client: str, clients_dir: Path | None = None):
        # A strict name means it can never be a path ("../x", "a/b", "C:\x").
        if not CLIENT_NAME_RE.fullmatch(client or "") or client in RESERVED_NAMES:
            raise ValueError(
                f"Invalid client name {client!r}: use lowercase letters, digits, "
                "'-' and '_', starting with a letter or digit (not a Windows device name)."
            )
        self.client = client
        self.root = Path(clients_dir or settings.CLIENTS_DIR) / client
        # Browser downloads go inside root so the agent's file tools can reach
        # them (the agent sees this folder as /downloads/).
        self.downloads = self.root / "downloads"

    def ensure(self) -> None:
        """Create the client folder and its downloads folder."""
        self.downloads.mkdir(parents=True, exist_ok=True)

    @property
    def browser_profile(self) -> Path:
        """This client's Chrome profile folder, outside root (it holds cookies)."""
        if settings.BROWSER_PROFILE == "shared":
            return settings.PROFILE_DIR
        return settings.CLIENT_PROFILES_DIR / self.client

    @contextlib.contextmanager
    def run_lock(self, agent_name: str):
        """Hold the lock for running `agent_name` on this client; RunLocked if taken.

        Two runs of one agent for one client would write the same report files
        (and launch the same Chrome profile). The OS lock is released when the
        process ends, even after a crash, so a stale lock file never blocks.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        # A dot-name: the agents' write rules refuse it, so they cannot touch it.
        handle = open(self.root / f".run-{agent_name}.lock", "a+")  # noqa: SIM115
        try:
            try:
                _lock_file(handle)
            except OSError:
                raise RunLocked(f"{agent_name} is already running for client "
                                f"{self.client!r}. Wait for it to finish.") from None
            try:
                yield
            finally:
                _unlock_file(handle)
        finally:
            handle.close()

    def archive(self, folder: str) -> Path | None:
        """Move root/<folder> to root/archive/<timestamp>/<folder>; return the new path.

        Researchers read existing reports in /research/ to avoid repeating work,
        so leftovers from another topic would mislead them. Returns None if the
        folder is missing or empty.
        """
        source = self.root / folder
        if not (source.exists() and any(source.iterdir())):
            return None
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        target = self.root / "archive" / stamp / folder
        n = 1
        while target.exists():  # two archives in the same second: never nest them
            n += 1
            target = self.root / "archive" / f"{stamp}-{n}" / folder
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        return target

    def brand_text(self) -> str:
        """The client's brand profile (root/brand.md), or "" if there is none."""
        return read_brand(self.root)


def read_brand(root) -> str:
    """Content of <root>/brand.md, or "" if the client has no brand profile.

    Any encoding is read (bad bytes become U+FFFD) and a BOM is dropped; text
    over MAX_BRAND_CHARS is cut with a note.
    """
    path = Path(root) / "brand.md"
    if not path.is_file():  # missing, or e.g. a folder named brand.md
        return ""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if len(text) > MAX_BRAND_CHARS:
        text = (text[:MAX_BRAND_CHARS] + f"\n\n[brand.md was cut here: only its first "
                f"{MAX_BRAND_CHARS} characters are used.]")
    return text


def write_only_to(*folders: str) -> list[FilesystemPermission]:
    """deepagents permissions: read anything, write only under the given folders.

    Rules are checked in order and the first match wins, so the allow rule must
    come before the catch-all deny. The globs do not match dot-names
    ("/.x.md", "/research/.n.md"), so file_access() adds a backend that
    refuses those too.
    """
    allowed = [f"/{f.strip('/')}/**" for f in folders]
    return [
        FilesystemPermission(operations=["write"], paths=allowed),
        FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"),
    ]


def _without_long_prefix(path: Path) -> Path:
    """`path` without a drive-letter long-path prefix (\\\\?\\C:\\... -> C:\\...)."""
    text = str(path)
    if text.startswith(LONG_PATH_PREFIX) and text[5:7] == ":\\":
        return Path(text[len(LONG_PATH_PREFIX):])
    return path


class WriteOnlyBackend(FilesystemBackend):
    """A FilesystemBackend (virtual mode) that writes only inside the given top-level folders.

    write, edit, delete and upload_files are refused for any other path, at any
    depth and with dot-names included; reads are not touched. deepagents' own
    offload folders stay writable for names without a leading dot (its names
    are uuids and tool-call ids, which have none); the permission rules deny
    the model every other path there. The async methods of this deepagents
    version delegate to these sync ones (backends/protocol.py: awrite, aedit,
    adelete, aupload_files use asyncio.to_thread).
    """

    def __init__(self, root, folders):
        super().__init__(root_dir=root, virtual_mode=True)
        self.cwd = _without_long_prefix(self.cwd)
        self.folders = tuple(f.strip("/") for f in folders)

    def _resolve_path(self, key: str) -> Path:
        """As FilesystemBackend's, but never with a drive-letter long-path prefix.

        ntpath.realpath() keeps the prefix when a folder on the path is created
        between its two _getfinalpathname() calls (e.g. by a parallel
        write_file: the winerror changes from 3 to 2). The parent then calls
        the path "outside root" (ValueError), and _real_path(), which the
        permission layer uses, would fail the same way. Every result here is
        unprefixed, so _real_path() (relative to the unprefixed cwd) is too.
        """
        try:
            resolved = super()._resolve_path(key)
        except ValueError:
            vpath = key if key.startswith("/") else "/" + key
            if ".." in vpath or vpath.startswith("~"):
                raise
            resolved = (self.cwd / vpath.lstrip("/")).resolve()
        resolved = _without_long_prefix(resolved)
        resolved.relative_to(self.cwd)  # still a ValueError if really outside root
        _raise_if_symlink_loop(resolved)
        return resolved

    def _refusal(self, path: str) -> str | None:
        """None if `path` may be written, else an error message."""
        try:
            # The path after symlinks, relative to root, e.g. "/content/a.md".
            parts = self._real_path(path).strip("/").split("/")
        except (ValueError, OSError, RuntimeError) as exc:
            return f"Error: cannot resolve {path}: {exc}"
        inside = len(parts) > 1  # a path in the folder, not the folder itself
        # The real path has the on-disk case ("/Content/a.md" for a hand-made
        # Content/). normcase folds case on Windows only, where it is the same folder.
        top = os.path.normcase(parts[0])
        if inside and top in {os.path.normcase(f) for f in self.folders}:
            return None
        if (inside and top in {os.path.normcase(f) for f in OFFLOAD_FOLDERS}
                and not any(p.startswith(".") for p in parts)):
            return None
        allowed = ", ".join(f"/{f}/" for f in self.folders)
        return f"Error: permission denied for write on {path} (writable: {allowed})"

    def write(self, file_path, content):
        if error := self._refusal(file_path):
            return WriteResult(error=error)
        return super().write(file_path, content)

    def edit(self, file_path, old_string, new_string, replace_all=False):
        if error := self._refusal(file_path):
            return EditResult(error=error)
        return super().edit(file_path, old_string, new_string, replace_all=replace_all)

    def delete(self, file_path):
        if error := self._refusal(file_path):
            return DeleteResult(error=error)
        return super().delete(file_path)

    def upload_files(self, files):
        refused = {path for path, _ in files if self._refusal(path)}
        done = iter(super().upload_files([f for f in files if f[0] not in refused]))
        return [FileUploadResponse(path=path, error=PERMISSION_DENIED) if path in refused
                else next(done) for path, _ in files]


def file_access(root, *folders: str, subfolders: tuple[str, ...] = ()) -> dict:
    """create_deep_agent arguments: files under `root`, writable only in `folders`.

    Use as create_deep_agent(..., **file_access(root, "content")). Subagents
    share the backend and inherit the permissions. The folders (and
    `subfolders`, paths relative to root) are created now: parallel writes
    into a folder that does not exist yet race on Windows (see
    WriteOnlyBackend._resolve_path).
    """
    for folder in (*folders, *subfolders):
        (Path(root) / folder.strip("/")).mkdir(parents=True, exist_ok=True)
    return {"backend": WriteOnlyBackend(root, folders), "permissions": write_only_to(*folders)}
