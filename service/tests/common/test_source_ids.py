import pytest

from ai_document_plugin_service.ai.common.source_ids import build_source_ids, restore_source_paths


def test_ids_are_stable_unique_and_distinguish_list_items() -> None:
    paths = ['ch.list.item2.question', 'ch.list.item1.question', 'ch.list.item2.question']
    assert build_source_ids(paths) == {
        'ch.list.item1.question': 'q1',
        'ch.list.item2.question': 'q2',
    }
    assert build_source_ids(reversed(paths)) == build_source_ids(paths)
    assert build_source_ids([]) == {}


def test_restore_changes_only_source_attributes_and_removes_duplicates() -> None:
    markdown = """# q1

<statement source="q2 q1 q2">**q1** and [q2](https://example.org/q1).</statement>
<statement source='q1'>Another sentence.</statement>"""
    assert (
        restore_source_paths(markdown, {'ch.a': 'q1', 'ch.b': 'q2'})
        == """# q1

<statement source="ch.b ch.a">**q1** and [q2](https://example.org/q1).</statement>
<statement source='ch.a'>Another sentence.</statement>"""
    )


@pytest.mark.parametrize('source', ['q99', 'q1 q99', 'ch.a', ''])
def test_restore_rejects_unknown_or_empty_sources(source: str) -> None:
    with pytest.raises(ValueError, match='source'):
        restore_source_paths(f'<statement source="{source}">Text.</statement>', {'ch.a': 'q1'})


def test_plain_markdown_is_unchanged() -> None:
    assert restore_source_paths('# Title\n\nNo data', {}) == '# Title\n\nNo data'


@pytest.mark.parametrize(
    'markdown',
    [
        '<statement>Text.</statement>',
        '<statement source="">Text.</statement>',
        '<statement source="q1">Text.',
        'Text.</statement>',
        '<statement source="q1"><statement source="q1">Text.</statement></statement>',
    ],
)
def test_invalid_markup_is_rejected(markdown: str) -> None:
    from ai_document_plugin_service.ai.common.source_ids import SourceValidationError, validate_source_ids

    with pytest.raises(SourceValidationError):
        validate_source_ids(markdown, {'q1'})


def test_inline_claims_preserve_text_and_individual_sources() -> None:
    markdown = '<statement source="q1">Data</statement> <statement source="q2">are archived.</statement>'
    assert restore_source_paths(markdown, {'ch.name': 'q1', 'ch.storage': 'q2'}) == (
        '<statement source="ch.name">Data</statement> <statement source="ch.storage">are archived.</statement>'
    )


@pytest.mark.parametrize(
    ('markdown', 'message'),
    [
        ('<statement source=q1>Text.</statement>', 'Malformed statement tag at character 0'),
        (
            '<statement source="q1"><statement source="q2">Text.</statement></statement>',
            'Nested statement tag at character 23',
        ),
    ],
)
def test_invalid_markup_reports_specific_error_and_position(markdown: str, message: str) -> None:
    from ai_document_plugin_service.ai.common.source_ids import SourceValidationError, validate_source_ids

    with pytest.raises(SourceValidationError, match=message):
        validate_source_ids(markdown, {'q1', 'q2'})
