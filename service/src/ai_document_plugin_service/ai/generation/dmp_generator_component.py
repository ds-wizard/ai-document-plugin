import asyncio
import logging
import math
import time
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypedDict
from uuid import UUID

import pandas as pd
from haystack import component

from ai_document_plugin_service.ai.assignment.types import (
    AssignmentQuestionNode,
    AssignmentTree,
    SerializedSectionAssignment,
)
from ai_document_plugin_service.ai.common.progress import progress_percent
from ai_document_plugin_service.ai.common.source_ids import (
    build_source_ids,
    restore_source_paths,
)
from ai_document_plugin_service.ai.common.types import AssignmentStats
from ai_document_plugin_service.ai.generation.llm import (
    GenerationLLM,
)
from ai_document_plugin_service.ai.knowledgemodel.km_lookup import question_at
from ai_document_plugin_service.ai.knowledgemodel.reachable_replies import reachable_replies
from ai_document_plugin_service.ai.knowledgemodel.reply_text import parse_answer
from ai_document_plugin_service.cover_page.cover_page_renderer import CoverPageRenderer
from ai_document_plugin_service.cover_page.cover_page_resolvers import CoverDataSources
from ai_document_plugin_service.dsw.models import (
    KnowledgeModel,
    ProjectDetailQuestionnaireDTO,
    ProjectVersionList,
    Reply,
)
from ai_document_plugin_service.dsw.paths import QuestionPath, ReplyPath

logger = logging.getLogger(__name__)

# From this depth, include all neighbouring replies at level in prompt (not just those in questions)
DEPTH_INCLUDE_ALL_ANSWERS = 2


class DmpGeneratorComponentResult(TypedDict):
    markdown: str
    debug_markdown: str
    cover_page: str
    stats: AssignmentStats


@dataclass(frozen=True)
class MatchedQuestion:
    """A question of a section with its reply and the matches below it."""

    path: ReplyPath
    title: str
    text: str | None
    reply: str | None
    children: list['Match'] = field(default_factory=list)
    # Not assigned to the section, but added for its reply next to an assigned question.
    synthetic: bool = False


@dataclass(frozen=True)
class MatchedItem:
    """The matches of one item of a list question."""

    children: list['Match']


type Match = MatchedQuestion | MatchedItem


class SourceQuestionRow(TypedDict):
    """A row of the debug table of the questions a section was generated from."""

    section: str
    question_path: ReplyPath
    question_title: str
    question_text: str
    has_reply: bool
    reply: str


@dataclass
class _ScheduledSection:
    heading: str
    leaf_coro: Coroutine[Any, Any, tuple[str, str]] | None = None
    result: tuple[str, str] | None = None
    children: list['_ScheduledSection'] = field(default_factory=list)
    no_data: bool = False


