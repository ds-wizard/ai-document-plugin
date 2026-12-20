import uuid
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from dsw_fixtures import (
    km_model,
    name,
    names,
    p,
    project_version,
    qp,
    questionnaire_detail,
    replies_model,
    reply_value,
    uid,
)

from ai_document_plugin_service.ai.assignment.types import (
    AssignmentQuestionNode,
    AssignmentTree,
    SectionAssignment,
    SerializedSectionAssignment,
)
from ai_document_plugin_service.ai.common.config import load_config
from ai_document_plugin_service.ai.common.types import AssignmentStats, TemplateContent, TemplateSection
from ai_document_plugin_service.ai.generation.cover_page_component import CoverPageComponent
from ai_document_plugin_service.ai.generation.dmp_generator_component import (
    DmpGeneratorComponent,
    Match,
    MatchedItem,
    MatchedQuestion,
)
from ai_document_plugin_service.ai.generation.llm import GenerationLLM
from ai_document_plugin_service.ai.knowledgemodel.reply_text import parse_answer
from ai_document_plugin_service.cover_page.cover_page_definition import (
    cover_page_assignment_field_labels,
)
from ai_document_plugin_service.cover_page.cover_page_renderer import CoverPageRenderer
from ai_document_plugin_service.cover_page.translations import translate_cover_page
from ai_document_plugin_service.dsw.models import KnowledgeModel, ProjectDetailQuestionnaireDTO, ProjectVersionList

TEST_CONFIG_PATH = str(Path(__file__).resolve().parents[2] / 'config.test.yaml')
TEST_CONFIG = load_config(TEST_CONFIG_PATH)
ENGLISH_COVER_DEFINITION = translate_cover_page(TEST_CONFIG.cover_definition, 'en')


def _component(
    gen_llm: GenerationLLM | None = None,
    cover_page_generation_prompt: str = '',
) -> DmpGeneratorComponent:
    gen_llm = gen_llm or StubGenerationLLM()
    return DmpGeneratorComponent(
        dmp_generator_llm=gen_llm,
        cover_page_llm=gen_llm,
        cover_page_generation_prompt=cover_page_generation_prompt,
        cover_page_renderer=CoverPageRenderer(ENGLISH_COVER_DEFINITION),
        cover_page_field_labels=cover_page_assignment_field_labels(ENGLISH_COVER_DEFINITION),
    )


def _serialize_assignments(assignments: list[SectionAssignment]) -> list[SerializedSectionAssignment]:
    return [assignment.to_dict() for assignment in assignments]


def _km_fixture() -> KnowledgeModel:
    return km_model(
        {
            'chapterUuids': ['ch'],
            'entities': {
                'phases': {},
                'questions': {
                    'listQ': {'title': 'List', 'text': 'List text', 'questionType': 'ListQuestion'},
                    'itemQ': {'title': 'Item', 'text': 'Item text', 'questionType': 'ValueQuestion'},
                    'neighborQ': {'title': 'Neighbor', 'text': 'Neighbor text', 'questionType': 'ValueQuestion'},
                },
                'answers': {
                    'yes': {'label': 'Yes', 'advice': None},
                    'no': {'label': 'No', 'advice': None},
                },
                'chapters': {'ch': {'title': 'Chapter', 'questionUuids': ['itemQ', 'neighborQ']}},
                'choices': {},
            },
        }
    )


KM_WITH_PHASE = {'entities': {'phases': {'phase-1': {'title': 'Before Submitting the Proposal'}}}}


def _questionnaire_detail_fixture() -> ProjectDetailQuestionnaireDTO:
    return questionnaire_detail(
        KM_WITH_PHASE,
        name='Potato project',
        phaseUuid=uid('phase-1'),
        knowledgeModelPackage={
            'uuid': uid('package'),
            'id': 'dsw.root',
            'name': 'DSW Knowledge Model',
            'version': '1.2.0',
            'description': '',
        },
    )


def _km_with_phase_fixture() -> KnowledgeModel:
    return km_model(KM_WITH_PHASE)


def _project_versions_fixture() -> list[ProjectVersionList]:
    return [
        project_version('Version 1', '2018-01-21T00:00:00Z', 'First version'),
        project_version('Version 2', '2018-02-21T00:00:00Z', 'Latest version'),
    ]


