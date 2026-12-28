"""구형 .hwp 본문 추출 (backend/hwp, 선택 설치)."""
import io
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from connectors import document_parser as parser  # noqa: E402

SAMPLE = (Path(__file__).parent / 'fixtures' / 'sample.hwp').read_bytes()  # 시험용으로 만든 합성 문서
needs_hwp = pytest.mark.skipif(not parser.hwp_supported(), reason='backend/hwp에서 npm ci를 하지 않음')
FILE = {'id': 'fixture', 'name': '정산 기준.HWP', 'mimeType': 'application/x-hwp', 'modifiedTime': '2026-12-07T00:00:00Z'}


@pytest.fixture
def drive(monkeypatch):
    pytest.importorskip('googleapiclient')
    from connectors import gdrive_connector
    monkeypatch.setattr(gdrive_connector, '_download_binary', lambda *a: io.BytesIO(SAMPLE))
    return gdrive_connector


@needs_hwp
def test_body_and_table_rows_are_extracted():
    text = parser.extract_document('hwp', SAMPLE)
    assert '사내 출장비 정산 기준을 정리한 합성 문서입니다.' in text
    assert '숙박비\t120,000원\t영수증 필요' in text and 'A & B 지역 <동일>' in text


@needs_hwp
@pytest.mark.parametrize('data', [b'', b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 broken', SAMPLE[:6000], b'%PDF-1.4 not hwp'])
def test_broken_or_other_files_are_rejected_and_the_slot_is_released(data):
    with pytest.raises(parser.DocumentResourceError):
        parser.extract_document('hwp', data)
    assert parser._SLOT.acquire(blocking=False)
    parser._SLOT.release()


@needs_hwp
def test_converter_cannot_write_files_start_programs_or_grow_without_limit(monkeypatch, tmp_path):
    probe = parser.HWP_DIR / 'probe.test-only.mjs'
    monkeypatch.setattr(parser, '_command', lambda kind, real=parser._command: [*real(kind)[:-1], str(probe)])
    outside = tmp_path / 'secret.txt'
    outside.write_text('secret')
    cases = {
        f"import fs from 'node:fs'; fs.writeFileSync({str(tmp_path / 'made')!r}, 'x')": 'write',
        f"import fs from 'node:fs'; fs.readFileSync({str(outside)!r})": 'read outside',
        "import {execSync} from 'node:child_process'; execSync('id')": 'program',
    }
    if sys.platform.startswith('linux'):
        cases["const keep = []; for (;;) keep.push(Buffer.alloc(32 * 1024 * 1024, 1))"] = 'memory'
    try:
        probe.write_text("process.stdout.write('ok')")
        assert parser.extract_document('hwp', b'x') == 'ok'  # 시험 도구 자체는 동작한다
        for code, what in cases.items():
            probe.write_text(code)
            with pytest.raises(parser.DocumentResourceError):
                parser.extract_document('hwp', b'x')
                pytest.fail(f'not blocked: {what}')
        assert not (tmp_path / 'made').exists()
    finally:
        probe.unlink()


def test_without_the_optional_install_nothing_changes(monkeypatch, drive):
    monkeypatch.setattr(parser, 'HWP_DIR', Path('/nonexistent'))
    monkeypatch.setattr(parser.subprocess, 'Popen', lambda *a, **k: pytest.fail('launched'))
    with pytest.raises(parser.DocumentResourceError):
        parser.extract_document('hwp', SAMPLE)
    [doc], _ = drive._convert_files(None, None, [FILE])
    assert '파일명으로만' in doc['content'] and doc['sourceUpdatedAt'] == FILE['modifiedTime']


def test_bundled_node_is_preferred(monkeypatch, tmp_path):
    bundled = tmp_path / '.node' / 'nodejs_wheel' / 'bin' / 'node'
    bundled.parent.mkdir(parents=True)
    bundled.touch()
    monkeypatch.setattr(parser, 'HWP_DIR', tmp_path)
    monkeypatch.setattr(parser.shutil, 'which', lambda name: '/usr/bin/node')
    monkeypatch.setattr(parser.subprocess, 'run', lambda *a, **k: type('R', (), {'stdout': 'v22.20.0\n'}))
    parser._node.cache_clear()
    assert parser._node() == str(bundled)
    parser._node.cache_clear()


def test_old_node_is_treated_as_not_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(parser, 'HWP_DIR', tmp_path)
    monkeypatch.setattr(parser.shutil, 'which', lambda name: '/usr/bin/node')
    for version, expected in {'v18.20.0': None, 'v22.12.0': None, 'v22.13.0': '/usr/bin/node', 'v24.1.0': '/usr/bin/node', 'odd': None}.items():
        parser._node.cache_clear()
        monkeypatch.setattr(parser.subprocess, 'run', lambda *a, **k: type('R', (), {'stdout': version + '\n'}))
        assert parser._node() == expected
    parser._node.cache_clear()


def test_filename_only_documents_are_read_once_after_install(monkeypatch, drive):
    calls = []
    monkeypatch.setattr(drive, 'hwp_supported', lambda: True)
    monkeypatch.setattr(drive, 'extract_document', lambda kind, data: calls.append(kind) or '본문')
    known = {'gdrive-fixture': FILE['modifiedTime']}  # 예전에 파일명으로만 색인됨
    [doc], _ = drive._convert_files(None, None, [FILE], known)
    assert doc['content'] == '본문' and calls == ['hwp']
    known = {'gdrive-fixture': doc['sourceUpdatedAt']}
    assert drive._convert_files(None, None, [FILE], known)[0] == []  # 다음 동기화부터는 다시 받지 않는다
    monkeypatch.setattr(drive, 'hwp_supported', lambda: False)
    assert drive._convert_files(None, None, [FILE], known)[0] == []  # Node가 없어져도 읽어 둔 본문을 지우지 않는다
    assert len(drive._convert_files(None, None, [{**FILE, 'modifiedTime': '2026-12-08T00:00:00Z'}], known)[0]) == 1


def test_an_unreadable_hwp_keeps_its_filename_and_is_not_retried_forever(monkeypatch, drive):
    monkeypatch.setattr(drive, 'hwp_supported', lambda: True)
    monkeypatch.setattr(drive, 'extract_document', lambda *a: (_ for _ in ()).throw(parser.DocumentResourceError('locked')))
    [doc], _ = drive._convert_files(None, None, [FILE])
    assert '파일명으로만' in doc['content']
    assert drive._convert_files(None, None, [FILE], {'gdrive-fixture': doc['sourceUpdatedAt']})[0] == []
