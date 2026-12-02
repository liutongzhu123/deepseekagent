#!/usr/bin/env python3
"""Compare a backed-up volume tar with a tar streamed from its restored volume.

Failure paths:
F1 an archive cannot be read or contains unsupported/duplicate members: fail closed.
F2 a restored volume has missing, extra, or changed file content: fail closed.
"""
from __future__ import annotations

import hashlib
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


def _manifest(stream: BinaryIO, mode: str) -> dict[str, tuple[str, int, str]]:
    result: dict[str, tuple[str, int, str]] = {}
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
            else:
                raise ValueError("unsupported member in volume archive")
            if name in result:
                raise ValueError("duplicate path in volume archive")
            result[name] = (kind, size, digest)
    return result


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
    if len(sys.argv) != 2:
        print("usage: cnz_volume_archive.py BACKUP_ARCHIVE", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(verify(sys.argv[1], sys.stdin.buffer))