@component
class DmpGeneratorComponent:
    def __init__(
        self,
        dmp_generator_llm: GenerationLLM,
        cover_page_llm: GenerationLLM,
        cover_page_field_labels: dict[str, str],
        cover_page_generation_prompt: str = '',
        cover_page_renderer: CoverPageRenderer | None = None,
    ) -> None:
        self.dmp_generator_llm = dmp_generator_llm
        self.cover_page_generation_prompt = cover_page_generation_prompt
        self.cover_page_llm = cover_page_llm
        self.cover_page_field_labels = dict(cover_page_field_labels)
        self.cover_page_renderer = cover_page_renderer

    @component.output_types(markdown=str, debug_markdown=str, cover_page=str, stats=AssignmentStats)
    async def run_async(
        self,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        questionnaire_detail: ProjectDetailQuestionnaireDTO | None = None,
        project_versions: list[ProjectVersionList] | None = None,
        *,
        include_cover_page: bool = False,
        created_at: datetime | None = None,
        assignments: list[SerializedSectionAssignment] | None = None,
        source_ids: dict[ReplyPath, str] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> DmpGeneratorComponentResult:
        created_at = created_at or datetime.now(tz=UTC)
        started = time.perf_counter()
        """Generate full DMP markdown from nested assignments tree.

        Returns (markdown, debug_markdown, stats). Use markdown for the polished DMP;
        debug_markdown includes source-question tables for debugging.
        """
        logger.debug('Step 2: Generating DMP markdown...')
        document_assignments = assignments or []
        cover_page_section_count = (
            len(self.cover_page_renderer.definition.sections)
            if include_cover_page and self.cover_page_renderer is not None
            else 0
        )
        cover_page_assignments = document_assignments[:cover_page_section_count]
        document_assignments = document_assignments[cover_page_section_count:]
        replies = reachable_replies(km, replies)
        source_ids = source_ids if source_ids is not None else build_source_ids(replies)
        logger.info(
            'Starting DMP generation',
            extra={
                'assignment_count': len(document_assignments),
                'reply_count': len(replies),
            },
        )

        stats = AssignmentStats()
        cover_page_instruction = self.cover_page_generation_prompt
        if include_cover_page or cover_page_assignments:
            field_labels = '\n'.join(self.cover_page_field_labels.values())
            cover_page_instruction += (
                '\n\nUse these field labels, translated into the output language:\n'
                + field_labels
                + '\nPreserve the original project names in subsection headings.'
            )
        max_workers = self.dmp_generator_llm.get_max_workers()
        scheduled_sections = [
            self._schedule_section(
                node=node,
                depth=0,
                replies=replies,
                km=km,
                llm=self.dmp_generator_llm,
                source_ids=source_ids,
                stats=stats,
            )
            for node in document_assignments
        ]
        cover_page_sections = [
            self._schedule_section(
                node=assignment,
                depth=0,
                replies=replies,
                km=km,
                llm=self.cover_page_llm,
                source_ids=source_ids,
                stats=stats,
                generation_instruction=cover_page_instruction,
            )
            for assignment in cover_page_assignments
        ]
        leaf_sections: list[_ScheduledSection] = []
        for scheduled in scheduled_sections:
            self._collect_leaf_sections(scheduled, leaf_sections)
        for cover_page_section in cover_page_sections:
            self._collect_leaf_sections(cover_page_section, leaf_sections)

        await self._generate_sections(leaf_sections, max_workers, on_progress)

        parts = [self._render_scheduled_section(scheduled) for scheduled in scheduled_sections]
        markdown = '\n\n'.join([s for s, _ in parts])
        debug_markdown = '\n\n'.join([d for _, d in parts])
        cover_page = ''
        if include_cover_page and questionnaire_detail is not None:
            if self.cover_page_renderer is None:
                msg = 'Cover page renderer is required when cover page inclusion is enabled'
                raise RuntimeError(msg)
            cover_page = self.cover_page_renderer.render(
                CoverDataSources(
                    questionnaire_detail=questionnaire_detail,
                    knowledge_model=km,
                    project_versions=project_versions or [],
                    generated_on=created_at.date(),
                ),
            )
        if cover_page_sections:
            cover_page_parts = [self._render_scheduled_section(section) for section in cover_page_sections]
            cover_page_markdown = '\n\n'.join(markdown for markdown, _ in cover_page_parts)
            cover_page_debug_markdown = '\n\n'.join(debug_markdown for _, debug_markdown in cover_page_parts)
            cover_page = f'{cover_page}\n\n{cover_page_markdown}'
            debug_markdown = f'{cover_page_debug_markdown}\n\n{debug_markdown}'
        logger.info(
            'Prepared cover page',
            extra={
                'include_cover_page': include_cover_page,
                'cover_page_length': len(cover_page),
                'cover_page_assignment_count': len(cover_page_assignments),
            },
        )
        logger.info(
            'Completed DMP generation',
            extra={
                'leaf_section_count': len(leaf_sections),
                'markdown_length': len(markdown),
                'debug_markdown_length': len(debug_markdown),
                'llm_call_count': stats.total_calls,
            },
        )
        stats.set_duration_ms(round((time.perf_counter() - started) * 1000, 3))
        return {
            'markdown': markdown,
            'debug_markdown': debug_markdown,
            'cover_page': cover_page,
            'stats': stats,
        }

    async def _generate_sections(
        self, leaf_sections: list[_ScheduledSection], max_workers: int, on_progress: Callable[[str], None] | None
    ) -> None:
        total_sections = len(leaf_sections)
        logger.info(
            'Prepared leaf sections for DMP generation',
            extra={'leaf_section_count': total_sections, 'max_workers': max_workers},
        )
        section_semaphore = asyncio.Semaphore(max_workers)
        try:
            # The group owns section jobs; as_completed only reports their progress.
            async with asyncio.TaskGroup() as group:
                tasks = [
                    group.create_task(self._execute_leaf_section(section, section_semaphore))
                    for section in leaf_sections
                ]
                for i, task in enumerate(asyncio.as_completed(tasks), start=1):
                    await task
                    logger.info(
                        'Generating sections progress',
                        extra={
                            'completed_sections': i,
                            'total_sections': total_sections,
                            'progress_percent': progress_percent(i, total_sections),
                            'max_workers': max_workers,
                        },
                    )
                    if on_progress is not None:
                        on_progress(
                            f'Writing DMP sections ({progress_percent(i, total_sections)}%)',
                        )
        finally:
            # Sections waiting for a slot may never have awaited their prepared coroutine.
            for section in leaf_sections:
                if section.leaf_coro is not None:
                    section.leaf_coro.close()

    @component.output_types(markdown=str, debug_markdown=str, cover_page=str, stats=AssignmentStats)
    def run(
        self,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        questionnaire_detail: ProjectDetailQuestionnaireDTO | None = None,
        project_versions: list[ProjectVersionList] | None = None,
        *,
        include_cover_page: bool = False,
        created_at: datetime | None = None,
        assignments: list[SerializedSectionAssignment] | None = None,
        source_ids: dict[ReplyPath, str] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> DmpGeneratorComponentResult:
        """Async-only component; the sync pipeline entrypoint is intentionally unsupported."""
        msg = f'{type(self).__name__} is async-only; use run_async() / Pipeline.run_async()'
        raise NotImplementedError(
            msg,
        )

    @staticmethod
    def _get_reply_keys_at_level(replies: Iterable[ReplyPath], prefix: ReplyPath) -> list[ReplyPath]:
        """Return reply keys that are prefix + exactly one more segment (neighbouring replies)."""
        return [key for key in replies if len(key) == len(prefix) + 1 and key.is_within(prefix)]

    @staticmethod
    def get_wildcard_uuids(template: QuestionPath, paths: Iterable[ReplyPath]) -> list[UUID]:
        """The items that fill the first ``*`` of *template* in the *paths* it stands for."""
        return template.first_wildcard_items(paths)

    @staticmethod
    def is_multianswer_question(path: QuestionPath) -> bool:
        """Checks if the current path contains *."""
        return path.has_wildcard

    @staticmethod
    def get_question_path(question: AssignmentQuestionNode, override_uuids: list[UUID]) -> QuestionPath:
        """Gets question_path from question, overrides wildcards with uuids."""
        return question['question_path'].fill(override_uuids)

    def match_replies_selection(
        self,
        questions: AssignmentTree,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        depth: int = 0,
        override_uuids: list[UUID] | None = None,
    ) -> list[Match]:
        """Recursively match questionnaire replies to the assigned question tree.

        The assignment tree stores question paths with ``*`` wildcards for list
        (ItemListReply) questions — e.g. ``ch.listQ.*.itemQ``.  The *replies* dict
        uses fully-resolved paths with concrete UUIDs — e.g.
        ``ch.listQ.uuid1.itemQ``.  This function bridges the two representations
        by progressively replacing each ``*`` with every UUID that appears in
        *replies*, then looking up the actual reply value.

        Args:
            questions: The assigned questions keyed by question UUID. Each has
                ``question_path`` (may contain ``*``) and ``children`` (a tree of
                the same shape).
            replies: Flat dict of all questionnaire replies keyed by
                fully-resolved path (no wildcards).
            km: The knowledge model of the questionnaire.
            depth: Current recursion depth (0 = top-level assigned questions).
            override_uuids: Accumulated list of concrete UUIDs that replace
                successive ``*`` wildcards as we recurse into list questions.

        Returns:
            The matches, each a ``MatchedQuestion`` or a ``MatchedItem`` (grouping
            one list item's matches). Only matches with a reply somewhere in their
            subtree are kept, so the list is empty when the subtree has no reply.

        Dispatch logic:
            If the (partially resolved) path of the first question still contains
            a ``*``, all questions at this level are list questions and we call
            ``handle_multi_replies``.  Otherwise we call ``handle_single_reply``.

        """
        if override_uuids is None:
            override_uuids = []
        if len(questions) == 0:
            return []
        if self.is_multianswer_question(
            self.get_question_path(next(iter(questions.values())), override_uuids),
        ):
            return self.handle_multi_replies(
                questions,
                replies,
                km,
                depth,
                override_uuids,
            )
        return self.handle_single_reply(
            questions,
            replies,
            km,
            depth,
            override_uuids,
        )

    def handle_multi_replies(
        self,
        questions: AssignmentTree,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        depth: int,
        override_uuids: list[UUID],
    ) -> list[Match]:
        """Handle list (ItemListReply) questions whose path still contains a ``*``.

        A list question lets the user create multiple items (e.g. "add another
        dataset").  In the reply paths the ``*`` is replaced by the item's UUID,
        so the same question template appears once per item::

            template path:  ch.datasets.*.datasetName
            reply paths:    ch.datasets.uuid1.datasetName
                            ch.datasets.uuid2.datasetName

        This function finds every UUID that fills the next ``*`` by scanning
        *replies* keys, then recursively calls ``match_replies_selection`` for
        each UUID (appending it to *override_uuids* so the ``*`` is resolved).
        Each UUID's results are wrapped in a ``MatchedItem`` that groups that
        item's matches together.  Items without any answered children are
        silently dropped.
        """
        result_items: list[Match] = []
        for uuid in self.get_wildcard_uuids(
            self.get_question_path(next(iter(questions.values())), override_uuids),
            replies.keys(),
        ):
            children = self.match_replies_selection(
                questions,
                replies,
                km,
                depth + 1,
                [*override_uuids, uuid],
            )
            if children:
                result_items.append(MatchedItem(children))
        return result_items

    def handle_single_reply(
        self,
        questions: AssignmentTree,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        depth: int,
        override_uuids: list[UUID],
    ) -> list[Match]:
        """Handle questions whose path is fully resolved (no remaining ``*``).

        Iterates over each assigned question at this level, resolves its path,
        looks up the reply in *replies*, and recurses into its children.  A
        question is included in the output only if it has a direct reply **or**
        at least one answered child.

        Neighbouring-reply enrichment (depth >= ``DEPTH_INCLUDE_ALL_ANSWERS``):
            At deeper levels the assignment may not have explicitly listed every
            sibling question, but their replies can still provide useful context
            for the LLM.  When ``depth >= 2`` this function scans *replies* for
            any keys at the same path level (same parent prefix, one more
            segment) that weren't already covered by the assigned questions.
            For each such "neighbouring" reply a synthetic question item is
            created from the knowledge model and appended to the result.

        Raises:
            RuntimeError: If a multi-answer question appears in a single-answer branch.
        """
        result_items: list[Match] = []
        question_paths_covered: set[ReplyPath] = set()

        for item in questions.values():
            question_path = self.get_question_path(item, override_uuids)
            if self.is_multianswer_question(question_path):
                msg = 'There is multianswer question among non-multianswer questions at path'
                raise RuntimeError(msg, str(question_path))
            reply_path = question_path.reply_path()
            question_paths_covered.add(reply_path)
            match = self._build_single_question_result(
                item=item,
                question_path=reply_path,
                replies=replies,
                km=km,
                depth=depth,
                override_uuids=override_uuids,
            )
            if match.reply is not None or match.children:
                result_items.append(match)

        # From depth 2: include all neighbouring replies (parent path + any uuid)
        if depth >= DEPTH_INCLUDE_ALL_ANSWERS:
            result_items.extend(
                self._collect_neighbouring_reply_items(
                    questions=questions,
                    replies=replies,
                    km=km,
                    override_uuids=override_uuids,
                    question_paths_covered=question_paths_covered,
                )
            )

        return result_items

    def _build_single_question_result(
        self,
        item: AssignmentQuestionNode,
        question_path: ReplyPath,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        depth: int,
        override_uuids: list[UUID],
    ) -> MatchedQuestion:
        """The match of one question, with the matches of its children."""
        reply = replies.get(question_path)
        return MatchedQuestion(
            path=question_path,
            title=item['question_title'],
            text=item['question_text'],
            reply=parse_answer(reply.value, km, replies=replies, question_path=question_path)
            if reply is not None
            else None,
            children=self.match_replies_selection(
                item['children'],
                replies,
                km,
                depth + 1,
                override_uuids,
            ),
        )

    def _get_neighbour_prefix(
        self,
        questions: AssignmentTree,
        override_uuids: list[UUID],
    ) -> ReplyPath:
        """Derive the parent path shared by all questions at this level."""
        first_q = next(iter(questions.values()))
        first_path = self.get_question_path(first_q, override_uuids).reply_path()
        if len(first_path) > 1:
            return first_path.parent
        if override_uuids:
            return ReplyPath(tuple(override_uuids))
        return ReplyPath()

    def _collect_neighbouring_reply_items(
        self,
        questions: AssignmentTree,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        override_uuids: list[UUID],
        question_paths_covered: set[ReplyPath],
    ) -> list[Match]:
        """Create synthetic items for replies at the same level not explicitly assigned."""
        prefix = self._get_neighbour_prefix(questions, override_uuids)
        keys_at_level = self._get_reply_keys_at_level(replies, prefix)
        synthetic_items: list[Match] = []
        for key in keys_at_level:
            if key in question_paths_covered:
                continue
            synthetic = self._build_synthetic_question_item(key, replies, km)
            if synthetic is not None:
                synthetic_items.append(synthetic)
        return synthetic_items

    @staticmethod
    def _build_synthetic_question_item(
        key: ReplyPath,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
    ) -> MatchedQuestion | None:
        """Create a match for a reply that was not part of the original assignment.

        Returns ``None`` if the reply is empty, unparseable, or the question UUID
        is missing from the knowledge model.
        """
        reply = replies.get(key)
        if reply is None:
            return None
        parsed = parse_answer(reply.value, km, replies=replies, question_path=key)
        if parsed is None or not parsed.strip():
            return None
        question = question_at(km, key)
        if question is None:
            logger.debug('Question of %s not found in the KM', key)
            return None
        return MatchedQuestion(path=key, title=question.title, text=question.text, reply=parsed, synthetic=True)

    @staticmethod
    def sanitize(text: str | None) -> str | None:
        """Replace newlines with spaces, pass through ``None`` unchanged."""
        if text is None:
            return None
        return text.replace('\n', ' ')

    @staticmethod
    def _sanitize_table_cell(text: object | None) -> str:
        """Sanitize text for use in a markdown table cell (avoid breaking rows/columns)."""
        if text is None:
            return ''
        if isinstance(text, float) and math.isnan(text):
            return ''
        s = str(text)
        s = s.replace('\r\n', ' ').replace('\n', ' ').replace('\r', ' ')
        s = s.replace('|', '&#124;')  # pipe would break column
        return s.strip()

    def construct_chapter_prompt(
        self,
        chapter_name: str,
        replies: list[Match],
        source_ids: dict[ReplyPath, str],
    ) -> str | None:
        """Build the LLM user prompt for one section from its matched question/answer tree.

        Returns ``None`` when there are no replies to include.
        """
        if len(replies) == 0:
            return None

        def construct_question_answers(question: Match, level: int) -> str:
            if isinstance(question, MatchedItem):
                groups = [construct_question_answers(q, level + 1) for q in question.children]
                return '\t' * level + 'SUBQUESTIONS GROUP: \n' + ''.join(groups)
            result = ('\t' * level) + ' - Question: ' + (self.sanitize(question.title) or '') + '\n'
            source_id = source_ids.get(question.path)
            if source_id is not None and question.reply is not None:
                result += ('\t' * level) + '   Source ID: ' + source_id + '\n'
            if question.reply is not None:
                result += ('\t' * level) + '   Answer: ' + question.reply + '\n'
            for child in question.children:
                result += construct_question_answers(child, level + 1)
            return result

        system_prompt = 'Chapter name: ' + chapter_name + '\n'
        system_prompt += 'Questions and answers: \n'
        qs = [construct_question_answers(q, 0) for q in replies]
        return system_prompt + '\n'.join(qs) + '\n'

    @staticmethod
    def _heading(depth: int, title: str) -> str:
        """Markdown heading with # count based on depth (depth 0 -> #, depth 1 -> ##, ...)."""
        return '#' * (depth + 1) + ' ' + title

    def _flatten_matched_questions(
        self,
        matches: list[Match],
        section_key: str,
    ) -> list[SourceQuestionRow]:
        """Extract all questions from match_replies_selection result for one section."""
        rows: list[SourceQuestionRow] = []

        def walk(items: list[Match]) -> None:
            for item in items:
                if isinstance(item, MatchedQuestion):
                    rows.append(
                        {
                            'section': section_key,
                            'question_path': item.path,
                            'question_title': self.sanitize(item.title) or '',
                            'question_text': self.sanitize(item.text) or '',
                            'has_reply': item.reply is not None,
                            'reply': item.reply or '',
                        },
                    )
                walk(item.children)

        walk(matches)
        return rows

    def _source_questions_table(self, rows: list[SourceQuestionRow]) -> str:
        """Format source-question rows as a markdown table for debugging."""
        if not rows:
            return ''
        df = pd.DataFrame(rows)
        df = df.loc[df['has_reply']].copy()
        if df.empty:
            return ''
        df = df[['question_path', 'question_title', 'question_text', 'reply']]
        for col in df.columns:
            df[col] = df[col].apply(self._sanitize_table_cell)
        # Make path column visually small but still copyable
        df['question_path'] = '<span style="font-size: 0.65em">' + df['question_path'].astype(str) + '</span>'
        df = df.rename(
            columns={
                'question_path': 'Question path',
                'question_title': 'Question title',
                'question_text': 'Question text',
                'reply': 'Reply',
            },
        )
        table_md = df.to_markdown(index=False)
        return '<details>\n<summary>Source questions</summary>\n\n' + table_md + '\n\n</details>'

    @staticmethod
    async def _execute_leaf_section(
        section: _ScheduledSection,
        semaphore: asyncio.Semaphore,
    ) -> None:
        async with semaphore:
            if section.leaf_coro is None:
                msg = 'Leaf section has no generation coroutine'
                logger.error('Leaf section execution failed: generation coroutine is missing')
                raise RuntimeError(msg)
            section.result = await section.leaf_coro

    def _schedule_section(
        self,
        node: SerializedSectionAssignment,
        depth: int,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        llm: GenerationLLM,
        source_ids: dict[ReplyPath, str],
        stats: AssignmentStats | None = None,
        generation_instruction: str = '',
    ) -> _ScheduledSection:
        """Recursively schedule leaf-section generation coroutines."""
        title = node['title']
        heading = self._heading(depth, title)

        if self._is_leaf_section(node):
            return self._handle_leaf_section(heading, km, llm, source_ids, node, replies, stats, generation_instruction)
        return self._handle_children_section(
            depth, heading, km, llm, source_ids, node, replies, stats, generation_instruction
        )

    def _handle_children_section(
        self,
        depth: int,
        heading: str,
        km: KnowledgeModel,
        llm: GenerationLLM,
        source_ids: dict[ReplyPath, str],
        node: SerializedSectionAssignment,
        replies: dict[ReplyPath, Reply],
        stats: AssignmentStats | None,
        generation_instruction: str,
    ) -> _ScheduledSection:
        return _ScheduledSection(
            heading=heading,
            children=[
                self._schedule_section(
                    node=child,
                    depth=depth + 1,
                    replies=replies,
                    km=km,
                    llm=llm,
                    source_ids=source_ids,
                    stats=stats,
                    generation_instruction=generation_instruction,
                )
                for child in (node.get('children') or [])
            ],
        )

    def _handle_leaf_section(
        self,
        heading: str,
        km: KnowledgeModel,
        llm: GenerationLLM,
        source_ids: dict[ReplyPath, str],
        node: SerializedSectionAssignment,
        replies: dict[ReplyPath, Reply],
        stats: AssignmentStats | None,
        generation_instruction: str,
    ) -> _ScheduledSection:
        if node.get('assignments') is not None:
            return _ScheduledSection(
                heading=heading,
                leaf_coro=self._generate_leaf_section(
                    node,
                    heading,
                    replies,
                    km,
                    llm,
                    source_ids,
                    stats,
                    generation_instruction,
                ),
            )
        return _ScheduledSection(heading=heading, no_data=True)

    @staticmethod
    def _is_leaf_section(node: SerializedSectionAssignment) -> bool:
        return not node.get('children')

    async def _generate_leaf_section(
        self,
        node: SerializedSectionAssignment,
        heading: str,
        replies: dict[ReplyPath, Reply],
        km: KnowledgeModel,
        llm: GenerationLLM,
        source_ids: dict[ReplyPath, str],
        stats: AssignmentStats | None = None,
        generation_instruction: str = '',
    ) -> tuple[str, str]:
        """Generate markdown/debug markdown for a leaf node with assignments.

        Raises:
            ValueError: If a leaf section is missing its assignments payload.
        """
        title = node['title']
        assignments = node['assignments']
        if assignments is None:
            msg = f"Leaf section '{title}' is missing assignments"
            logger.error('Leaf section generation failed: assignments are missing', extra={'section_title': title})
            raise ValueError(msg)
        matches = self.match_replies_selection(assignments, replies, km)
        rows = self._flatten_matched_questions(matches, title)
        table = self._source_questions_table(rows)
        prompt = self.construct_chapter_prompt(title, matches, source_ids)
        if prompt and generation_instruction:
            prompt += f'\n\n{generation_instruction}'
        content = 'No data'
        if prompt:
            allowed_ids = {
                source_ids[row['question_path']]
                for row in rows
                if row['has_reply'] and row['question_path'] in source_ids
            }

            content = await llm.section_from_qa(prompt, stats, allowed_source_ids=allowed_ids)
        decoded_content = restore_source_paths(content, source_ids)
        debug_body = (table + '\n\n' + decoded_content) if table else decoded_content
        section = heading + '\n\n' + content
        return section, heading + '\n\n' + debug_body

    def _collect_leaf_sections(
        self,
        scheduled: _ScheduledSection,
        leaf_sections: list[_ScheduledSection],
    ) -> None:
        if scheduled.leaf_coro is not None:
            leaf_sections.append(scheduled)
            return
        for child in scheduled.children:
            self._collect_leaf_sections(child, leaf_sections)

    def _render_scheduled_section(
        self,
        scheduled: _ScheduledSection,
    ) -> tuple[str, str]:
        if scheduled.result is not None:
            return scheduled.result
        if scheduled.no_data:
            res = scheduled.heading + '\nNo data'
            return res, res
        children_parts = [self._render_scheduled_section(child) for child in scheduled.children]
        children_markdown = '\n\n'.join([s for s, _ in children_parts])
        children_markdown_debug = '\n\n'.join([d for _, d in children_parts])
        section = scheduled.heading + '\n\n' + children_markdown
        debug_section = scheduled.heading + '\n\n' + children_markdown_debug
        return section, debug_section