class StubGenerationLLM(GenerationLLM):
    """Deterministic LLM stub that records calls."""

    def get_max_workers(self) -> int:
        return 1

    def __init__(self, section_response: str = 'Generated section body'):
        self.section_calls: list[str] = []
        self._section_response = section_response

    async def section_from_qa(
        self,
        prompt: str,
        stats: AssignmentStats | None = None,
        previously_generated: str = '',
        *,
        allowed_source_ids: set[str] | None = None,
    ) -> str:
        self.section_calls.append(prompt)
        return self._section_response


def test_heading_depth_zero() -> None:
    assert _component()._heading(0, 'Title') == '# Title'


def test_heading_depth_two() -> None:
    assert _component()._heading(2, 'Sub') == '### Sub'


def test_sanitize_replaces_newlines() -> None:
    assert _component().sanitize('a\nb\nc') == 'a b c'


def test_sanitize_returns_none_for_none() -> None:
    assert _component().sanitize(None) is None


def test_sanitize_table_cell_escapes_pipe() -> None:
    assert '&#124;' in _component()._sanitize_table_cell('a|b')


def test_sanitize_table_cell_handles_nan() -> None:
    assert _component()._sanitize_table_cell(float('nan')) == ''


def test_get_wildcard_uuids_extracts_matches() -> None:
    component = _component()
    template = qp('ch.listQ.*.itemQ')
    paths = [p('ch.listQ.uuid1.itemQ'), p('ch.listQ.uuid2.itemQ'), p('ch.other.uuid3.itemQ'), p('ch.listQ.uuid4')]
    result = component.get_wildcard_uuids(template, paths)
    assert [name(item) for item in result] == ['uuid1', 'uuid2']


def test_get_wildcard_uuids_returns_empty_for_no_matches() -> None:
    result = _component().get_wildcard_uuids(qp('a.*.b'), [p('x.y.z')])
    assert result == []


def _node(path: str) -> AssignmentQuestionNode:
    return {'question_path': qp(path), 'question_title': 'Leaf', 'question_text': None, 'children': {}}


def test_get_question_path_replaces_wildcards() -> None:
    question = _node('ch.*.sub.*.leaf')
    filled = _component().get_question_path(question, [UUID(uid('a')), UUID(uid('b'))])
    assert filled == qp('ch.a.sub.b.leaf')


def test_get_question_path_keeps_wildcards_without_items() -> None:
    question = _node('ch.*.sub.*.leaf')
    assert _component().get_question_path(question, [UUID(uid('a'))]) == qp('ch.a.sub.*.leaf')


def test_get_reply_keys_at_level_filters_by_depth() -> None:
    replies = [p('ch.a'), p('ch.b'), p('ch.a.deep'), p('other.c')]
    assert sorted(map(names, _component()._get_reply_keys_at_level(replies, p('ch')))) == ['ch.a', 'ch.b']


def test_get_reply_keys_at_level_root() -> None:
    replies = [p('a'), p('b'), p('a.c')]
    assert sorted(map(names, _component()._get_reply_keys_at_level(replies, p('')))) == ['a', 'b']


def test_flatten_matched_questions_extracts_leaf_rows() -> None:
    matches = [
        MatchedItem([MatchedQuestion(p('p1'), 'Q1', 't1', 'r1')]),
        MatchedQuestion(p('p2'), 'Q2', 't2', None),
    ]
    rows = _component()._flatten_matched_questions(matches, 'sec')
    assert len(rows) == 2
    assert rows[0]['reply'] == 'r1'
    assert rows[0]['has_reply'] is True
    assert rows[1]['has_reply'] is False


def test_construct_chapter_prompt_returns_none_for_empty() -> None:
    assert _component().construct_chapter_prompt('Ch', [], {}) is None


def test_construct_chapter_prompt_formats_questions() -> None:
    prompt = _component().construct_chapter_prompt(
        'Data', [MatchedQuestion(p('ch.q1'), 'Q1', None, 'A1')], {p('ch.q1'): 'q1', p('ch.parent.child'): 'q2'}
    )
    assert prompt is not None
    assert 'Chapter name: Data' in prompt
    assert ' - Question: Q1\n   Source ID: q1\n   Answer: A1\n' in prompt


