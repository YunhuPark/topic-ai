"""stdlib-only checks run even in the minimal backend CI environment."""
import io
import pathlib
import struct
import sys
import zipfile

import pytest
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
from connectors import document_archive as budget


def archive(entries=None, compression=zipfile.ZIP_DEFLATED, comment=b""):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
        for name, value in entries or [("Contents/section0.xml", b"<root>synthetic</root>")]:
            z.writestr(name, value)
        z.comment = comment
    return buf.getvalue()


@pytest.mark.parametrize("compression", [zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED])
def test_valid_archive_is_rewound_and_bytes_unchanged(compression):
    raw = archive(compression=compression)
    buf = io.BytesIO(raw); buf.seek(3)
    assert budget.validate_document_archive(buf).read() == raw


def test_eocd_signature_inside_comment_retains_stdlib_failure_boundary():
    raw = archive(comment=b"synthetic PK\x05\x06 comment")
    # Python's own reader rejects this edge case; do not claim parser support.
    with pytest.raises(zipfile.BadZipFile): zipfile.ZipFile(io.BytesIO(raw))
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(raw)


def test_ambiguous_eocd_cannot_bypass_preallocation_limits(monkeypatch):
    raw = archive([(str(i), b"") for i in range(1000)])
    end = raw.rfind(b"PK\x05\x06")
    _, _, _, _, count, cd_size, cd_offset, _ = struct.unpack_from("<4s4H2LH", raw, end)
    fake = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, count, count, cd_size + 22, cd_offset, 0)
    outer = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 0, 0, 0, 0, len(fake) + 1)
    ambiguous = raw[:end] + outer + fake + b"x"
    calls = []
    def constructor(*args):
        calls.append(True)
        raise RuntimeError("ZipFile metadata construction must not run")
    monkeypatch.setattr(budget.zipfile, "ZipFile", constructor)
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(ambiguous)
    assert calls == []


def test_raw_budget_rejects_before_zip_metadata_construction(monkeypatch):
    raw = archive(); monkeypatch.setattr(budget, "MAX_ARCHIVE_BYTES", len(raw) - 1)
    monkeypatch.setattr(budget.zipfile, "ZipFile", lambda *a: pytest.fail("must reject before ZipFile"))
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(raw)


def test_member_count_rejects_before_metadata_construction(monkeypatch):
    raw = archive([(str(i), b"") for i in range(513)])
    monkeypatch.setattr(budget.zipfile, "ZipFile", lambda *a: pytest.fail("must reject before ZipFile"))
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(raw)


def test_central_directory_budget_rejects_before_constructor(monkeypatch):
    raw = bytearray(archive()); end = raw.rfind(b"PK\x05\x06")
    struct.pack_into("<L", raw, end + 12, budget.MAX_CENTRAL_BYTES + 1)
    monkeypatch.setattr(budget.zipfile, "ZipFile", lambda *a: pytest.fail("must reject before ZipFile"))
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(bytes(raw))


def test_forged_eocd_count_is_checked_against_actual_metadata():
    raw = bytearray(archive([("one", b"1"), ("two", b"2")]))
    end = raw.rfind(b"PK\x05\x06"); struct.pack_into("<HH", raw, end + 8, 1, 1)
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(bytes(raw))


def test_zip64_locator_cannot_override_preflight_budgets(monkeypatch):
    raw = archive(); end = raw.rfind(b"PK\x05\x06")
    raw = raw[:end] + b"PK\x06\x07" + b"\0" * 16 + raw[end:]
    monkeypatch.setattr(budget.zipfile, "ZipFile", lambda *a: pytest.fail("must reject ZIP64 before ZipFile"))
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(raw)


def test_zip64_locator_before_maximum_comment_tail_is_rejected_early(monkeypatch):
    raw = archive([(str(i), b"") for i in range(1000)])
    end = raw.rfind(b"PK\x05\x06")
    _, _, _, _, count, cd_size, cd_offset, _ = struct.unpack_from("<4s4H2LH", raw, end)
    zip64 = struct.pack("<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, count, count, cd_size, cd_offset)
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, end, 1)
    eocd = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 0, 0, 0, 0, 65535)
    raw = raw[:end] + zip64 + locator + eocd + b"c" * 65535
    calls = []
    def constructor(*args):
        calls.append(True)
        raise RuntimeError("ZipFile metadata construction must not run")
    monkeypatch.setattr(budget.zipfile, "ZipFile", constructor)
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(raw)
    assert calls == []


def test_expansion_total_budget(monkeypatch):
    raw = archive([("one", b"1" * 6), ("two", b"2" * 6)])
    monkeypatch.setattr(budget, "MAX_EXPANDED_BYTES", 10)
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(raw)


def test_member_expansion_budget(monkeypatch):
    raw = archive([("one", b"1" * 11)]); monkeypatch.setattr(budget, "MAX_MEMBER_BYTES", 10)
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(raw)


def test_crc_errors_do_not_surface_document_bytes():
    marker = b"synthetic-private-content"
    raw = bytearray(archive([("one", marker)])); central = raw.index(b"PK\x01\x02")
    struct.pack_into("<L", raw, central + 16, 0)
    with pytest.raises(budget.DocumentArchiveError) as error: budget.validate_document_archive(bytes(raw))
    assert marker.decode() not in str(error.value)


def test_duplicate_members_and_unsupported_compression_rejected():
    with pytest.warns(UserWarning): raw = archive([("same", b"1"), ("same", b"2")])
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(raw)
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(archive(compression=zipfile.ZIP_BZIP2))


def test_non_archive_rejected():
    with pytest.raises(budget.DocumentArchiveError): budget.validate_document_archive(b"synthetic not zip")
