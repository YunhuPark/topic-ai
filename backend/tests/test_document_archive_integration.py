"""Hermetic archive-boundary integration; no providers or real documents."""
import io
import pathlib
import sys
import types
import zipfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))


@pytest.fixture
def connectors():
    for name in ["docx", "pptx", "openpyxl", "pypdf", "googleapiclient"]:
        pytest.importorskip(name)
    from connectors import gdrive_connector, slack_connector
    return gdrive_connector, slack_connector


def oversized(name="word/document.xml"):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, b" " * (16 * 1024 * 1024 + 1))
    assert len(data.getvalue()) < 100_000
    return data.getvalue()


def test_slack_rejects_expanding_docx_before_parser(connectors, monkeypatch):
    _, slack = connectors
    calls = []
    monkeypatch.setattr(slack, "_download_slack_file", lambda *a: oversized())
    monkeypatch.setattr(slack, "DocxDocument", lambda *a: calls.append(True) or types.SimpleNamespace(paragraphs=[types.SimpleNamespace(text="unexpected parse")]))
    assert slack._extract_file_text({"name": "fixture.docx", "url_private": "https://files.slack.com/fixture"}, {}) == ""
    assert calls == []


@pytest.mark.parametrize("method,member,parser", [
    ("_extract_docx_text", "word/document.xml", "DocxDocument"),
    ("_extract_xlsx_text", "xl/worksheets/sheet1.xml", "load_workbook"),
    ("_extract_pptx_text", "ppt/slides/slide1.xml", "Presentation"),
    ("_extract_hwpx_text", "Contents/section0.xml", None),
])
def test_drive_rejects_expansion_before_parser(connectors, monkeypatch, method, member, parser):
    drive, _ = connectors
    monkeypatch.setattr(drive, "_download_binary", lambda *a: io.BytesIO(oversized(member)))
    calls = []
    fake = types.SimpleNamespace(paragraphs=[], tables=[], worksheets=[], slides=[])
    if parser:
        monkeypatch.setattr(drive, parser, lambda *a, **k: calls.append(True) or fake)
    else:
        monkeypatch.setattr(drive.ET, "fromstring", lambda *a: calls.append(True) or types.SimpleNamespace(iter=lambda: []))
    with pytest.raises(ValueError):
        getattr(drive, method)(None, "fixture-id")
    assert calls == []


def test_drive_budget_failure_preserves_filename_index_entry(connectors, monkeypatch):
    drive, _ = connectors
    monkeypatch.setattr(drive, "_download_binary", lambda *a: io.BytesIO(oversized()))
    file = {"id": "fixture-id", "name": "fixture.docx", "modifiedTime": "2026-12-02T00:00:00Z", "mimeType": "application/octet-stream"}
    docs, seen = drive._convert_files(None, None, [file])
    assert seen == {"gdrive-fixture-id"}
    assert len(docs) == 1 and docs[0]["title"] == "fixture.docx"
    assert "본문 내용은 없습니다" in docs[0]["content"]


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pptx", "hwpx"])
def test_valid_documents_keep_real_parser_extraction(connectors, monkeypatch, kind):
    drive, slack = connectors
    buf = io.BytesIO()
    if kind == "docx":
        from docx import Document
        document = Document(); document.add_paragraph("synthetic archive text"); document.save(buf)
    elif kind == "xlsx":
        from openpyxl import Workbook
        document = Workbook(); document.active.append(["synthetic archive text"]); document.save(buf)
    elif kind == "pptx":
        from pptx import Presentation
        from pptx.util import Inches
        document = Presentation(); slide = document.slides.add_slide(document.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1)).text = "synthetic archive text"; document.save(buf)
    else:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("Contents/section0.xml", "<root><t>synthetic archive text</t></root>")
    raw = buf.getvalue()
    monkeypatch.setattr(drive, "_download_binary", lambda *a: io.BytesIO(raw))
    assert "synthetic archive text" in getattr(drive, f"_extract_{kind}_text")(None, "fixture-id")
    if kind == "docx":
        monkeypatch.setattr(slack, "_download_slack_file", lambda *a: raw)
        assert "synthetic archive text" in slack._extract_file_text({"name": "fixture.docx", "url_private": "https://files.slack.com/fixture"}, {})
