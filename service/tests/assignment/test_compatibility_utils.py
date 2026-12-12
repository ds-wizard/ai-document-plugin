import json
import pathlib
import uuid
from typing import Any

from dsw_fixtures import km_model, name, names, qp

from ai_document_plugin_service.ai.assignment.compatibility_utils import (
    convert_mappings_to_assignment_tree_recursive,
    expand_assignment_paths,
)
from ai_document_plugin_service.ai.assignment.types import AssignmentTree, SectionAssignment, SectionRecord
from ai_document_plugin_service.ai.common.types import TemplateSection
from ai_document_plugin_service.dsw.models import KnowledgeModel
from ai_document_plugin_service.dsw.paths import QuestionPath


def _km_fixture() -> KnowledgeModel:
    return km_model(
        {
            'entities': {
                'chapters': {
                    'ch1': {'title': 'Chapter 1', 'text': 'Chapter text'},
                },
                'questions': {
                    'q1': {'questionType': 'ListQuestion', 'title': 'Question 1', 'text': 'Q1 text'},
                    'q2': {'questionType': 'ValueQuestion', 'title': 'Question 2', 'text': 'Q2 text'},
                    'itemQ': {'questionType': 'ValueQuestion', 'title': 'Item question', 'text': 'Item text'},
                },
                'answers': {
                    'ans1': {'label': 'Yes'},
                },
            }
        }
    )


def named(tree: AssignmentTree | None) -> dict[str, Any]:
    """The tree with names in place of UUIDs, in its keys and paths."""
    assert tree is not None
    return {
        name(key): {
            **node,
            'question_path': names(node['question_path']),
            'children': named(node.get('children', {})),
        }
        for key, node in tree.items()
    }


def test_expand_assignment_paths_builds_nested_tree() -> None:
    km = _km_fixture()
    mappings = [qp('ch1.q1'), qp('ch1.q2')]

    out = named(expand_assignment_paths(mappings, km))

    assert 'ch1' in out
    assert 'q1' in out['ch1']['children']
    assert 'q2' in out['ch1']['children']
    assert out['ch1']['children']['q1']['include'] is True
    assert out['ch1']['children']['q2']['include'] is True


def test_expand_assignment_paths_handles_list_wildcard_segment() -> None:
    km = _km_fixture()
    mappings = [qp('ch1.q1.*.itemQ')]

    out = named(expand_assignment_paths(mappings, km))

    assert out['ch1']['children']['q1']['children']['itemQ']['include'] is True
    assert out['ch1']['children']['q1']['children']['itemQ']['question_path'] == 'ch1.q1.*.itemQ'


def test_expand_assignment_paths_skips_paths_missing_from_km(caplog) -> None:
    km = _km_fixture()
    missing_paths = [qp('ch1.unknown'), qp('unknown.q1'), qp('ch1.q1.unknown.q2'), qp('ch1.q1.ans1')]

    out = named(expand_assignment_paths([*missing_paths, qp('ch1.q2')], km))

    assert list(out['ch1']['children']) == ['q2']
    assert [record.question_path for record in caplog.records] == [str(path) for path in missing_paths]


def test_convert_mappings_to_assignment_tree_maps_paths_into_leaf_sections() -> None:
    km = _km_fixture()
    sections = [
        SectionRecord(id=uuid.uuid4(), title='Data', section=TemplateSection(title='Data', content='Section data')),
        SectionRecord(
            id=uuid.uuid4(), title='Methods', section=TemplateSection(title='Methods', content='Section methods')
        ),
    ]
    data_id = sections[0].id
    methods_id = sections[1].id

    section_id_to_paths = {
        data_id: [qp('ch1.q1'), qp('ch1.q2')],
        methods_id: [qp('ch1.q2')],
    }

    assignments = convert_mappings_to_assignment_tree_recursive(sections, section_id_to_paths, km)
    by_title = {node.title: node.assignments for node in assignments}
    data_assignments = named(by_title['Data'])
    methods_assignments = named(by_title['Methods'])

    assert 'ch1' in data_assignments
    assert 'q1' in data_assignments['ch1']['children']
    assert 'q2' in data_assignments['ch1']['children']
    assert 'q2' in methods_assignments['ch1']['children']


