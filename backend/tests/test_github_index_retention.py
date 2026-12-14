"""Real connector behavior with isolated provider metadata; no network/model calls."""
import importlib.util
from pathlib import Path
import sys
import types

import pytest


@pytest.fixture
def connector(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]))
    monkeypatch.setitem(sys.modules, 'dotenv', types.SimpleNamespace(load_dotenv=lambda *a, **k: False))
    source = Path(__file__).parents[1] / 'connectors/github_connector.py'
    spec = importlib.util.spec_from_file_location('github_retention_fixture', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setup_repo(c, monkeypatch):
    monkeypatch.setattr(c, 'GITHUB_MAX_FILES_PER_REPO', 1)
    monkeypatch.setattr(c, '_request', lambda *a, **k: types.SimpleNamespace(json=lambda: {'default_branch': 'main', 'updated_at': 'repo-version'}))
    monkeypatch.setattr(c, '_repo_to_document', lambda *a: {'id': c.repo_document_id('owner', 'repo')})
    monkeypatch.setattr(c, '_list_recent_issues', lambda *a: [])


def test_cap_preserves_known_existing_files_but_not_deleted_or_other_repo(connector, monkeypatch):
    c = connector
    setup_repo(c, monkeypatch)
    monkeypatch.setattr(c, '_list_repo_tree', lambda *a: [{'path': 'a.py', 'sha': 'new'}, {'path': 'z.py', 'sha': 'changed'}])
    calls = []
    def document(owner, repo, item, *args):
        calls.append(item['path'])
        return {'id': c.repo_file_document_id(owner, repo, item['path'])}
    monkeypatch.setattr(c, '_file_to_document', document)
    preserved = c.repo_file_document_id('owner', 'repo', 'z.py')
    deleted = c.repo_file_document_id('owner', 'repo', 'deleted.py')
    foreign = c.repo_file_document_id('other', 'repo', 'z.py')
    docs, seen = c._fetch_repo_documents('owner', 'repo', 'since', {}, {preserved: 'old', deleted: 'old', foreign: 'old'})
    assert preserved in seen
    assert deleted not in seen and foreign not in seen
    assert calls == ['a.py']
    assert len(docs) == 2  # overview plus one budgeted file; no extra embedding candidates


def test_truncated_tree_fails_closed(connector, monkeypatch):
    c = connector
    monkeypatch.setattr(c, '_request', lambda *a, **k: types.SimpleNamespace(json=lambda: {'truncated': True, 'tree': [{'type': 'blob', 'path': 'a.py'}]}))
    with pytest.raises(RuntimeError, match='[Tt]runcated|불완전'):
        c._list_repo_tree('owner', 'repo', 'main', {})


def test_failed_repository_keeps_only_its_known_ids(connector, monkeypatch):
    c = connector
    monkeypatch.setattr(c, '_list_user_repos', lambda *a: ['owner/repo'])
    def failure(*a):
        raise RuntimeError('synthetic incomplete listing')
    monkeypatch.setattr(c, '_fetch_repo_documents', failure)
    own = c.repo_file_document_id('owner', 'repo', 'z.py')
    issue = c.issue_document_id('owner', 'repo', 1)
    foreign = c.repo_file_document_id('other', 'repo', 'z.py')
    docs, seen = c.fetch_github_documents_for_user('synthetic-fixture', {own: 'sha', issue: 'date', foreign: 'sha'})
    assert docs == [] and seen == {own, issue}


def test_issue_outside_recent_window_is_retained_only_if_still_accessible(connector, monkeypatch):
    c = connector
    setup_repo(c, monkeypatch)
    monkeypatch.setattr(c, '_list_repo_tree', lambda *a: [])
    old = c.issue_document_id('owner', 'repo', 1)
    deleted = c.issue_document_id('owner', 'repo', 2)
    foreign = c.issue_document_id('other', 'repo', 1)
    calls = []
    def paginate(path, params, headers):
        calls.append((path, params))
        return [{'number': 1}, {'number': 3}]
    monkeypatch.setattr(c, '_paginate', paginate)
    docs, seen = c._fetch_repo_documents('owner', 'repo', '2026-09-15', {},
                                         {old: 'old-date', deleted: 'old-date', foreign: 'old-date'})
    assert old in seen and deleted not in seen and foreign not in seen
    assert len(docs) == 1  # Existing overview only; old issue is not reembedded.
    assert calls == [('/repos/owner/repo/issues', {'state': 'all', 'per_page': 100})]


def test_incomplete_old_issue_check_preserves_repository_through_existing_failure_path(connector, monkeypatch):
    c = connector
    setup_repo(c, monkeypatch)
    monkeypatch.setattr(c, '_list_repo_tree', lambda *a: [])
    monkeypatch.setattr(c, '_list_user_repos', lambda *a: ['owner/repo'])
    def failure(*args):
        raise RuntimeError('Incomplete authoritative issue listing')
    monkeypatch.setattr(c, '_paginate', failure)
    old = c.issue_document_id('owner', 'repo', 1)
    docs, seen = c.fetch_github_documents_for_user('synthetic-fixture', {old: 'old-date'})
    assert docs == [] and seen == {old}
