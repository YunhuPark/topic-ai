"""Bound ZIP-based document expansion before third-party parsers. No extraction."""
import io
import struct
import zipfile
import zlib

MAX_ARCHIVE_BYTES = 20_000_000
MAX_ARCHIVE_MEMBERS = 512
MAX_CENTRAL_BYTES = 2 * 1024 * 1024
MAX_MEMBER_BYTES = 16 * 1024 * 1024
MAX_EXPANDED_BYTES = 64 * 1024 * 1024


class DocumentArchiveError(ValueError):
    """Unsupported, corrupt, or over-budget archive; never includes document text."""


def validate_document_archive(data: bytes | io.BytesIO) -> io.BytesIO:
    buf = io.BytesIO(data) if isinstance(data, bytes) else data
    try:
        buf.seek(0, 2)
        size = buf.tell()
        if size > MAX_ARCHIVE_BYTES:
            raise DocumentArchiveError("Document archive exceeds its byte budget.")
        # Bound metadata allocation before ZipFile constructs all ZipInfo objects.
        buf.seek(max(0, size - 65557))
        tail = buf.read(65557)
        # Match stdlib's last-signature selection. Falling back to an earlier
        # record would validate different limits from the parser's own record.
        end = tail.rfind(b"PK\x05\x06")
        if end < 0 or len(tail) - end < 22:
            raise DocumentArchiveError("Invalid document archive.")
        absolute_end = size - len(tail) + end
        if absolute_end >= 20:
            # A maximum-length comment puts this locator outside our tail buffer.
            buf.seek(absolute_end - 20)
            if buf.read(4) == b"PK\x06\x07":
                raise DocumentArchiveError("ZIP64 document metadata is not supported.")
        _, disk, cd_disk, disk_count, count, cd_size, cd_offset, comment = struct.unpack_from("<4s4H2LH", tail, end)
        if end + 22 + comment != len(tail) or disk or cd_disk or disk_count != count:
            raise DocumentArchiveError("Unsupported document archive layout.")
        if count > MAX_ARCHIVE_MEMBERS or cd_size > MAX_CENTRAL_BYTES or cd_offset + cd_size > absolute_end:
            raise DocumentArchiveError("Document archive metadata exceeds its budget.")
        buf.seek(0)
        with zipfile.ZipFile(buf) as archive:
            members = archive.infolist()
            if len(members) != count or len(members) > MAX_ARCHIVE_MEMBERS:
                raise DocumentArchiveError("Document archive member budget exceeded.")
            total = 0
            names = set()
            for member in members:
                if member.filename in names or member.flag_bits & 1 or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise DocumentArchiveError("Unsupported document archive member.")
                names.add(member.filename)
                total += member.file_size
                if member.file_size > MAX_MEMBER_BYTES or total > MAX_EXPANDED_BYTES:
                    raise DocumentArchiveError("Document archive expansion budget exceeded.")
            actual_total = 0
            for member in members:
                actual_member = 0
                with archive.open(member) as stream:
                    while chunk := stream.read(64 * 1024):
                        actual_member += len(chunk)
                        actual_total += len(chunk)
                        if actual_member > MAX_MEMBER_BYTES or actual_total > MAX_EXPANDED_BYTES:
                            raise DocumentArchiveError("Document archive expansion budget exceeded.")
                if actual_member != member.file_size:
                    raise DocumentArchiveError("Invalid document archive member size.")
        buf.seek(0)
        return buf
    except DocumentArchiveError:
        raise
    except (zipfile.BadZipFile, RuntimeError, EOFError, zlib.error, struct.error):
        raise DocumentArchiveError("Invalid document archive.") from None