def test_construct_chapter_prompt_preserves_nested_questions() -> None:
    replies: list[Match] = [
        MatchedQuestion(
            p('ch.parent'),
            'Parent',
            None,
            None,
            children=[MatchedQuestion(p('ch.parent.child'), 'Child', None, 'Child answer')],
        ),
    ]

    prompt = _component().construct_chapter_prompt('Data', replies, {p('ch.q1'): 'q1', p('ch.parent.child'): 'q2'})

    assert prompt is not None
    assert (' - Question: Parent\n\t - Question: Child\n\t   Source ID: q2\n\t   Answer: Child answer\n') in prompt


async def test_disabled_cover_page_is_omitted_even_when_source_data_are_available() -> None:
    result = await _component().run_async(
        replies={},
        km=_km_with_phase_fixture(),
        questionnaire_detail=_questionnaire_detail_fixture(),
        project_versions=_project_versions_fixture(),
        assignments=[],
        include_cover_page=False,
    )

    assert result['cover_page'] == ''


async def test_cover_page_component_prepends_cover_page_after_polishing() -> None:
    result = await CoverPageComponent().run_async(
        markdown='# Polished section',
        cover_page='# Data Management Plan',
    )

    assert result['markdown'] == '# Data Management Plan\n\n<!-- ai-cover-page-end -->\n\n# Polished section'


def test_match_replies_selection_handles_multianswer_groups() -> None:
    component = _component()
    km = _km_fixture()
    questions: AssignmentTree = {
        UUID(uid('itemQ')): {
            'question_path': qp('ch.listQ.*.itemQ'),
            'question_title': 'Item',
            'question_text': 'Item text',
            'children': {},
        },
    }
    replies = replies_model(
        {
            'ch.listQ.uuidA.itemQ': {'value': {'type': 'AnswerReply', 'value': 'yes'}},
            'ch.listQ.uuidB.itemQ': {'value': {'type': 'AnswerReply', 'value': 'no'}},
        }
    )

    result = component.match_replies_selection(questions, replies, km)

    assert len(result) == 2
    assert all(isinstance(item, MatchedItem) for item in result)
    flattened = [child.reply for wrapper in result for child in wrapper.children if isinstance(child, MatchedQuestion)]
    assert len(flattened) == 2
    assert set(flattened) == {'No', 'Yes'}
    prompt = component.construct_chapter_prompt(
        'Data',
        result,
        {
            p('ch.listQ.uuidA.itemQ'): 'q1',
            p('ch.listQ.uuidB.itemQ'): 'q2',
            p('ch.listQ.itemQ'): 'q3',
            p('ch.listQ.neighborQ'): 'q4',
        },
    )
    assert prompt is not None
    assert prompt.count('SUBQUESTIONS GROUP:') == 2
    assert prompt.count('Source ID:') == 2
    assert '\t   Source ID: q1\n\t   Answer: Yes\n' in prompt
    assert '\t   Source ID: q2\n\t   Answer: No\n' in prompt
    assert '*' not in prompt


def test_handle_single_reply_adds_synthetic_neighbour_answers_from_depth_two() -> None:
    component = _component()
    km = _km_fixture()
    questions: AssignmentTree = {
        UUID(uid('itemQ')): {
            'question_path': qp('ch.listQ.itemQ'),
            'question_title': 'Item',
            'question_text': 'Item text',
            'children': {},
        },
    }
    replies = replies_model(
        {
            'ch.listQ.itemQ': {'value': {'type': 'AnswerReply', 'value': 'yes'}},
            'ch.listQ.neighborQ': {'value': {'type': 'AnswerReply', 'value': 'no'}},
        }
    )

    result = component.handle_single_reply(
        questions=questions,
        replies=replies,
        km=km,
        depth=2,
        override_uuids=[],
    )

    matched = [item for item in result if isinstance(item, MatchedQuestion)]
    assert matched == result
    assert [names(item.path) for item in matched] == ['ch.listQ.itemQ', 'ch.listQ.neighborQ']
    assigned, synthetic = matched
    assert not assigned.synthetic
    assert synthetic.title == 'Neighbor'
    assert synthetic.reply == 'No'
    assert synthetic.synthetic
    prompt = component.construct_chapter_prompt(
        'Data',
        result,
        {
            p('ch.listQ.uuidA.itemQ'): 'q1',
            p('ch.listQ.uuidB.itemQ'): 'q2',
            p('ch.listQ.itemQ'): 'q3',
            p('ch.listQ.neighborQ'): 'q4',
        },
    )
    assert prompt is not None
    assert '   Source ID: q3\n   Answer: Yes\n' in prompt
    assert '   Source ID: q4\n   Answer: No\n' in prompt


