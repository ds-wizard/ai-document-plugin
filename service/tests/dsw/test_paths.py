from uuid import UUID

import pytest
from dsw_fixtures import p, qp, questionnaire_detail, reply, uid
from pydantic import TypeAdapter, ValidationError

from ai_document_plugin_service.dsw.paths import ANY_ITEM, QuestionPath, ReplyPath


def u(name: str) -> UUID:
    return UUID(uid(name))


def test_a_reply_path_reads_back_from_its_text() -> None:
    path = p('c1.q1.item.q2')

    assert ReplyPath.parse(str(path)) == path
    assert path.segments == (u('c1'), u('q1'), u('item'), u('q2'))


def test_the_root_reply_path_is_empty_text() -> None:
    assert ReplyPath.parse('') == ReplyPath()
    assert str(ReplyPath()) == ''
    assert not ReplyPath()


@pytest.mark.parametrize('text', ['c1.q1', f'{uid("c1")}.*', f'{uid("c1")}..{uid("q1")}'])
def test_a_reply_path_of_anything_but_uuids_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match='Not a path of UUIDs'):
        ReplyPath.parse(text)


def test_a_reply_path_knows_its_parent_last_segment_and_children() -> None:
    path = p('c1.q1')

    assert path.last == u('q1')
    assert path.parent == p('c1')
    assert path.child(u('item'), u('q2')) == p('c1.q1.item.q2')


def test_a_path_is_within_its_ancestors_only() -> None:
    assert p('c1.q1.item.q2').is_within(p('c1.q1'))
    assert p('c1.q1').is_within(ReplyPath())
    assert not p('c1.q1').is_within(p('c1.q1'))
    assert not p('c1.q2.item').is_within(p('c1.q1'))


def test_reply_paths_order_as_their_text() -> None:
    paths = [p('c1.q2'), p('c1.q1.item'), p('c1'), p('c1.q1')]

    assert [str(path) for path in sorted(paths)] == sorted(str(path) for path in paths)


def test_the_replies_of_a_questionnaire_are_keyed_by_reply_paths() -> None:
    detail = questionnaire_detail(replies={'c1.q1': reply('StringReply', 'Answer')})

    assert list(detail.replies) == [p('c1.q1')]
    assert detail.model_dump(mode='json', by_alias=True)['replies'].keys() == {str(p('c1.q1'))}


def test_replies_with_a_path_that_is_not_one_are_refused() -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(dict[ReplyPath, str]).validate_python({'not-a-path': 'value'})


def test_a_question_path_keeps_its_wildcards() -> None:
    path = QuestionPath.parse(f'{uid("c1")}.{uid("list")}.*.{uid("q")}')

    assert path == qp('c1.list.*.q')
    assert path.segments[2] is ANY_ITEM
    assert path.has_wildcard
    assert str(path) == f'{uid("c1")}.{uid("list")}.*.{uid("q")}'


def test_filling_the_wildcards_gives_the_reply_path() -> None:
    template = qp('c1.list.*.inner.*.q')

    assert template.fill([u('a')]) == qp('c1.list.a.inner.*.q')
    assert template.fill([u('a'), u('b')]).reply_path() == p('c1.list.a.inner.b.q')


def test_a_question_path_with_a_wildcard_has_no_one_reply_path() -> None:
    with pytest.raises(ValueError, match='has a wildcard'):
        qp('c1.list.*.q').reply_path()


def test_the_items_of_the_first_wildcard_come_from_the_paths_it_stands_for() -> None:
    template = qp('c1.list.*.q')
    paths = [p('c1.list.a.q'), p('c1.list.b.q'), p('c1.list.c.other'), p('c1.list.d'), p('c2.list.e.q')]

    assert template.first_wildcard_items(paths) == [u('a'), u('b')]
