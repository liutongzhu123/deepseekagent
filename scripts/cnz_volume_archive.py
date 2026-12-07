#!/usr/bin/env python3
"""Compare a backed-up volume tar with a tar streamed from its restored volume.

Failure paths:
F1 an archive cannot be read or contains unsupported/duplicate members: fail closed.
F2 symlinks must be internal, have an existing file/directory target, and have
   no descendants; absolute, escaping, chained, and ancestor links fail closed.
F3 a restored volume has missing, extra, or changed file content: fail closed.
"""
from __future__ import annotations

import hashlib
import posixpath
import sys
import tarfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO


def _normalized_name(name: str) -> str:
    path = PurePosixPath(name)
    parts = [part for part in path.parts if part not in ("", ".")]
    if path.is_absolute() or ".." in parts:
        raise ValueError("unsafe path in volume archive")
    return "/".join(parts) or "."


def _validate_members(kinds: dict[str, str], links: dict[str, str]) -> None:
    """Allow only non-traversing internal symlinks with an archived file/dir target.

F1 absolute/escaping paths, duplicate entries, hardlinks, devices,
   non-directory root markers, and symlink ancestors fail closed. F2 symlinks
   must be relative, target an
    existing regular file/directory in this archive, and have no members below
    the link path; this prevents extraction from redirecting later members.
    """
    if "." in kinds and kinds["."] != "directory":
        raise ValueError("archive root marker is not a directory")

    for name in kinds:
        if name == ".":
            continue
        parts = name.split("/")
        for index in range(1, len(parts)):
            parent = "/".join(parts[:index])
            if parent in kinds and kinds[parent] != "directory":
                raise ValueError("non-directory archive ancestor")

    for name, target in links.items():
        target_path = PurePosixPath(target)
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
        if (
            not target
            or "\x00" in target
            or target_path.is_absolute()
            or resolved in ("", ".", "..")
            or resolved.startswith("../")
            or resolved.startswith("/")
            or resolved not in kinds
            or kinds[resolved] not in {"file", "directory"}
            or name.startswith(resolved + "/")
        ):
            raise ValueError("unsafe symlink in volume archive")


def _manifest(stream: BinaryIO, mode: str) -> dict[str, tuple[str, int, str]]:
    result: dict[str, tuple[str, int, str]] = {}
    kinds: dict[str, str] = {}
    links: dict[str, str] = {}
    with tarfile.open(fileobj=stream, mode=mode) as archive:
        for member in archive:
            name = _normalized_name(member.name)
            if member.isdir():
                kind, size, digest = "directory", 0, ""
            elif member.isfile():
                content = archive.extractfile(member)
                if content is None:
                    raise ValueError("volume archive member content is unavailable")
                hasher = hashlib.sha256()
                size = 0
                with content:
                    while chunk := content.read(1024 * 1024):
                        hasher.update(chunk)
                        size += len(chunk)
                if size != member.size:
                    raise ValueError("volume archive member size mismatch")
                kind, digest = "file", hasher.hexdigest()
            elif member.issym():
                link = member.linkname
                encoded = link.encode("utf-8")
                kind, size, digest = "symlink", len(encoded), hashlib.sha256(encoded).hexdigest()
                links[name] = link
            else:
                raise ValueError("unsupported member in volume archive")
            if name in result:
                raise ValueError("duplicate path in volume archive")
            result[name] = (kind, size, digest)
            kinds[name] = kind
    _validate_members(kinds, links)
    return result


def validate_archive(path: str) -> int:
    """Check extraction topology and return expanded bytes without exposing names."""
    kinds: dict[str, str] = {}
    links: dict[str, str] = {}
    expanded = 0
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            name = _normalized_name(member.name)
            if member.isdir():
                kind = "directory"
            elif member.isfile():
                kind = "file"
                expanded += member.size
            elif member.issym():
                kind = "symlink"
                links[name] = member.linkname
            else:
                raise ValueError("unsupported member in volume archive")
            if name in kinds:
                raise ValueError("duplicate path in volume archive")
            kinds[name] = kind
    _validate_members(kinds, links)
    return expanded


def expanded_archive_bytes(root: str) -> int:
    """Validate all required archives and sum their expanded sizes with Python ints."""
    directory = Path(root)
    total = 0
    for name in ("files.tar.gz", "docreader-tmp.tar.gz", "redis-volume.tar.gz", "ollama-data.tar.gz"):
        path = directory / name
        if not path.exists():
            if name == "ollama-data.tar.gz":
                continue
            raise ValueError("required volume archive is missing")
        total += validate_archive(str(path))
    return total


def verify(source_path: str, restored_stream: BinaryIO) -> int:
    try:
        with open(source_path, "rb") as source:
            expected = _manifest(source, "r:gz")
        actual = _manifest(restored_stream, "r|gz")
    except (EOFError, OSError, tarfile.TarError, ValueError) as exc:
        print(f"CNZ_VOLUME_CONTENTS_INVALID: {exc}", file=sys.stderr)
        return 1
    if expected != actual:
        missing = len(expected.keys() - actual.keys())
        extra = len(actual.keys() - expected.keys())
        changed = sum(expected[key] != actual[key] for key in expected.keys() & actual.keys())
        print(f"CNZ_VOLUME_CONTENTS_MISMATCH missing={missing} extra={extra} changed={changed}", file=sys.stderr)
        return 1
    print(f"CNZ_VOLUME_CONTENTS_OK entries={len(expected)}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--validate-all":
        try:
            print(expanded_archive_bytes(sys.argv[2]))
        except (EOFError, OSError, tarfile.TarError, ValueError):
            print("CNZ_VOLUME_ARCHIVE_INVALID", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(0)
    if len(sys.argv) == 3 and sys.argv[1] == "--validate":
        try:
            print(validate_archive(sys.argv[2]))
        except (EOFError, OSError, tarfile.TarError, ValueError):
            print("CNZ_VOLUME_ARCHIVE_INVALID", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(0)
    if len(sys.argv) != 2:
        print("usage: cnz_volume_archive.py [--validate|--validate-all] PATH", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(verify(sys.argv[1], sys.stdin.buffer))