def test_convert_mappings_keeps_duplicate_titled_leaves_distinct() -> None:
    km = _km_fixture()
    sections = [
        SectionRecord(
            id=uuid.uuid4(),
            title='Parent A',
            section=TemplateSection(title='Parent A'),
            children=[
                SectionRecord(
                    id=uuid.uuid4(),
                    title='Description',
                    section=TemplateSection(title='Description', content='Alpha desc'),
                )
            ],
        ),
        SectionRecord(
            id=uuid.uuid4(),
            title='Parent B',
            section=TemplateSection(title='Parent B'),
            children=[
                SectionRecord(
                    id=uuid.uuid4(),
                    title='Description',
                    section=TemplateSection(title='Description', content='Beta desc'),
                )
            ],
        ),
    ]
    parent_a_children = sections[0].children
    parent_b_children = sections[1].children
    assert parent_a_children is not None
    assert parent_b_children is not None
    desc_a_id = parent_a_children[0].id
    desc_b_id = parent_b_children[0].id
    assert desc_a_id != desc_b_id

    section_id_to_paths = {
        desc_a_id: [qp('ch1.q1')],
        desc_b_id: [qp('ch1.q2')],
    }

    assignments = convert_mappings_to_assignment_tree_recursive(sections, section_id_to_paths, km)
    leaves_by_id = {leaf.id: leaf for parent in assignments for leaf in (parent.children or [])}

    desc_a = leaves_by_id[desc_a_id]
    desc_b = leaves_by_id[desc_b_id]

    assert desc_a.title == 'Description'
    assert desc_b.title == 'Description'
    assert 'q1' in named(desc_a.assignments)['ch1']['children']
    assert 'q2' not in named(desc_a.assignments)['ch1']['children']
    assert 'q2' in named(desc_b.assignments)['ch1']['children']
    assert 'q1' not in named(desc_b.assignments)['ch1']['children']


def test_convert_mappings_real_km():
    resource_path = pathlib.Path(__file__).resolve().parent / '../resources/dsw_root_km.json.json'
    with resource_path.open(encoding='utf-8', mode='r') as f:
        km = KnowledgeModel.model_validate(json.load(f))

    dmp_section_id = uuid.uuid4()
    project_section_id = uuid.uuid4()
    sections = [
        SectionRecord(
            id=dmp_section_id,
            title='Data management plan',
            section=TemplateSection(title='Data management plan'),
            children=[
                SectionRecord(
                    id=project_section_id,
                    title='Project',
                    section=TemplateSection(title='Project'),
                    children=None,
                ),
            ],
        )
    ]
    section_id_to_paths = {
        project_section_id: [
            QuestionPath.parse(
                '1e85da40-bbfc-4180-903e-6c569ed2da38.c3dabaaf-c946-4a0d-889c-ede966f97667.*.f0ef08fd-d733-465c-bc66-5de0b826c41b'
            )
        ]
    }

    mappings = convert_mappings_to_assignment_tree_recursive(sections, section_id_to_paths, km)
    sec_dmp = mappings[0]
    assert sec_dmp.assignments is None
    assert sec_dmp.children is not None
    sec_project: SectionAssignment = sec_dmp.children[0]
    assert sec_project.children is None
    assert sec_project.assignments is not None
    assert len(sec_project.assignments) > 0
    administrative_info = next(iter(sec_project.assignments.values()))
    assert administrative_info['question_title'] == 'Administrative information'

    # Research Project
    research_proj_key = next(iter(administrative_info['children']))
    assert research_proj_key == uuid.UUID('c3dabaaf-c946-4a0d-889c-ede966f97667')
    research_proj = administrative_info['children'][research_proj_key]
    assert research_proj['question_title'] == 'Research Project(s)'

    # Project name
    proj_name_key = next(iter(research_proj['children']))
    assert proj_name_key == uuid.UUID('f0ef08fd-d733-465c-bc66-5de0b826c41b')
    proj_name = research_proj['children'][proj_name_key]
    assert proj_name['question_title'] == 'Project name'
