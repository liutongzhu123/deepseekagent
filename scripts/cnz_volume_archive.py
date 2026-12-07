#!/usr/bin/env python3
"""Compare a backed-up volume tar with a tar streamed from its restored volume.

Failure paths:
F1 an archive cannot be read or contains absolute/escaping paths, duplicates,
   non-directory path ancestors, hard links, or special files: fail closed.
F2 a symlink is absolute, escapes the archive root, is dangling, targets another
   symlink, or has an archive member beneath it: fail closed.
F3 a restored volume has missing, extra, changed file content, or a changed
   symlink target: fail closed.
"""
from __future__ import annotations

import hashlib
import posixpath
import sys
import tarfile
from pathlib import PurePosixPath
from typing import BinaryIO


def _normalized_name(name: str) -> str:
    path = PurePosixPath(name)
    parts = [part for part in path.parts if part not in ("", ".")]
    if path.is_absolute() or ".." in parts:
        raise ValueError("unsafe path in volume archive")
    return "/".join(parts) or "."


def _safe_link_target(name: str, linkname: str) -> str:
    if not linkname or "\x00" in linkname or PurePosixPath(linkname).is_absolute():
        raise ValueError("unsafe symlink target in volume archive")
    parent = posixpath.dirname(name) or "."
    target = posixpath.normpath(posixpath.join(parent, linkname))
    if target == ".." or target.startswith("../") or target.startswith("/"):
        raise ValueError("symlink target escapes volume archive")
    return _normalized_name(target)


def _archive_entries(
    stream: BinaryIO, mode: str, *, hash_files: bool
) -> tuple[dict[str, tuple[str, int, str]], int]:
    result: dict[str, tuple[str, int, str]] = {}
    symlinks: dict[str, str] = {}
    expanded_bytes = 0
    with tarfile.open(fileobj=stream, mode=mode) as archive:
        for member in archive:
            name = _normalized_name(member.name)
            if member.isdir():
                kind, size, digest = "directory", 0, ""
            elif member.isfile():
                if member.size < 0:
                    raise ValueError("negative file size in volume archive")
                expanded_bytes += member.size
                if hash_files:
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
                    digest = hasher.hexdigest()
                else:
                    size, digest = member.size, ""
                kind = "file"
            elif member.issym():
                target = _safe_link_target(name, member.linkname)
                symlinks[name] = target
                kind, size = "symlink", 0
                digest = member.linkname
            else:
                raise ValueError("unsupported member in volume archive")
            if name in result:
                raise ValueError("duplicate path in volume archive")
            result[name] = (kind, size, digest)
    for name, (kind, _size, _digest) in result.items():
        parts = name.split("/")
        for index in range(1, len(parts)):
            ancestor = "/".join(parts[:index])
            if ancestor in symlinks:
                raise ValueError("volume archive member is nested under a symlink")
            ancestor_entry = result.get(ancestor)
            if ancestor_entry is not None and ancestor_entry[0] != "directory":
                raise ValueError("volume archive member is nested under a non-directory")
        if kind == "symlink":
            target = symlinks[name]
            target_entry = result.get(target)
            if target_entry is None or target_entry[0] not in {"file", "directory"}:
                raise ValueError("symlink target is missing or is another symlink")
    return result, expanded_bytes


def validate_archive(path: str) -> int:
    with open(path, "rb") as source:
        _manifest, expanded_bytes = _archive_entries(source, "r:gz", hash_files=False)
    return expanded_bytes


def _manifest(stream: BinaryIO, mode: str) -> dict[str, tuple[str, int, str]]:
    manifest, _expanded_bytes = _archive_entries(stream, mode, hash_files=True)
    return manifest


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
    if len(sys.argv) == 3 and sys.argv[1] == "--validate":
        try:
            print(validate_archive(sys.argv[2]))
        except (EOFError, OSError, tarfile.TarError, ValueError) as exc:
            print(f"CNZ_VOLUME_ARCHIVE_INVALID: {exc}", file=sys.stderr)
            raise SystemExit(1)
    elif len(sys.argv) == 2:
        raise SystemExit(verify(sys.argv[1], sys.stdin.buffer))
    else:
        print("usage: cnz_volume_archive.py [--validate BACKUP_ARCHIVE]", file=sys.stderr)
        raise SystemExit(2)
