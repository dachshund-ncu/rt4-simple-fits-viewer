"""Bound the Flask multipart stage after the server hands off the request."""

from io import SEEK_CUR, SEEK_END, SEEK_SET
from tempfile import TemporaryFile

from flask import Request

READ_BLOCK = 64 * 1024


class UploadSpool:
    """One temporary descriptor for all file parts, even for long monitoring series."""

    def __init__(self, stream, reservation, length):
        self.input = stream
        self.reservation = reservation
        self.budget = length or READ_BLOCK
        self.received = 0
        self.file = TemporaryFile(mode="w+b")
        self.offset = 0

    def read(self, size):
        result = self.input.read(size)
        self.received += len(result)
        if self.received > self.budget:
            budget = self.received + 1024 ** 2
            self.reservation.resize(memory=2 * budget + 4 * READ_BLOCK, temp=budget)
            self.budget = budget
        return result

    def part(self):
        return UploadPart(self)


class UploadPart:
    def __init__(self, spool):
        self.spool = spool
        self.start = spool.offset
        self.length = self.position = 0

    def write(self, data):
        file = self.spool.file
        file.seek(self.start + self.position)
        count = file.write(data)
        self.position += count
        self.length = max(self.length, self.position)
        self.spool.offset = max(self.spool.offset, self.start + self.length)
        return count

    def read(self, size=-1):
        remaining = max(0, self.length - self.position)
        file = self.spool.file
        file.seek(self.start + self.position)
        result = file.read(remaining if size < 0 else min(remaining, size))
        self.position += len(result)
        return result

    def seek(self, offset, whence=SEEK_SET):
        start = {SEEK_SET: 0, SEEK_CUR: self.position, SEEK_END: self.length}[whence]
        self.position = start + offset
        return self.position

    def close(self):
        # The request scope owns the shared file.
        pass


class ViewerRequest(Request):
    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None):
        spool = self.environ.get("rt4.upload_spool")
        if spool is None:
            return super()._get_file_stream(total_content_length, content_type, filename, content_length)
        return spool.part()
