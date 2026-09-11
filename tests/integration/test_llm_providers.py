"""The two provider adapters, against an HTTP server that answers like the real one.

These are the files that had never run in a test: 35% and 41% covered, with the
whole of the wire — the tool config, the fallback between shapes of tool choice,
where the Gemini key travels — exercised only by hand.
"""

from __future__ import annotations

import pytest

from app.config import Settings
from app.domain.errors import ProviderError
from app.domain.resume_schema import TOOL_NAME, resume_schema
from app.infrastructure.auth.oidc import OidcProvider  # noqa: F401 - keeps import order stable
from app.infrastructure.llm.bedrock import BedrockProvider
from app.infrastructure.llm.gemini import GeminiProvider
from tests.llm_provider import FakeLlmServer

CONTENT = {'title': 'T', 'summary': 'A summary.', 'skills': [], 'experience': [], 'rationale': 'R'}


@pytest.fixture
def llm():
    server = FakeLlmServer()

    yield server

    server.stop()


@pytest.fixture
def bedrock(llm, monkeypatch):
    # The adapter builds its URL from the region; pointing it at the fake means
    # patching the one string it interpolates.
    settings = Settings(bedrock_api_key='test-key', bedrock_region='test')
    provider = BedrockProvider('claude', 'us.anthropic.test-model', settings)
    monkeypatch.setattr(
        BedrockProvider,
        '_converse',
        _redirected(BedrockProvider._converse, llm.url),
    )

    return provider


def _redirected(original, base_url):
    """Run the real method, but against the fake server's address."""
    def call(self, key, prompt, schema, system, tool_choice):
        import httpx

        real_post = httpx.post

        def post(url, **kwargs):
            path = url.split('amazonaws.com', 1)[-1] if 'amazonaws.com' in url else ''

            return real_post(f'{base_url}{path}', **kwargs)

        httpx.post = post
        try:
            return original(self, key, prompt, schema, system, tool_choice)
        finally:
            httpx.post = real_post

    return call


class TestBedrock:
    def test_it_asks_for_the_resume_as_a_tool_call(self, bedrock, llm):
        llm.bedrock_answer(CONTENT)

        assert bedrock.structure('prompt', resume_schema()).payload == CONTENT

        tool = llm.recording.body['toolConfig']['tools'][0]['toolSpec']
        assert tool['name'] == TOOL_NAME
        assert tool['inputSchema']['json']['properties']['title']

    def test_it_names_the_tool_it_wants_called(self, bedrock, llm):
        llm.bedrock_answer(CONTENT)

        bedrock.structure('prompt', resume_schema())

        assert llm.recording.body['toolConfig']['toolChoice'] == {'tool': {'name': TOOL_NAME}}

    def test_a_schema_that_names_itself_gets_that_name(self, bedrock, llm):
        """The gate's schema is not `build_resume`, and the request has to say so.

        Both halves matter and only together: the published tool and the forced
        toolChoice have to agree. A toolConfig announcing `classify_input` with a
        choice demanding `build_resume` is a 400 that reads exactly like a model
        refusing forced tool choice, which is a failure this adapter is built to
        retry through -- so it would have burned all three shapes and reported
        the wrong cause.
        """
        from app.domain.resume_schema import posting_gate_schema

        llm.bedrock_answer({'is_job_posting': True, 'reason': 'A posting.'})

        bedrock.structure('prompt', posting_gate_schema())

        tool = llm.recording.body['toolConfig']['tools'][0]['toolSpec']
        assert tool['name'] == 'classify_input'
        assert llm.recording.body['toolConfig']['toolChoice'] == {
            'tool': {'name': 'classify_input'}
        }

    def test_the_schemas_own_naming_keys_are_not_sent_as_input_fields(self, bedrock, llm):
        # Bedrock validates the inputSchema, and a stray `title` in it is a
        # field the model would be asked to fill in.
        from app.domain.resume_schema import posting_gate_schema

        llm.bedrock_answer({'is_job_posting': True, 'reason': 'A posting.'})

        bedrock.structure('prompt', posting_gate_schema())

        sent = llm.recording.body['toolConfig']['tools'][0]['toolSpec']['inputSchema']['json']
        assert 'title' not in sent
        assert set(sent['properties']) == {'is_job_posting', 'reason'}

    def test_the_key_travels_as_a_bearer_token(self, bedrock, llm):
        llm.bedrock_answer(CONTENT)

        bedrock.structure('prompt', resume_schema())

        assert llm.recording.headers['Authorization'] == 'Bearer test-key'

    def test_a_system_prompt_gets_converses_own_field(self, bedrock, llm):
        # Not a message with a system role: this is what makes the text behave as
        # an instruction in models that tell the two apart.
        llm.bedrock_answer(CONTENT)

        bedrock.structure('prompt', resume_schema(), 'be brief')

        assert llm.recording.body['system'] == [{'text': 'be brief'}]

    def test_a_family_that_refuses_forced_choice_gets_the_next_shape(self, bedrock, llm):
        # Newer Anthropic models answer 400 to a named tool. A 400 does not say
        # what the model supports, only that this request will not do.
        llm.statuses = [400]
        llm.bedrock_answer(CONTENT)

        assert bedrock.structure('prompt', resume_schema()).payload == CONTENT
        assert llm.recording.count == 2
        assert llm.recording.body['toolConfig']['toolChoice'] == {'any': {}}

    def test_it_gives_up_after_every_shape_is_refused(self, bedrock, llm):
        llm.statuses = [400, 400, 400]

        with pytest.raises(ProviderError, match='refused every way'):
            bedrock.structure('prompt', resume_schema())

        assert llm.recording.count == 3

    def test_a_real_error_is_not_retried_as_a_shape_problem(self, bedrock, llm):
        # 503 is the broker being unwell, not a rejected request shape.
        import httpx

        llm.statuses = [503]

        with pytest.raises(httpx.HTTPStatusError):
            bedrock.structure('prompt', resume_schema())

        assert llm.recording.count == 1

    def test_a_model_that_answers_in_text_is_still_read(self, bedrock, llm):
        # Under `auto` that is a legitimate choice, and the text is usually the
        # object, fenced or prefaced.
        llm.bedrock_text('Here you go:\n```json\n{"title": "T", "summary": "S"}\n```')

        assert bedrock.structure('prompt', resume_schema()).payload['title'] == 'T'

    def test_an_empty_answer_is_a_failure_with_the_reason_attached(self, bedrock, llm):
        llm.bedrock_text('', stop_reason='max_tokens')

        with pytest.raises(ProviderError, match='max_tokens'):
            bedrock.structure('prompt', resume_schema())

    def test_it_reports_itself_unavailable_without_a_key(self):
        provider = BedrockProvider('claude', 'model', Settings(bedrock_api_key=''))

        assert provider.is_available() is False

    def test_or_without_a_model_id(self):
        provider = BedrockProvider('claude', '', Settings(bedrock_api_key='k'))

        assert provider.is_available() is False


