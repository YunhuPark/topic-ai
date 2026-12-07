"""Credential-free document parser entry point. Not a filesystem/network sandbox."""
import contextlib
import io
import os
from pathlib import Path
import sys

MAX_INPUT_BYTES = 20_000_000
MAX_TEXT_CHARS = 500_000


def limits():
    if sys.platform.startswith('linux'):
        import resource
        for key, value in ((resource.RLIMIT_AS, 384*1024*1024),
                           (resource.RLIMIT_CPU, 10), (resource.RLIMIT_FSIZE, 2*1024*1024),
                           (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 64)):
            resource.setrlimit(key, (value, value))


def parse(kind, raw):
    sys.path.insert(0, str(Path(__file__).parent))
    from document_archive import validate_document_archive
    buf = io.BytesIO(raw)
    slack = kind.startswith('slack-')
    kind = kind.removeprefix('slack-')
    parts = []; total = 0
    def add(text):
        nonlocal total
        total += len(text) + 2
        if total > MAX_TEXT_CHARS:
            raise ValueError('Text budget exceeded')
        parts.append(text)
    if kind == 'pdf':
        from pypdf import PdfReader
        reader = PdfReader(buf)
        if len(reader.pages) > 200: raise ValueError('Page budget exceeded')
        for page in reader.pages:
            text = page.extract_text() or ''
            if slack or text.strip(): add(text)
        return ('\n\n'.join(parts).strip() if slack else '\n'.join(parts))
    buf = validate_document_archive(buf)
    if kind == 'docx':
        from docx import Document
        doc = Document(buf)
        for p in doc.paragraphs:
            if p.text.strip(): add(p.text)
        if not slack:
            for table in doc.tables:
                for row in table.rows:
                    cells = [c.text for c in row.cells if c.text.strip()]
                    if cells: add('\t'.join(cells))
    elif kind == 'xlsx':
        from openpyxl import load_workbook
        book = load_workbook(buf, data_only=True, read_only=True)
        cells = 0
        try:
            for sheet in book.worksheets:
                rows = []
                for row in sheet.iter_rows(values_only=True):
                    cells += len(row)
                    if cells > 50_000: raise ValueError('Cell budget exceeded')
                    if any(c is not None for c in row):
                        text = '\t'.join(str(c) for c in row if c is not None)
                        total += len(text) + 1
                        if total > MAX_TEXT_CHARS: raise ValueError('Text budget exceeded')
                        rows.append(text)
                # Keep sections and row separators compatible with extraction.
                if rows:
                    header = f'[시트: {sheet.title}]\n'
                    total += len(header) + 2
                    if total > MAX_TEXT_CHARS: raise ValueError('Text budget exceeded')
                    parts.append(header+'\n'.join(rows))
        finally:
            book.close()
        return '\n\n'.join(parts)
    elif kind == 'pptx':
        from pptx import Presentation
        doc = Presentation(buf)
        if len(doc.slides) > 200: raise ValueError('Slide budget exceeded')
        for i, slide in enumerate(doc.slides, 1):
            texts = [s.text_frame.text for s in slide.shapes if s.has_text_frame and s.text_frame.text.strip()]
            if texts: add(f'[슬라이드 {i}]\n'+'\n'.join(texts))
        return '\n\n'.join(parts)
    elif kind == 'hwpx':
        import xml.etree.ElementTree as ET
        import zipfile
        with zipfile.ZipFile(buf) as archive:
            for name in sorted(n for n in archive.namelist() if n.startswith('Contents/section') and n.endswith('.xml')):
                root = ET.fromstring(archive.read(name))
                for elem in root.iter():
                    if elem.tag.split('}')[-1] == 't' and elem.text: add(elem.text)
    else:
        raise ValueError('Unsupported format')
    return '\n'.join(parts)


if __name__ == '__main__':
    try:
        limits()
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES: raise ValueError('Input budget exceeded')
        # Suppress library diagnostics/document contents on both output streams.
        with open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            text = parse(sys.argv[1], raw)
        sys.stdout.buffer.write(text.encode('utf-8'))
    except Exception:
        sys.exit(1)