def test_match_replies_selection_returns_empty_for_no_questions() -> None:
    assert _component().match_replies_selection({}, {}, _km_fixture()) == []


def test_parse_answer_item_select_reply_returns_selected_item_value() -> None:
    km = km_model(
        {
            'entities': {
                'questions': {
                    'listQ': {
                        'questionType': 'ListQuestion',
                        'title': 'Languages',
                        'text': 'List languages',
                        'itemTemplateQuestionUuids': ['languageQ', 'levelQ'],
                    },
                    'selectQ': {
                        'questionType': 'ItemSelectQuestion',
                        'listQuestionUuid': 'listQ',
                        'title': 'Preferred language',
                        'text': 'Your preferred language for communication',
                    },
                    'levelQ': {'questionType': 'OptionsQuestion', 'title': 'Level', 'text': None},
                    'languageQ': {'questionType': 'IntegrationQuestion', 'title': 'Language', 'text': None},
                },
                'answers': {
                    'native': {'label': 'Native', 'advice': None},
                },
                'chapters': {},
                'choices': {},
            },
        }
    )
    replies = replies_model(
        {
            'chapter.listQ': {
                'value': {
                    'type': 'ItemListReply',
                    'value': ['item-a', 'selected-item'],
                },
            },
            'chapter.listQ.selected-item.levelQ': {
                'value': {
                    'type': 'AnswerReply',
                    'value': 'native',
                },
            },
            'chapter.listQ.selected-item.languageQ': {
                'value': {
                    'type': 'IntegrationReply',
                    'value': {
                        'type': 'PlainType',
                        'value': 'English',
                    },
                },
            },
            'chapter.selectQ': {
                'value': {
                    'type': 'ItemSelectReply',
                    'value': 'selected-item',
                },
            },
        }
    )

    parsed = parse_answer(
        replies[p('chapter.selectQ')].value,
        km,
        replies=replies,
        question_path=p('chapter.selectQ'),
    )

    assert parsed == 'English'


def test_parse_answer_item_select_reply_finds_a_list_outside_its_own_parent() -> None:
    km = km_model(
        {
            'entities': {
                'questions': {
                    'listQ': {'questionType': 'ListQuestion', 'itemTemplateQuestionUuids': ['nameQ']},
                    'nameQ': {'questionType': 'ValueQuestion'},
                    'selectQ': {'questionType': 'ItemSelectQuestion', 'listQuestionUuid': 'listQ'},
                },
                'answers': {},
            },
        }
    )
    replies = replies_model(
        {
            'chapterA.listQ': {'value': {'type': 'ItemListReply', 'value': ['selected-item']}},
            'chapterA.listQ.selected-item.nameQ': {'value': {'type': 'StringReply', 'value': 'Alice'}},
            'chapterB.parentQ.answer.selectQ': {'value': {'type': 'ItemSelectReply', 'value': 'selected-item'}},
        }
    )

    parsed = parse_answer(
        replies[p('chapterB.parentQ.answer.selectQ')].value,
        km,
        replies=replies,
        question_path=p('chapterB.parentQ.answer.selectQ'),
    )

    assert parsed == 'Alice'


def test_parse_answer_item_select_reply_takes_the_first_template_question_not_the_first_reply() -> None:
    km = km_model(
        {
            'entities': {
                'questions': {
                    'contributors': {'questionType': 'ListQuestion', 'itemTemplateQuestionUuids': ['name', 'orcid']},
                    'name': {'questionType': 'ValueQuestion'},
                    'orcid': {'questionType': 'IntegrationQuestion'},
                    'user': {'questionType': 'ItemSelectQuestion', 'listQuestionUuid': 'contributors'},
                },
            },
        }
    )
    replies = replies_model(
        {
            'c1.contributors': {'value': {'type': 'ItemListReply', 'value': ['ferda']}},
            'c1.contributors.ferda.orcid': {
                'value': {'type': 'IntegrationReply', 'value': {'type': 'PlainType', 'value': '123abc456def789'}},
            },
            'c1.contributors.ferda.name': {'value': {'type': 'StringReply', 'value': 'Ferda Mravenec '}},
            'c2.user': {'value': {'type': 'ItemSelectReply', 'value': 'ferda'}},
        }
    )

    parsed = parse_answer(replies[p('c2.user')].value, km, replies=replies, question_path=p('c2.user'))

    assert parsed == 'Ferda Mravenec'


