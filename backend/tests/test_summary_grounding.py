"""Generated provenance must refer to the actual summary context."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_security_boundaries import real_rag  # shared offline real-module fixture


def document(source='slack', content='Synthetic planning notes'):
    return SimpleNamespace(page_content=content, metadata={'source': source, 'author': 'Fixture Writer'})


def summary():
    return {'title': 'Fixture summary', 'keyPoints': ['Synthetic plan'],
            'decisionTrail': [{'date': '2026-12-30', 'decision': 'Review the plan', 'source': 'slack'}],
            'actionItems': [{'id': 'task-1', 'task': 'Review the plan', 'assignee': 'Fixture Writer',
                             'dueDate': '', 'status': '진행 중', 'source': 'slack'}]}


@pytest.fixture(params=['openai', 'ollama'])
def generator(real_rag, monkeypatch, request):
    rag = real_rag
    response = summary()
    called = Mock(side_effect=lambda *a, **k: copy.deepcopy(response))
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-key-not-used-on-network')
    monkeypatch.setattr(rag.llm_backend, 'is_ollama_backend', lambda: request.param == 'ollama')
    monkeypatch.setattr(rag.llm_backend, 'ollama_chat_json', called, raising=False)

    def complete(**kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(called())))])
    monkeypatch.setattr(rag, 'OpenAI', lambda **kwargs: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))
    return rag.generate_ai_summary, response, called


@pytest.mark.parametrize('collection', ['decisionTrail', 'actionItems'])
@pytest.mark.parametrize('source', ['github', 'slack document', '', 'Slack', 'https://example.invalid'])
def test_rejects_sources_absent_from_context(generator, collection, source):
    generate, response, called = generator
    response[collection][0]['source'] = source
    assert generate('synthetic query', [document()]) is None
    called.assert_called_once()


@pytest.mark.parametrize('bad_id', ['', ' ', '\n'])
def test_rejects_blank_action_ids(generator, bad_id):
    generate, response, _ = generator
    response['actionItems'][0]['id'] = bad_id
    assert generate('synthetic query', [document()]) is None


@pytest.mark.parametrize('second_id', ['task-1', ' task-1 '])
def test_rejects_colliding_action_ids(generator, second_id):
    generate, response, _ = generator
    response['actionItems'].append(dict(response['actionItems'][0], id=second_id, task='A different task'))
    assert generate('synthetic query', [document()]) is None


def test_action_ids_use_the_same_canonical_value_across_summaries(generator):
    generate, response, _ = generator
    response['actionItems'][0]['id'] = ' \ttask-1\n'
    first = generate('synthetic query', [document()])
    response['actionItems'][0]['id'] = 'task-1'
    second = generate('synthetic query', [document()])
    assert first['actionItems'][0]['id'] == second['actionItems'][0]['id'] == 'task-1'


@pytest.mark.parametrize('docs', [[], [document(content='')], [document(content=' \n ')]])
def test_no_model_call_without_context(generator, docs):
    generate, _, called = generator
    assert generate('synthetic query', docs) is None
    called.assert_not_called()


def test_empty_context_cannot_supply_provenance(generator):
    generate, response, _ = generator
    response['actionItems'][0]['source'] = 'github'
    assert generate('synthetic query', [document(), document('github', '')]) is None


def test_valid_multi_source_summary_keeps_status_normalization(generator):
    generate, response, _ = generator
    response['actionItems'][0]['source'] = 'github'
    result = generate('synthetic query', [document(), document('github')])
    assert result['decisionTrail'][0]['source'] == 'slack'
    assert result['actionItems'][0]['source'] == 'github'
    assert result['actionItems'][0]['status'] == 'in-progress'


def test_summary_without_decisions_or_actions_remains_valid(generator):
    generate, response, _ = generator
    response.update(decisionTrail=[], actionItems=[])
    assert generate('synthetic query', [document()]) == response


@pytest.mark.parametrize('invalid_source', [False, True])
def test_document_summary_api_uses_server_context_and_returns_502_on_bad_source(
    generator, app_modules, monkeypatch, invalid_source
):
    from fastapi.testclient import TestClient
    generate, response, called = generator
    main, _, db, rag = app_modules
    monkeypatch.setattr(main, '_require_user', lambda *a: {'id': 1})
    monkeypatch.setattr(main, '_require_team_access', lambda *a: None)
    monkeypatch.setattr(main, '_check_daily_llm_quota', lambda *a: None)
    monkeypatch.setattr(main, '_resource_of', lambda *a: 'fixture-resource')
    monkeypatch.setattr(main, '_check_access', lambda *a: main.ACCESS_ALLOWED)
    monkeypatch.setattr(db, 'record_search', lambda *a, **kw: None)
    monkeypatch.setattr(db, 'get_linked_access_token', lambda *a: 'synthetic-token')
    monkeypatch.setattr(db, 'get_people', lambda *a, **kw: [])
    monkeypatch.setattr(db, 'get_workspace_authors', lambda **kw: [])
    meta = {'source': 'slack', 'author': 'Fixture Writer', 'content': 'Synthetic server context'}
    monkeypatch.setattr(rag, 'get_vectorstore', lambda: SimpleNamespace(_collection=SimpleNamespace(
        get=lambda **kw: {'ids': ['fixture'], 'metadatas': [meta]})), raising=False)
    monkeypatch.setattr(rag, 'generate_ai_summary', generate, raising=False)
    if invalid_source:
        response['actionItems'][0]['source'] = 'github'
    else:
        response['actionItems'][0]['id'] = ' task-1 '
    # Client-provided fields cannot supply allowed provenance; only the ID is used.
    body = {'query': 'synthetic query', 'document': {
        'id': 'fixture', 'title': 'Untrusted client title', 'source': 'github',
        'author': 'Client Writer', 'authorAvatar': '', 'date': '', 'snippet': '',
        'content': 'Untrusted client content', 'tags': [], 'freshness': 'fresh', 'relevance': 1}}
    result = TestClient(main.app).post('/api/v1/summarize-document', json=body)
    assert result.status_code == (502 if invalid_source else 200)
    called.assert_called_once()
    if not invalid_source:
        assert result.json()['actionItems'][0]['source'] == 'slack'
        assert result.json()['actionItems'][0]['id'] == 'task-1'
