from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

from dsw_fixtures import km_model, qp

from ai_document_plugin_service.ai.assignment.assignment_component import AssignmentComponent
from ai_document_plugin_service.ai.assignment.compatibility_utils import (
    collect_leaf_question_paths,
    convert_mappings_to_assignment_tree_recursive,
)
from ai_document_plugin_service.ai.assignment.mappers import template_sections_to_records
from ai_document_plugin_service.ai.assignment.section_tree import collect_leaf_sections
from ai_document_plugin_service.ai.assignment.types import SectionQuestionPaths
from ai_document_plugin_service.ai.common.config import load_config
from ai_document_plugin_service.ai.common.types import TemplateContent
from ai_document_plugin_service.ai.knowledgemodel.parser_component import ParserComponent
from ai_document_plugin_service.ai.persistence.assignment_loader_component import AssignmentLoaderComponent, DBLoader
from ai_document_plugin_service.ai.persistence.assignment_saver_component import AssignmentSaverComponent
from ai_document_plugin_service.ai.persistence.database import PostgresDB, SectionAssignmentsContainer
from ai_document_plugin_service.ai.persistence.schema import create_persistence_schema

if TYPE_CHECKING:
    from sqlalchemy import Row

KM_JSON = {
    'chapterUuids': ['ch1'],
    'entities': {
        'chapters': {
            'ch1': {'uuid': 'ch1', 'title': 'Chapter 1', 'text': 'Chapter text', 'questionUuids': ['q1', 'q2']},
        },
        'questions': {
            'q1': {'uuid': 'q1', 'questionType': 'ValueQuestion', 'title': 'Question 1', 'text': 'Q1 text'},
            'q2': {'uuid': 'q2', 'questionType': 'ValueQuestion', 'title': 'Question 2', 'text': 'Q2 text'},
        },
        'answers': {},
        'choices': {},
    },
}
KM = km_model(KM_JSON)
RAW_TEMPLATE = {
    'sections': [
        {'title': 'Intro', 'content': 'Introduce the project.'},
        {
            'title': 'Parent',
            'content': 'Data handling.',
            'sections': [{'title': 'First child'}, {'title': 'Second child'}],
        },
    ],
}
TEMPLATE = TemplateContent.model_validate(RAW_TEMPLATE)


def _leaf_ids(template: TemplateContent) -> list[UUID]:
    return [leaf.id for leaf in collect_leaf_sections(template_sections_to_records(template.sections))]


def _generated_assignments():
    sections = template_sections_to_records(TEMPLATE.sections)
    intro, _first_child, second_child = collect_leaf_sections(sections)
    section_id_to_paths = {intro.id: [qp('ch1.q1')], second_child.id: [qp('ch1.q1'), qp('ch1.q2')]}
    return convert_mappings_to_assignment_tree_recursive(sections, section_id_to_paths, KM)


def test_leaf_question_paths_are_collected_by_section_id():
    intro, first_child, second_child = _leaf_ids(TEMPLATE)

    assert collect_leaf_question_paths(_generated_assignments()) == {
        intro: [qp('ch1.q1')],
        first_child: [],
        second_child: [qp('ch1.q1'), qp('ch1.q2')],
    }


def _loader(stored: SectionQuestionPaths | None) -> AssignmentLoaderComponent:
    now = datetime.now(tz=UTC)
    database = MagicMock()
    database.get_assignments = AsyncMock(
        return_value=None
        if stored is None
        else SectionAssignmentsContainer(question_paths=stored, created_at=now, updated_at=now),
    )
    return AssignmentLoaderComponent(DBLoader(database))


async def test_loader_returns_every_stored_section():
    stored = {uuid4(): [qp('ch1.q1')], uuid4(): []}

    result = await _loader(stored).run_async(uuid4(), uuid4())

    assert result == {'stored_question_paths': stored}


async def test_loader_without_stored_assignments_returns_nothing():
    result = await _loader(None).run_async(uuid4(), uuid4())

    assert result == {'stored_question_paths': {}}


def _assignment_component(llm_answer: dict[str, list[str]]) -> tuple[AssignmentComponent, AsyncMock]:
    config = load_config(str(Path(__file__).resolve().parents[2] / 'config.test.yaml'))
    llm = MagicMock()
    llm.get_max_workers.return_value = 1
    component = AssignmentComponent(llm, config)
    match_questions = AsyncMock(return_value=llm_answer)
    component.section_matcher.match_questions_to_sections = match_questions
    return component, match_questions


