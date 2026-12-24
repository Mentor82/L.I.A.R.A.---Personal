"""Session directory permissions, relative paths and disk usage."""

import os
from pathlib import Path
from typing import Optional


def ensure_session_venv_dir(session_dir: Path, py_ver: Optional[str] = None) -> Path:
    """
    Pre-creates (if missing) and world-writes SESSION_DIR/.venv (and .venv_<py_ver>),
    mirroring why workspace_dir itself gets chmod 0o777 elsewhere.
    """
    venv_name = f".venv_{py_ver}" if py_ver else ".venv"
    venv_dir = session_dir / venv_name
    venv_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(venv_dir, 0o777)
    except OSError:
        pass
    if py_ver:
        default_venv = session_dir / ".venv"
        default_venv.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(default_venv, 0o777)
        except OSError:
            pass
    return venv_dir


def ensure_session_metadata_dir(session_dir: Path) -> Path:
    """
    Sibling of workspace/ (like .venv/ and .runs/) holding LIARA's own
    control-plane state - the manifest, pending proposals, and the
    workspace_lock advisory-lock file (issue #6). Before this, those three
    files lived INSIDE workspace_dir, which run_sandboxed.sh chmods 0o777
    recursively after every run - a sandboxed script could read/overwrite/
    delete LIARA's own trusted state through nothing more than a plain file
    write. Deliberately 0o700 (owner/backend only), NOT 0o777 like
    workspace_dir/.venv: liara-runner is a wholly separate OS user with no
    shared group set up anywhere on this server, so 0o700 denies it read,
    write, AND traversal here - there's no legitimate reason for the sandbox
    to ever touch this directory at all, unlike workspace_dir/.venv where
    both the backend and the runner are supposed to write.
    """
    metadata_dir = session_dir / "metadata"
    metadata_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(metadata_dir, 0o700)
    except OSError:
        pass
    return metadata_dir


def _validate_filename(filename: str) -> Optional[str]:
    """
    Validates a `/`-separated relative workspace path (may address a file
    nested in subfolders, e.g. `utils/helper.py`) - rejects an empty string,
    backslashes, a leading `/` (absolute path), and any `.`/`..`/empty
    segment (so no `..` traversal and no accidental `//`). A single segment
    with no `/` at all validates exactly as before subfolders existed.
    Returns None if invalid, otherwise the path unchanged.
    """
    if not filename or "\\" in filename or filename.startswith("/"):
        return None
    segments = filename.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        return None
    return filename


def _ensure_writable_by_runner(path: Path, up_to: Path) -> None:
    """
    Chmods `path` and every directory between it and `up_to` (inclusive) to
    0o777. The sandboxed code-runner (code_sandbox.py) executes as a
    different, unprivileged OS user (`liara-runner`) that needs write access
    to any folder it might write into - not just the workspace root, which
    already gets this treatment before every run. A folder created here (by
    the backend's own user, via the UI) needs the same treatment up front,
    otherwise a script writing into a user-created subfolder would fail with
    a permission error the backend can't fix after the fact (chmod requires
    being the file's owner). Best-effort - never blocks the actual create.
    """
    current = path
    while True:
        try:
            os.chmod(current, 0o777)
        except OSError:
            pass
        if current == up_to or current.parent == current:
            break
        current = current.parent


def workspace_total_size(workspace: Path) -> int:
    total = 0
    if workspace.exists():
        for entry in workspace.rglob("*"):
            if entry.is_file() and not entry.is_symlink():
                total += entry.stat().st_size
    return total
