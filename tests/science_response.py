"""Decode the viewer's scientific packets in application tests and tools."""

import json
from struct import unpack_from

import numpy as np

from rt4_simple_fits_viewer.api.binary import ARRAY_MEDIA_TYPE


def decode(response):
    assert response.status_code == 200 and response.mimetype == ARRAY_MEDIA_TYPE
    payload = response.data
    assert payload[:4] == b"RT4B" and response.content_length == len(payload)
    header_end = 8 + unpack_from("<I", payload, 4)[0]
    data_start = (header_end + 7) // 8 * 8
    header = json.loads(payload[8:header_end])
    assert (header["version"], header["byte_order"], header["layout"], header["missing"]) == (
        1, "little", "C", "nonfinite",
    )
    data = header["data"]
    cursor = 0
    for array in header["arrays"]:
        dtype = np.dtype(array["dtype"])
        width = dtype.itemsize
        cursor = (cursor + width - 1) // width * width
        assert cursor == array["offset"]
        size = int(np.prod(array["shape"]))
        result = np.frombuffer(payload, dtype, size, data_start + cursor).reshape(array["shape"])
        cursor += size * width
        field, _, pol = array["name"].partition(".")
        if pol:
            data.setdefault(field, {})[pol] = result
        else:
            data[field] = result
    assert data_start + cursor == len(payload)
    return header


def read_science(client, url, **options):
    with client.get(url, **options) as response:
        packet = decode(response)
    def as_lists(value):
        if isinstance(value, np.ndarray):
            return value.tolist()
        if isinstance(value, dict):
            return {key: as_lists(item) for key, item in value.items()}
        return value

    return dict(as_lists(packet["data"]), dataset_id=packet["dataset_id"], revision=packet["revision"])
