from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from openai.types.chat import ChatCompletion

from ai_document_plugin_service.ai.common.llm_client import LLMCall, LLMClient


def _client(create: AsyncMock) -> tuple[LLMClient, list[LLMCall]]:
    calls: list[LLMCall] = []
    client = LLMClient(uuid4(), on_call=calls.append)
    client.update_config('model', 'key', 'http://localhost', 1)
    client.client = Mock()
    client.client.chat.completions.create = create
    return client, calls


async def test_on_call_gets_the_request_and_response():
    message = {'role': 'assistant', 'content': 'Hello'}
    response = ChatCompletion.model_validate(
        {
            'id': 'id',
            'object': 'chat.completion',
            'created': 0,
            'model': 'model',
            'choices': [{'index': 0, 'finish_reason': 'stop', 'message': message}],
        }
    )
    client, calls = _client(AsyncMock(return_value=response))

    await client.completion(stage='generation', messages=[{'role': 'user', 'content': 'Hi'}])

    assert len(calls) == 1
    assert calls[0].stage == 'generation'
    assert calls[0].request['messages'] == [{'role': 'user', 'content': 'Hi'}]
    assert calls[0].response is response
    assert calls[0].error is None


async def test_on_call_gets_the_error_of_a_failed_call():
    error = RuntimeError('failed')
    client, calls = _client(AsyncMock(side_effect=error))

    with pytest.raises(RuntimeError):
        await client.completion(stage='polishing', messages=[])

    assert [call.error for call in calls] == [error]
    assert calls[0].response is None
