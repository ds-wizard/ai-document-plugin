"""Run the whole document generation from files, without the UI, DSW or the database, and record everything.

Example:
    uv run --env-file .env python evals/generation/run_generation.py \
        --questionnaire data/questionnaires/potato.json \
        --template data/templates/horizon-europe.json \
        --assignments data/assignments/potato-horizon-europe-gpt-120-b.json \
        --experiment potato
"""

import argparse
import asyncio
import json
import logging
import os
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from ai_document_plugin_service.ai.assignment.mappers import template_sections_to_records
from ai_document_plugin_service.ai.assignment.section_tree import collect_leaf_sections
from ai_document_plugin_service.ai.assignment.types import SectionQuestionPaths
from ai_document_plugin_service.ai.common.config import load_config
from ai_document_plugin_service.ai.common.llm_client import LLMCall, LLMClient
from ai_document_plugin_service.ai.common.types import TemplateContent
from ai_document_plugin_service.ai.persistence.assignment_loader_component import Loader
from ai_document_plugin_service.ai.persistence.assignment_saver_component import Saver
from ai_document_plugin_service.ai.run_pipeline import PipelineOutput, build_pipeline, run_pipeline
from ai_document_plugin_service.dsw.models import ProjectDetailQuestionnaireDTO
from ai_document_plugin_service.dsw.paths import QuestionPath

SERVICE_DIR = Path(__file__).resolve().parents[2]
RESULTS_DIR = SERVICE_DIR / 'data' / 'results' / 'generation'


class FileAssignments(Loader, Saver):
    def __init__(self, path: Path) -> None:
        self.question_paths: SectionQuestionPaths = {
            UUID(section_id): [QuestionPath.parse(question_path) for question_path in question_paths]
            for section_id, question_paths in _read_json(path)['question_paths'].items()
        }

    async def load(self, knowledge_model_uuid: UUID, template_uuid: UUID) -> SectionQuestionPaths:
        return self.question_paths

    async def save(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError('Every section has assignments, so there are none to save')


class CallRecorder:
    """Writes every LLM call to a file as soon as it ends, so a failed run keeps them."""

    def __init__(self, calls_dir: Path) -> None:
        self.calls_dir = calls_dir
        self.calls: list[dict[str, Any]] = []

    def record(self, call: LLMCall) -> None:
        usage = call.response.usage if call.response else None
        message = call.response.choices[0].message if call.response and call.response.choices else None
        extra = (message.model_extra or {}) if message else {}
        summary = {
            'file': f'{len(self.calls) + 1:03d}_{call.stage}_{call.req_id}.json',
            'stage': call.stage,
            'started_at': datetime.now(tz=UTC) - timedelta(seconds=call.duration_s),
            'wait_seconds': round(call.wait_s, 3),
            'duration_seconds': round(call.duration_s, 3),
            'input_tokens': usage.prompt_tokens if usage else None,
            'output_tokens': usage.completion_tokens if usage else None,
            'error': repr(call.error) if call.error else None,
        }
        self.calls.append(summary)
        details = {
            'parameters': {name: value for name, value in call.request.items() if name != 'messages'},
            'input': call.request['messages'],
            # The name of the field depends on the LLM server.
            'reasoning': extra.get('reasoning_content') or extra.get('reasoning'),
            'output': message.content if message else None,
            'usage': usage.model_dump() if usage else None,
        }
        _write_json(self.calls_dir / summary['file'], summary | details)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding='utf-8'))


def _write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding='utf-8')


def _load_questionnaire(path: Path) -> ProjectDetailQuestionnaireDTO:
    content = _read_json(path)
    # The document export of DSW keeps the name, phase and replies under "project", unlike its API.
    return ProjectDetailQuestionnaireDTO.model_validate(content | content.get('project', {}))


def _check_assignments(template: TemplateContent, question_paths: SectionQuestionPaths) -> None:
    leaves = collect_leaf_sections(template_sections_to_records(template.sections))
    missing = [leaf.title for leaf in leaves if leaf.id not in question_paths]
    if missing:
        raise SystemExit('No assignments for these sections:\n- ' + '\n- '.join(missing))


async def _generate(args: argparse.Namespace, recorder: CallRecorder) -> PipelineOutput:
    template = TemplateContent.model_validate(_read_json(args.template))
    assignments = FileAssignments(args.assignments)
    _check_assignments(template, assignments.question_paths)

    llm_client = LLMClient(uuid4(), on_call=recorder.record)
    llm_client.update_config(args.model, args.api_key, args.api_url, args.parallel_workers)
    pipeline = build_pipeline(
        loader=assignments,
        saver=assignments,
        config=load_config(str(args.config)),
        llm_client=llm_client,
        language=args.language,
    )
    return await run_pipeline(
        questionnaire=_load_questionnaire(args.questionnaire),
        template_uuid=uuid4(),
        template_data=template,
        tenant_uuid=llm_client.tenant_uuid,
        pipeline=pipeline,
        project_versions=[],
        on_progress=print,
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        '--experiment', required=True, help='Results go to data/results/generation/<experiment>/<start time>/.'
    )
    parser.add_argument(
        '--questionnaire', required=True, type=Path, help='JSON document export or questionnaire detail from DSW.'
    )
    parser.add_argument('--template', required=True, type=Path, help='Template content JSON ({"sections": [...]}).')
    parser.add_argument(
        '--assignments', required=True, type=Path, help='baseline.json of evals/assignments/run_partial_assignments.py.'
    )
    parser.add_argument('--language', default='en', help='Language of the document. Default: en.')
    parser.add_argument('--api-url', default=os.environ.get('LLM_API_URL', 'https://api.openai.com/v1'))
    parser.add_argument('--api-key', default=os.environ.get('LLM_API_KEY'), help='Default: LLM_API_KEY.')
    parser.add_argument('--model', default=os.environ.get('LLM_MODEL'), help='Default: LLM_MODEL.')
    parser.add_argument('--parallel-workers', type=int, default=int(os.environ.get('LLM_PARALLEL_WORKERS', '4')))
    parser.add_argument(
        '--config', type=Path, default=SERVICE_DIR / 'config.test.yaml', help='Service config; provides the prompts.'
    )
    args = parser.parse_args()
    if not args.api_key or not args.model:
        parser.error('set LLM_API_KEY and LLM_MODEL, or --api-key and --model')
    return args


def main() -> None:
    args = _parse_args()
    logging.basicConfig(level=logging.WARNING)
    started_at = datetime.now(tz=UTC)
    run_dir = RESULTS_DIR / args.experiment / started_at.strftime('%Y%m%dT%H%M%S.%f')
    recorder = CallRecorder(run_dir / 'calls')
    recorder.calls_dir.mkdir(parents=True)

    output = None
    started = time.perf_counter()
    try:
        output = asyncio.run(_generate(args, recorder))
        (run_dir / 'generated.md').write_text(output.dmp_pre_polished, encoding='utf-8')
        (run_dir / 'polished.md').write_text(output.markdown, encoding='utf-8')
    finally:
        summary = {
            'succeeded': output is not None,
            'arguments': vars(args) | {'api_key': '<redacted>'},
            'started_at': started_at,
            'duration_seconds': round(time.perf_counter() - started, 3),
            'steps': asdict(output.stats) if output else None,
            'calls': recorder.calls,
        }
        _write_json(run_dir / 'summary.json', summary)
        print(f'Results saved to {run_dir}')


if __name__ == '__main__':
    main()
