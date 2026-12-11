import logging

from haystack import component

from ai_document_plugin_service.ai.knowledgemodel.reply_text import get_km_entity
from ai_document_plugin_service.ai.knowledgemodel.types import (
    Chapter,
    Choice,
    IntegrationQuestion,
    ItemSelectQuestion,
    ListQuestion,
    MultiChoiceQuestion,
    OptionsAnswer,
    OptionsQuestion,
    QuestionData,
    ValueQuestion,
)

logger = logging.getLogger(__name__)


@component
class ParserComponent:
    """Parses the knowledge model of a questionnaire detail into a question tree. Replies are not part of it."""

    def __init__(self) -> None:
        self.km: dict = {}

    @component.output_types(data=list[QuestionData])
    def run(self, data: dict) -> dict[str, list[QuestionData]]:
        self.km = data['knowledgeModel']
        logger.info(
            'Parsing knowledge model into question tree',
            extra={'chapter_count': len(self.km.get('chapterUuids', []))},
        )
        top_level_questions: list[QuestionData] = []
        for chapter_uuid in self.km['chapterUuids']:
            parsed_chapter = self.parse_chapter(chapter_uuid)
            if parsed_chapter is not None:
                top_level_questions.append(parsed_chapter)
        logger.info(
            'Finished parsing knowledge model',
            extra={'chapter_count': len(top_level_questions)},
        )
        return {'data': top_level_questions}

    def parse_chapter(self, chapter_uuid: str) -> Chapter | None:
        """Parse a Chapter from the knowledge model."""
        chapter_data = get_km_entity(self.km, 'chapters', chapter_uuid)
        if chapter_data is None:
            return None

        # Create chapter first (without questions)
        chapter = Chapter(
            path=chapter_uuid,
            uuid=chapter_uuid,
            title=chapter_data['title'],
            text=chapter_data.get('text'),
            questions=[],
        )

        # Parse questions with this chapter as parent_question
        questions = []
        for question_uuid in chapter_data.get('questionUuids', []):
            parsed_question = self.parse_question(
                question_uuid,
                chapter.uuid + '.' + question_uuid,
                parent_question=chapter,
            )
            if parsed_question is not None:
                questions.append(parsed_question)

        chapter.questions = questions
        return chapter

    def parse_choice(self, choice_uuid: str) -> Choice | None:
        """Parse a Choice from the knowledge model."""
        choice_data = get_km_entity(self.km, 'choices', choice_uuid)
        if choice_data is None:
            return None
        return Choice(label=choice_data['label'], uuid=choice_uuid)

    def parse_options_answer(
        self,
        answer_uuid: str,
        path: str,
        parent_question: OptionsQuestion | None = None,
    ) -> OptionsAnswer | None:
        """Parse an OptionsAnswer from the knowledge model."""
        answer_data = get_km_entity(self.km, 'answers', answer_uuid)
        if answer_data is None:
            return None

        # Create answer first (without followups)
        answer = OptionsAnswer(
            path=path,
            uuid=answer_uuid,
            label=answer_data.get('label'),
            followup_questions=[],
            parent_question=parent_question,
        )

        followup_questions = []
        for question_uuid in answer_data.get('followUpUuids', []):
            parsed_question = self.parse_question(
                question_uuid,
                parent_question=None,
                parent_answer=answer,
                path=path + '.' + question_uuid,
            )
            if parsed_question is not None:
                followup_questions.append(parsed_question)

        answer.followup_questions = followup_questions
        return answer

    @staticmethod
    def parse_value_question(
        question_uuid: str,
        question: dict,
        path: str,
        parent_question: QuestionData | None = None,
        parent_answer: OptionsAnswer | None = None,
    ) -> ValueQuestion:
        """Parse a ValueQuestion from the knowledge model."""
        return ValueQuestion(
            path=path,
            uuid=question_uuid,
            title=question['title'],
            text=question.get('text'),
            parent_question=parent_question,
            parent_answer=parent_answer,
        )

    @staticmethod
    def parse_integration_question(
        question_uuid: str,
        question: dict,
        path: str,
        parent_question: QuestionData | None = None,
        parent_answer: OptionsAnswer | None = None,
    ) -> IntegrationQuestion:
        """Parse an IntegrationQuestion from the knowledge model."""
        return IntegrationQuestion(
            path=path,
            uuid=question_uuid,
            title=question['title'],
            text=question.get('text'),
            parent_question=parent_question,
            parent_answer=parent_answer,
        )

    def parse_list_question(
        self,
        question_uuid: str,
        question: dict,
        path: str,
        parent_question: QuestionData | None = None,
        parent_answer: OptionsAnswer | None = None,
    ) -> ListQuestion:
        """Parse a ListQuestion from the knowledge model."""
        list_question = ListQuestion(
            path=path,
            uuid=question_uuid,
            title=question['title'],
            text=question.get('text'),
            parent_question=parent_question,
            parent_answer=parent_answer,
            questions=[],
        )
        questions = []
        for nested_question_uuid in question.get('itemTemplateQuestionUuids', []):
            parsed_question = self.parse_question(
                nested_question_uuid,
                path + '.*.' + nested_question_uuid,
                parent_question=list_question,
            )
            if parsed_question is not None:
                questions.append(parsed_question)

        list_question.questions = questions
        return list_question

    def parse_options_question(
        self,
        question_uuid: str,
        question: dict,
        path: str,
        parent_question: QuestionData | None = None,
        parent_answer: OptionsAnswer | None = None,
    ) -> OptionsQuestion:
        """Parse an OptionsQuestion from the knowledge model."""
        options_question = OptionsQuestion(
            path=path,
            uuid=question_uuid,
            title=question['title'],
            text=question.get('text'),
            answers=[],
            parent_question=parent_question,
            parent_answer=parent_answer,
        )

        # Parse answers with this options question as parent
        answers = [
            self.parse_options_answer(answer_uuid, path + '.' + answer_uuid, parent_question=options_question)
            for answer_uuid in question.get('answerUuids', [])
        ]
        options_question.answers = [answer for answer in answers if answer is not None]
        return options_question

    def parse_multi_choice_question(
        self,
        question_uuid: str,
        question: dict,
        path: str,
        parent_question: QuestionData | None = None,
        parent_answer: OptionsAnswer | None = None,
    ) -> MultiChoiceQuestion:
        """Parse a MultiChoiceQuestion from the knowledge model."""
        choices = []
        for choice_uuid in question.get('choiceUuids', []):
            choice = self.parse_choice(choice_uuid)
            if choice is None:
                continue
            choices.append(choice)

        return MultiChoiceQuestion(
            path=path,
            uuid=question_uuid,
            title=question['title'],
            text=question.get('text'),
            choices=choices,
            parent_question=parent_question,
            parent_answer=parent_answer,
        )

    @staticmethod
    def parse_item_select_question(
        question_uuid: str,
        question: dict,
        path: str,
        parent_question: QuestionData | None = None,
        parent_answer: OptionsAnswer | None = None,
    ) -> ItemSelectQuestion:
        """Parse an ItemSelectQuestion from the knowledge model."""
        return ItemSelectQuestion(
            path=path,
            uuid=question_uuid,
            title=question['title'],
            text=question.get('text'),
            parent_question=parent_question,
            parent_answer=parent_answer,
        )

    def parse_question(
        self,
        question_uuid: str,
        path: str,
        parent_question: QuestionData | None = None,
        parent_answer: OptionsAnswer | None = None,
    ) -> QuestionData | None:
        """Parse a question from the knowledge model based on its type.

        Args:
            question_uuid: UUID of the question to parse
            parent_question: Optional parent question for nested questions or
                chapter-level questions
            parent_answer: Optional parent answer (for followup questions)

        Returns:
            QuestionData instance of the appropriate type, or None for skipped question types.

        Raises:
            ValueError: If the question type is unknown.
        """
        question = get_km_entity(self.km, 'questions', question_uuid)
        if question is None:
            return None
        question_type = question.get('questionType')
        parser_by_type = {
            'ValueQuestion': self.parse_value_question,
            'ListQuestion': self.parse_list_question,
            'OptionsQuestion': self.parse_options_question,
            'MultiChoiceQuestion': self.parse_multi_choice_question,
            'IntegrationQuestion': self.parse_integration_question,
            'ItemSelectQuestion': self.parse_item_select_question,
        }
        parser = parser_by_type.get(question_type)

        if parser is not None:
            return parser(question_uuid, question, path, parent_question, parent_answer)
        if question_type == 'FileQuestion':
            logger.info('Skipping unsupported question type %s for question %s', question_type, question_uuid)
            return None

        error_message = f'Unknown question type: {question_type}'
        raise ValueError(error_message)
