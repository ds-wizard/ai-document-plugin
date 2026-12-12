from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from dsw_fixtures import questionnaire_detail, reply
from haystack import Pipeline

from ai_document_plugin_service.ai.common.source_ids import build_source_ids
from ai_document_plugin_service.ai.common.types import TemplateContent
from ai_document_plugin_service.ai.run_pipeline import run_pipeline


async def test_run_pipeline_passes_typed_template_to_components(monkeypatch):
    class StopPipeline(Exception):
        pass

    runner = AsyncMock(side_effect=StopPipeline)
    monkeypatch.setattr('ai_document_plugin_service.ai.run_pipeline.run_haystack_pipeline', runner)
    client = AsyncMock()
    client.get_questionnaire_detail.return_value = questionnaire_detail()
    raw = {'description': 'Metadata', 'sections': [{'title': 'Parent', 'sections': [{'title': 'Child'}]}]}
    template = TemplateContent.model_validate(raw)

    with pytest.raises(StopPipeline):
        await run_pipeline(
            questionnaire_uuid=uuid4(),
            template_uuid=uuid4(),
            template_data=template,
            tenant_uuid=uuid4(),
            pipeline=Pipeline(),
            dsw_client=client,
            project_versions=[],
        )

    assert runner.await_args is not None
    data = runner.await_args.kwargs['data']
    for name in ('assignment_component', 'dmp_polisher_component'):
        assert data[name]['template_data'] is template
    assert template.model_dump(mode='json', exclude_unset=True) == raw


async def test_pipeline_restores_sources_in_final_cover_and_pre_polished_outputs(monkeypatch):
    detail = questionnaire_detail(
        replies={'ch.list.item2.q': reply('StringReply', 'Two'), 'ch.list.item1.q': reply('StringReply', 'One')}
    )
    source_ids = build_source_ids(detail.replies)
    path_of = {source_id: str(path) for path, source_id in source_ids.items()}
    runner = AsyncMock(
        return_value={
            'dmp_generator_component': {'markdown': '<statement source="q1">Before.</statement>'},
            'cover_page_component': {
                'markdown': '# Cover\n<statement source="q2">Project.</statement>\n\n'
                '# Body\n<statement source="q1 q2">Combined.</statement>',
            },
        }
    )
    monkeypatch.setattr('ai_document_plugin_service.ai.run_pipeline.run_haystack_pipeline', runner)
    client = AsyncMock()
    client.get_questionnaire_detail.return_value = detail
    result = await run_pipeline(
        questionnaire_uuid=uuid4(),
        template_uuid=uuid4(),
        template_data=TemplateContent.model_validate({'sections': []}),
        tenant_uuid=uuid4(),
        pipeline=Pipeline(),
        dsw_client=client,
        project_versions=[],
    )
    assert runner.await_args is not None
    assert runner.await_args.kwargs['data']['dmp_generator_component']['source_ids'] == source_ids
    assert result.dmp_pre_polished == f'<statement source="{path_of["q1"]}">Before.</statement>'
    assert result.markdown == (
        f'# Cover\n<statement source="{path_of["q2"]}">Project.</statement>\n\n'
        f'# Body\n<statement source="{path_of["q1"]} {path_of["q2"]}">Combined.</statement>'
    )