def test_parse_answer_item_select_reply_of_items_selecting_each_other_ends() -> None:
    km = km_model(
        {
            'entities': {
                'questions': {
                    'list': {'questionType': 'ListQuestion', 'itemTemplateQuestionUuids': ['other']},
                    'other': {'questionType': 'ItemSelectQuestion', 'listQuestionUuid': 'list'},
                },
            },
        }
    )
    replies = replies_model(
        {
            'c1.list': {'value': {'type': 'ItemListReply', 'value': ['a', 'b']}},
            'c1.list.a.other': {'value': {'type': 'ItemSelectReply', 'value': 'b'}},
            'c1.list.b.other': {'value': {'type': 'ItemSelectReply', 'value': 'a'}},
        }
    )

    parsed = parse_answer(replies[p('c1.list.a.other')].value, km, replies=replies, question_path=p('c1.list.a.other'))

    assert parsed == ''


_EMPTY_KM = km_model({})


def _integration(value_type: str, value: str, raw: object = None) -> dict[str, Any]:
    return {'type': value_type, 'value': value, 'raw': raw}


def test_parse_answer_integration_reply_is_its_rendered_text_without_markdown() -> None:
    rendered = (
        '![Logo](data:image/svg+xml;base64,PHN2Zz4=) [**Comma-separated Values**](https://fairsharing.org/1398) '
        '([https://tools.ietf.org/html/rfc4180](https://tools.ietf.org/html/rfc4180), '
        '[DOI: 10.25504/FAIRsharing.1943d4](https://doi.org/10.25504/FAIRsharing.1943d4))\n'
    )
    answer = reply_value(
        'IntegrationReply', _integration('IntegrationType', rendered, {'name': 'Comma-separated Values'})
    )

    parsed = parse_answer(answer, _EMPTY_KM)

    assert parsed == 'Comma-separated Values (https://tools.ietf.org/html/rfc4180, DOI: 10.25504/FAIRsharing.1943d4)'


def test_parse_answer_legacy_integration_reply_is_its_rendered_text() -> None:
    answer = reply_value('IntegrationReply', {'type': 'IntegrationLegacyType', 'id': '1', 'value': '*Zenodo*'})

    assert parse_answer(answer, _EMPTY_KM) == 'Zenodo'


def test_parse_answer_integration_reply_keeps_single_underscores() -> None:
    answer = reply_value(
        'IntegrationReply', _integration('IntegrationType', '[my_dataset_v2](https://example.org/a_b_c)', {})
    )

    assert parse_answer(answer, _EMPTY_KM) == 'my_dataset_v2'


def test_parse_answer_plain_integration_reply_is_the_users_text() -> None:
    answer = reply_value('IntegrationReply', {'type': 'PlainType', 'value': 'potato **format**'})

    assert parse_answer(answer, _EMPTY_KM) == 'potato **format**'


async def test_run_renders_parent_and_leaf_sections() -> None:
    stub = StubGenerationLLM()
    component = _component(stub)
    km = _km_fixture()
    assignments = [
        SectionAssignment(
            id=uuid.uuid4(),
            title='Root',
            children=[
                SectionAssignment(
                    id=uuid.uuid4(),
                    title='Leaf',
                    assignments={
                        UUID(uid('itemQ')): {
                            'question_path': qp('ch.itemQ'),
                            'question_title': 'Item',
                            'question_text': 'Item text',
                            'children': {},
                        },
                    },
                ),
            ],
        ),
    ]
    replies = replies_model(
        {
            'ch.itemQ': {'value': {'type': 'AnswerReply', 'value': 'yes'}},
        }
    )

    result = await component.run_async(
        replies=replies,
        km=km,
        assignments=_serialize_assignments(assignments),
    )
    markdown = result['markdown']
    debug_markdown = result['debug_markdown']

    assert stub.section_calls
    assert '# Root' in markdown
    assert '## Leaf' in markdown
    assert 'Generated section body' in markdown
    assert '<details>' in debug_markdown
    assert 'Source questions' in debug_markdown


