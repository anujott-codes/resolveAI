import os
import subprocess
from base64 import b64encode
from collections.abc import Iterator
from pathlib import Path

from app.core.config import Settings
from app.ingestion.filtering import decode_source, eligible


class IndexFailure(Exception):
    """Only pass messages safe for the project owner."""


def git(root: Path, *args: str, token: str | None = None) -> bytes:
    env = {
        "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https", "GIT_LITERAL_PATHSPECS": "1",
    }
    if token:
        auth = b64encode(f"x-access-token:{token}".encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraHeader",
                   GIT_CONFIG_VALUE_0=f"Authorization: Basic {auth}")
    try:
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "http.followRedirects=false", *args],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise IndexFailure("Git operation failed. Check repository access and retry.") from None


def clone(root: Path, slug: str, token: str, sha: str) -> None:
    root.mkdir(parents=True, mode=0o700)
    git(root, "clone", "--bare", "--depth=1", "--no-tags", "--single-branch", "--template=",
        f"https://github.com/{slug}.git", ".", token=token)
    if git(root, "rev-parse", "HEAD").decode().strip() != sha:
        raise IndexFailure("Repository HEAD changed during indexing. Refresh and retry.")


def tree(root: Path, sha: str, settings: Settings, path: str | None = None) -> Iterator[tuple[str, str]]:
    if path is not None and not eligible(path):
        return
    entries = git(root, "ls-tree", "-rzl", sha, "--", *([path] if path else []))
    total = 0
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        info, raw = entry.split(b"\t", 1)
        mode, _, oid, size = info.split()
        if mode not in (b"100644", b"100755"):
            continue
        total += int(size)
        if total > settings.max_repository_bytes:
            raise IndexFailure("Repository exceeds the configured size limit.")
        name = raw.decode(errors="surrogateescape")
        if not eligible(name) or int(size) > settings.max_file_size_bytes or (path and name != path):
            continue
        yield name, oid.decode()


def files(root: Path, sha: str, settings: Settings, path: str | None = None) -> Iterator[tuple[str, str]]:
    for name, oid in tree(root, sha, settings, path):
        source = decode_source(git(root, "cat-file", "blob", oid))
        if source and source.strip():
            yield name, source
