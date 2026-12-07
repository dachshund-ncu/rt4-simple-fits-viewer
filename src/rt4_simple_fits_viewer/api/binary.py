"""RT4B v1 packets with a JSON directory and aligned little-endian arrays."""

from bisect import bisect_right
from io import SEEK_CUR, SEEK_END, SEEK_SET
from itertools import accumulate
from json import dumps
from struct import pack

from .services import POLARIZATIONS


ARRAY_MEDIA_TYPE = "application/vnd.rt4.arrays"
AMPLITUDE = tuple(f"amplitude.{pol}" for pol in POLARIZATIONS)
RMS = tuple(f"rms.{pol}" for pol in POLARIZATIONS)
ARRAY_FIELDS = {
    "dynamic": ("velocity", "mjd", "amplitude", "color_rms"),
    "spectrum": ("velocity", *AMPLITUDE),
    "light": ("mjd", *AMPLITUDE, *RMS),
    "average": ("velocity", *AMPLITUDE, *RMS),
    "diagnostics": ("mjd", *RMS, "tsys"),
    "integrated": ("mjd", *AMPLITUDE, *RMS, "velocity_start", "velocity_end"),
}


class ArrayBody:
    """Seekable packet for WSGI's file wrapper. Copy only the chunk being read."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.ends = tuple(accumulate(map(len, chunks)))
        self.length = self.ends[-1]
        self.position = 0

    def tell(self):
        return self.position

    def seek(self, offset, whence=SEEK_SET):
        position = {SEEK_SET: 0, SEEK_CUR: self.position, SEEK_END: self.length}[whence] + offset
        if position < 0:
            raise ValueError("Negative seek position")
        self.position = position
        return position

    def read(self, size=-1):
        position = self.position
        if position >= self.length:
            return b""
        end = self.length if size < 0 else min(self.length, position + size)
        index = bisect_right(self.ends, position)
        parts = []
        while position < end:
            start = self.ends[index - 1] if index else 0
            stop = min(end, self.ends[index])
            parts.append(self.chunks[index][position - start:stop - start])
            position = stop
            index += 1
        self.position = end
        return b"".join(parts)

    def close(self):
        self.chunks.clear()
        self.position = self.length


def array_packet(dataset_id, revision, kind, data):
    """Pack operation-owned arrays without boxing or copying contiguous wire data."""
    chunks = []
    directory = []
    offset = 0
    for name in ARRAY_FIELDS[kind]:
        group, _, pol = name.partition(".")
        source = data[group].pop(pol) if pol else data.pop(group)
        if pol and not data[group]:
            del data[group]
        dtype = "<f4" if source.dtype.kind == "f" and source.dtype.itemsize == 4 else "<f8"
        array = source.astype(dtype, order="C", copy=False)
        padding = -offset % array.itemsize
        if padding:
            chunks.append(memoryview(bytes(padding)))
            offset += padding
        view = memoryview(array).cast("B")
        directory.append(dict(name=name, dtype=dtype, shape=list(array.shape), offset=offset))
        chunks.append(view)
        offset += view.nbytes

    metadata = dumps(dict(
        version=1, kind=kind, dataset_id=dataset_id, revision=revision,
        byte_order="little", layout="C", missing="nonfinite", arrays=directory, data=data,
    ), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    prefix = b"RT4B" + pack("<I", len(metadata)) + metadata
    prefix += bytes(-len(prefix) % 8)
    return ArrayBody([memoryview(prefix), *chunks])