@pytest.mark.parametrize('nested', [False, True])
async def test_run_uses_cover_page_assignments_regardless_of_title(nested: bool) -> None:
    stub = StubGenerationLLM(
        section_response=(
            '### Potato project\n\n- Project title: Potato project\n- Project acronym: PP\n- Project number/code: 123'
        ),
    )
    component = _component(
        stub, cover_page_generation_prompt='Use the answered project title as each subsection heading.'
    )
    cover_page_assignments = [
        SectionAssignment(
            id=uuid.uuid4(),
            title='Research overview',
            assignments={
                UUID(uid('itemQ')): {
                    'question_path': qp('ch.itemQ'),
                    'question_title': 'Item',
                    'question_text': 'Item text',
                    'children': {},
                },
            },
        )
    ]
    assignments = [
        SectionAssignment(
            id=uuid.uuid4(),
            title='Projects',
            assignments={
                UUID(uid('itemQ')): {
                    'question_path': qp('ch.itemQ'),
                    'question_title': 'Item',
                    'question_text': 'Item text',
                    'children': {},
                },
            },
        ),
    ]
    if nested:
        cover_page_assignments = [SectionAssignment(id=uuid.uuid4(), title='Overview', children=cover_page_assignments)]
    replies = replies_model({'ch.itemQ': {'value': {'type': 'AnswerReply', 'value': 'yes'}}})

    result = await component.run_async(
        replies=replies,
        km=_km_fixture(),
        questionnaire_detail=_questionnaire_detail_fixture(),
        assignments=_serialize_assignments(cover_page_assignments + assignments),
        include_cover_page=True,
    )

    assert 'Research overview' in result['cover_page']
    assert '### Potato project' in result['cover_page']
    assert 'Research overview' not in result['markdown']
    assert '# Projects' in result['markdown']
    assert len(stub.section_calls) == 2
    cover_page_prompt = next(prompt for prompt in stub.section_calls if 'Research overview' in prompt)
    body_prompt = next(prompt for prompt in stub.section_calls if 'Projects' in prompt)
    assert 'Use the answered project title' in cover_page_prompt
    assert 'Use the answered project title' not in body_prompt
    assert 'Source ID: q1' in cover_page_prompt
    assert 'Source ID: q1' in body_prompt
    assert 'ch.itemQ' not in cover_page_prompt + body_prompt

    import io

    import docx

    from ai_document_plugin_service.utils.docx_export import markdown_to_docx

    complete = await CoverPageComponent().run_async(markdown=result['markdown'], cover_page=result['cover_page'])
    document = docx.Document(io.BytesIO(markdown_to_docx(complete['markdown'])))
    paragraphs = document.paragraphs
    boundary = next(i for i, p in enumerate(paragraphs) if p._p.xpath('.//w:br[@w:type="page"]'))
    assert any(p.text == 'Research overview' for p in paragraphs[:boundary])
    assert any(p.text == 'Projects' for p in paragraphs[boundary + 1 :])
    assert len(document.element.xpath('//w:br[@w:type="page"]')) == 1


async def test_run_without_cover_page_only_generates_the_document() -> None:
    stub = StubGenerationLLM()
    component = _component(stub, cover_page_generation_prompt='Cover-page-only instruction')
    assignments = _serialize_assignments(
        [
            SectionAssignment(
                id=uuid.uuid4(),
                title='Document section',
                assignments={
                    UUID(uid('itemQ')): {
                        'question_path': qp('ch.itemQ'),
                        'question_title': 'Item',
                        'question_text': 'Item text',
                        'children': {},
                    },
                },
            ),
        ]
    )
    replies = replies_model({'ch.itemQ': {'value': {'type': 'AnswerReply', 'value': 'yes'}}})

    result = await component.run_async(
        replies=replies,
        km=_km_fixture(),
        assignments=assignments,
    )

    assert '# Document section' in result['markdown']
    assert result['cover_page'] == ''
    assert len(stub.section_calls) == 1
    assert all('Cover-page-only instruction' not in prompt for prompt in stub.section_calls)


async def test_run_handles_empty_section() -> None:
    stub = StubGenerationLLM()
    component = _component(stub)
    km = _km_fixture()
    assignments = [
        SectionAssignment(id=uuid.uuid4(), title='Empty'),
    ]

    result = await component.run_async(
        replies={},
        km=km,
        assignments=_serialize_assignments(assignments),
    )
    markdown = result['markdown']

    assert '# Empty' in markdown
    assert 'No data' in markdown
    assert len(stub.section_calls) == 0


