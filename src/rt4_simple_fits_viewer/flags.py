"""Desktop-compatible upload flag lists; entries are names, never paths."""

import re
from pathlib import PureWindowsPath

from .datasets import ViewerError

MAX_FLAG_BYTES = 1024 * 1024
FITS_NAME = re.compile(r"\.(fits|fit|fts|fz)(\.(gz|bz2))?$", re.IGNORECASE)


def basename(name):
    return PureWindowsPath(name).name


def exclusions(stream):
    raw = stream.read(MAX_FLAG_BYTES + 1)
    if len(raw) > MAX_FLAG_BYTES:
        raise ViewerError("flag_too_large", "Flag lists must be at most 1 MiB.", 413)
    try:
        lines = raw.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        raise ViewerError("invalid_flags", "Flag list must contain UTF-8 text.") from None
    names = set()
    for line in lines:
        line = line.removesuffix("\r")
        if any(ord(char) < 32 and char != "\t" for char in line):
            raise ViewerError("invalid_flags", "Flag list contains invalid control characters.")
        if line:
            names.add(line.rsplit("/", 1)[-1])
    return names


def filter_uploads(uploads, flag=None):
    fits = [file for file in uploads if FITS_NAME.search(basename(file.filename))]
    if flag is None:
        return fits, 0
    names = exclusions(flag.stream)
    remaining = [file for file in fits if basename(file.filename) not in names]
    if not remaining:
        raise ViewerError("all_excluded", "No FITS observations remain after exclusions.")
    return remaining, len(fits) - len(remaining)