@pytest.fixture
def gemini(llm, monkeypatch):
    settings = Settings(gemini_api_key='test-key', gemini_model='test-model')
    provider = GeminiProvider(settings)

    import httpx

    real_post = httpx.post

    def post(url, **kwargs):
        path = url.split('googleapis.com', 1)[-1] if 'googleapis.com' in url else ''
        return real_post(f'{llm.url}{path}', **kwargs)

    monkeypatch.setattr(httpx, 'post', post)

    return provider


class TestGemini:
    def test_it_sends_the_schema_in_the_field_gemini_understands(self, gemini, llm):
        llm.gemini_answer('{"title": "T", "summary": "S"}')

        assert gemini.structure('prompt', resume_schema()).payload['title'] == 'T'

        config = llm.recording.body['generationConfig']
        assert config['responseMimeType'] == 'application/json'
        assert config['responseSchema']['properties']['title']

    def test_the_schema_is_translated_into_geminis_dialect(self, gemini, llm):
        # It wants maxItems as a string, and does not know additionalProperties.
        llm.gemini_answer('{"title": "T", "summary": "S"}')

        gemini.structure('prompt', resume_schema())

        experience = llm.recording.body['generationConfig']['responseSchema']['properties']['experience']
        assert experience['maxItems'] == '6'

    def test_the_key_goes_in_a_header_and_never_in_the_url(self, gemini, llm):
        # httpx puts the whole URL in the error it raises, and that message
        # reaches the log and the resume's error field. With the key in `?key=`,
        # a 503 wrote the credential out in clear text.
        llm.gemini_answer('{"title": "T", "summary": "S"}')

        gemini.structure('prompt', resume_schema())

        assert llm.recording.headers['x-goog-api-key'] == 'test-key'
        assert 'test-key' not in llm.recording.query

    def test_a_system_prompt_becomes_a_system_instruction(self, gemini, llm):
        llm.gemini_answer('{"title": "T", "summary": "S"}')

        gemini.structure('prompt', resume_schema(), 'be brief')

        assert llm.recording.body['systemInstruction'] == {'parts': [{'text': 'be brief'}]}

    def test_an_empty_answer_carries_the_finish_reason(self, gemini, llm):
        llm.gemini_answer('', finish_reason='SAFETY')

        with pytest.raises(ProviderError, match='SAFETY'):
            gemini.structure('prompt', resume_schema())

    def test_it_reports_itself_unavailable_without_a_key(self):
        assert GeminiProvider(Settings(gemini_api_key='')).is_available() is False