@pytest.mark.parametrize(('cover_page', 'body'), [('', '# Body'), ('# Cover page', ''), ('   ', '# Body')])
async def test_cover_page_boundary_requires_both_parts(cover_page: str, body: str) -> None:
    result = await CoverPageComponent().run_async(markdown=body, cover_page=cover_page)
    assert '<!-- ai-cover-page-end -->' not in result['markdown']


async def test_cover_page_uses_separate_generator_and_keeps_english_labels():
    from copy import deepcopy

    stub = StubGenerationLLM()
    cover_stub = StubGenerationLLM()
    component = DmpGeneratorComponent(
        stub,
        cover_page_llm=cover_stub,
        cover_page_renderer=CoverPageRenderer(ENGLISH_COVER_DEFINITION),
        cover_page_field_labels=cover_page_assignment_field_labels(ENGLISH_COVER_DEFINITION),
    )
    cover_page_assignments = [
        SectionAssignment(
            id=uuid.uuid4(),
            title='Research overview',
            assignments={
                UUID(uid('itemQ')): {
                    'question_path': qp('ch.itemQ'),
                    'question_title': 'Item',
                    'question_text': 'Item text',
                    'children': {},
                },
            },
        ).to_dict()
    ]
    original = deepcopy(cover_page_assignments)
    result = await component.run_async(
        replies=replies_model({'ch.itemQ': {'value': {'type': 'AnswerReply', 'value': 'yes'}}}),
        km=_km_fixture(),
        questionnaire_detail=_questionnaire_detail_fixture(),
        assignments=[*cover_page_assignments, SectionAssignment(id=uuid.uuid4(), title='Research overview').to_dict()],
        include_cover_page=True,
    )
    assert '# Data Management Plan' in result['cover_page']
    assert 'Project Name' in result['cover_page']
    assert 'Potato project' in result['cover_page']
    assert '## History of Changes' in result['cover_page']
    assert '# Research overview' in result['cover_page']
    assert '# Research overview' in result['markdown']
    assert 'Use these field labels, translated into the output language:' in cover_stub.section_calls[0]
    assert 'Funding' in cover_stub.section_calls[0]
    assert not stub.section_calls
    assert cover_page_assignments == original


async def test_no_cover_page_skips_cover_generation():
    cover_stub = StubGenerationLLM()
    component = DmpGeneratorComponent(StubGenerationLLM(), cover_page_llm=cover_stub, cover_page_field_labels={})
    await component.run_async(replies={}, km=_km_fixture(), assignments=[])
    assert not cover_stub.section_calls


async def test_czech_pipeline_generates_cover_and_body_in_czech():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from ai_document_plugin_service.ai.run_pipeline import build_pipeline

    client = Mock()
    client.get_max_workers.return_value = 1
    client.completion = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='Generated text'))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )
    )
    pipeline = build_pipeline(Mock(), Mock(), TEST_CONFIG, client, 'cs')
    generator = pipeline.get_component('dmp_generator_component')
    assert isinstance(generator, DmpGeneratorComponent)
    assignment = SectionAssignment(
        id=uuid.uuid4(),
        title='Projects',
        assignments={
            UUID(uid('itemQ')): {
                'question_path': qp('ch.itemQ'),
                'question_title': 'Item',
                'question_text': 'Item text',
                'children': {},
            },
        },
    ).to_dict()
    result = await generator.run_async(
        replies=replies_model({'ch.itemQ': {'value': {'type': 'AnswerReply', 'value': 'yes'}}}),
        km=_km_fixture(),
        questionnaire_detail=_questionnaire_detail_fixture(),
        assignments=[assignment, assignment],
        include_cover_page=True,
    )
    assert '# Plán správy dat' in result['cover_page']
    assert '# Projects' in result['cover_page']
    assert 'Název projektu' in result['cover_page']
    assert generator.cover_page_renderer is not None
    assert generator.cover_page_renderer.definition.metadata.title.text == 'Plán správy dat'
    assert generator.cover_page_field_labels['funding'] == 'Financování'
    assert client.completion.await_count == 2
    for call in client.completion.await_args_list:
        messages = call.kwargs['messages']
        expected_language = 'Czech'
        assert messages[0]['content'] == TEST_CONFIG.dmp_generation.system_message.replace(
            '{language}', expected_language
        )