async def test_assignment_asks_for_all_leaves_but_only_updates_the_missing_ones():
    intro, first_child, second_child = _leaf_ids(TEMPLATE)
    questions = ParserComponent().run(KM)['data']
    # Sections are "Intro" ("A"), "First child" ("B") and "Second child" ("C"). The answers for the stored
    # "Intro" and "Second child" differ from what is stored and must not replace it.
    component, match_questions = _assignment_component({'1': ['B', 'C'], '2': ['A', 'B']})
    stale_section_id = uuid4()

    result = await component.run_async(
        questions,
        TEMPLATE,
        KM,
        # The stale section is no longer in the template and must be left out.
        stored_question_paths={
            intro: [qp('ch1.q1')],
            second_child: [qp('ch1.q1'), qp('ch1.q2')],
            stale_section_id: [qp('ch1.q2')],
        },
    )

    assert match_questions.await_args is not None
    sections_xml = match_questions.await_args.args[0]
    assert sections_xml.count(' id="') == 3
    assert result['has_new_assignments'] is True
    assert result['stats'] is not None
    assert collect_leaf_question_paths(result['assignments']) == {
        intro: [qp('ch1.q1')],
        first_child: [qp('ch1.q1'), qp('ch1.q2')],
        second_child: [qp('ch1.q1'), qp('ch1.q2')],
    }


async def test_assignment_makes_no_llm_calls_when_every_leaf_is_stored():
    questions = ParserComponent().run(KM)['data']
    stored = collect_leaf_question_paths(_generated_assignments())
    component, match_questions = _assignment_component({})

    result = await component.run_async(questions, TEMPLATE, KM, stored_question_paths=stored)

    match_questions.assert_not_awaited()
    assert result['has_new_assignments'] is False
    assert result['stats'] is None
    assert collect_leaf_question_paths(result['assignments']) == stored


async def test_saver_skips_the_write_when_nothing_new_was_assigned():
    saver = MagicMock()
    saver.save = AsyncMock()
    generated = _generated_assignments()

    result = await AssignmentSaverComponent(saver).run_async(
        uuid4(), 'Model', '1', uuid4(), uuid4(), generated, has_new_assignments=False
    )

    saver.save.assert_not_awaited()
    assert result == {'assignments': [assignment.to_dict() for assignment in generated]}


def _database_with_recorded_statements(monkeypatch) -> tuple[PostgresDB, SimpleNamespace]:
    database = PostgresDB.__new__(PostgresDB)
    schema = create_persistence_schema('test')
    database.schema_name = 'test'
    database.assignment_table = schema.assignment_table
    database.assignment_section_table = schema.assignment_section_table
    database._ensure_schema = AsyncMock()
    connection = SimpleNamespace(execute=AsyncMock())

    @asynccontextmanager
    async def connect():
        yield connection

    @asynccontextmanager
    async def transaction():
        yield

    monkeypatch.setattr(database, '_connect', connect)
    monkeypatch.setattr(database, 'transaction', transaction)
    return database, connection


async def test_save_assignments_replaces_section_rows_with_one_row_per_section_id(monkeypatch):
    database, connection = _database_with_recorded_statements(monkeypatch)
    knowledge_model_uuid = uuid4()
    template_uuid = uuid4()
    first_section, second_section = uuid4(), uuid4()

    await database.save_assignments(
        knowledge_model_uuid,
        'Model',
        '1',
        {first_section: [qp('ch1.q1')], second_section: []},
        template_uuid,
    )

    upsert, delete, insert = connection.execute.await_args_list
    assert upsert.args[0].table is database.assignment_table
    assert delete.args[0].compile().params == {
        'knowledge_model_uuid_1': knowledge_model_uuid,
        'template_uuid_1': template_uuid,
    }
    assert insert.args[0].table is database.assignment_section_table
    assert insert.args[1] == [
        {
            'knowledge_model_uuid': knowledge_model_uuid,
            'template_uuid': template_uuid,
            'section_id': first_section,
            'question_paths': [str(qp('ch1.q1'))],
        },
        {
            'knowledge_model_uuid': knowledge_model_uuid,
            'template_uuid': template_uuid,
            'section_id': second_section,
            'question_paths': [],
        },
    ]


def test_stored_question_paths_are_read_as_paths_and_invalid_ones_are_skipped(caplog):
    section_id = uuid4()
    now = datetime.now(tz=UTC)
    # Rows read like the database rows they stand for.
    row = cast('Row', SimpleNamespace(created_at=now, updated_at=now))
    section_row = cast(
        'Row', SimpleNamespace(section_id=section_id, question_paths=[str(qp('ch1.q1.*.q2')), 'ch1.not-a-uuid'])
    )

    container = SectionAssignmentsContainer.from_rows(row, [section_row])

    assert container.question_paths == {section_id: [qp('ch1.q1.*.q2')]}
    assert [record.question_path for record in caplog.records] == ['ch1.not-a-uuid']


async def test_save_assignments_without_sections_only_removes_stored_ones(monkeypatch):
    database, connection = _database_with_recorded_statements(monkeypatch)

    await database.save_assignments(uuid4(), 'Model', '1', {}, uuid4())

    _upsert, delete = connection.execute.await_args_list
    assert delete.args[0].table is database.assignment_section_table