async def test_polishing_excludes_stored_cover_sections():
    from unittest.mock import AsyncMock

    from ai_document_plugin_service.ai.polishing.dmp_polisher_component import DmpPolisherComponent

    llm = AsyncMock()
    llm.polish_dmp.return_value = '# Body\n\nPolished'
    component = DmpPolisherComponent(llm, len(TEST_CONFIG.cover_definition.sections))
    template = TemplateContent(
        sections=[*TEST_CONFIG.cover_definition.sections, TemplateSection(title='Body')],
    )
    await component.run_async(markdown='# Body', template_data=template, include_cover_page=True)
    assert llm.polish_dmp.await_args.kwargs['structure_str'] == '# Body'
    assert template.sections[0] is TEST_CONFIG.cover_definition.sections[0]
    assert template.sections[-1].title == 'Body'


@pytest.mark.parametrize(
    ('instant', 'zone', 'expected'),
    [
        ('2026-10-07T23:30:00+00:00', 'Europe/Prague', '08.10.2026'),
        ('2026-01-07T23:30:00+00:00', 'Europe/Prague', '08.01.2026'),
        ('2026-10-07T01:30:00+00:00', 'America/New_York', '06.10.2026'),
    ],
)
async def test_generated_on_uses_browser_timezone(instant, zone, expected):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    result = await _component().run_async(
        replies={},
        km=_km_with_phase_fixture(),
        questionnaire_detail=_questionnaire_detail_fixture(),
        include_cover_page=True,
        assignments=[],
        created_at=datetime.fromisoformat(instant).astimezone(ZoneInfo(zone)),
    )
    assert expected in result['cover_page']


@pytest.mark.parametrize('unknown_id', [False, True])
async def test_short_sources_flow_through_generation_and_polishing(unknown_id: bool) -> None:
    from unittest.mock import AsyncMock

    from haystack import Pipeline

    from ai_document_plugin_service.ai.common.pipeline_runner import run_haystack_pipeline
    from ai_document_plugin_service.ai.common.source_ids import build_source_ids, restore_source_paths
    from ai_document_plugin_service.ai.polishing.dmp_polisher_component import DmpPolisherComponent

    source = 'q999' if unknown_id else 'q1'
    stub = StubGenerationLLM(f'<statement source="{source}">Stored data.</statement>')
    polisher = AsyncMock()
    polisher.polish_dmp.return_value = '# Body\n<statement source="q1">Polished data.</statement>'
    pipeline = Pipeline()
    pipeline.add_component('generate', _component(stub))
    pipeline.add_component('polish', DmpPolisherComponent(polisher))
    pipeline.add_component('cover', CoverPageComponent())
    pipeline.connect('generate.markdown', 'polish.markdown')
    pipeline.connect('generate.cover_page', 'cover.cover_page')
    pipeline.connect('polish.markdown', 'cover.markdown')
    replies = replies_model({'ch.itemQ': {'value': {'type': 'StringReply', 'value': 'Stored data'}}})
    source_ids = build_source_ids(replies)
    data = {
        'generate': {
            'replies': replies,
            'km': _km_fixture(),
            'source_ids': source_ids,
            'assignments': _serialize_assignments(
                [
                    SectionAssignment(
                        id=uuid.uuid4(),
                        title='Body',
                        assignments={
                            UUID(uid('itemQ')): {
                                'question_path': qp('ch.itemQ'),
                                'question_title': 'Item',
                                'question_text': 'Item text',
                                'children': {},
                            }
                        },
                    )
                ]
            ),
        }
    }
    if unknown_id:
        with pytest.raises(ExceptionGroup) as error:
            await run_haystack_pipeline(pipeline, data)
        assert isinstance(error.value.exceptions[0], ValueError)
        assert 'Unknown statement source IDs: q999' in str(error.value.exceptions[0])
        polisher.polish_dmp.assert_not_called()
        return
    result = await pipeline.run_async(data, include_outputs_from={'generate'})
    assert 'Source ID: q1' in stub.section_calls[0]
    item_path = str(p('ch.itemQ'))
    assert item_path not in stub.section_calls[0]
    assert polisher.polish_dmp.await_args.kwargs['markdown'] == (
        '# Body\n\n<statement source="q1">Stored data.</statement>'
    )
    assert f'<statement source="{item_path}">' in result['generate']['debug_markdown']
    assert restore_source_paths(result['cover']['markdown'], source_ids) == (
        f'# Body\n<statement source="{item_path}">Polished data.</statement>'
    )
