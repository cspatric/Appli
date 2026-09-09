"""The OpenAPI document, and the promises it makes about the API."""

from __future__ import annotations

from openapi_spec_validator import validate


class TestDocument:
    def test_it_is_a_valid_openapi_31_document(self, client):
        validate(client.get('/openapi.json').get_json())

    def test_every_api_route_is_documented(self, app, client):
        documented = {
            (path, method.upper())
            for path, operations in client.get('/openapi.json').get_json()['paths'].items()
            for method in operations
        }
        # The same conversion the document generator does, so a route with a
        # parameter this test has not seen before is still compared properly.
        from app.presentation.http.openapi import _openapi_path

        served = {
            (_openapi_path(str(rule))[0], method)
            for rule in app.url_map.iter_rules()
            if str(rule).startswith('/api/')
            for method in (rule.methods or set())
            if method not in ('HEAD', 'OPTIONS')
        }

        assert served <= documented, f'undocumented: {served - documented}'

    def test_the_schemas_come_from_the_models_that_validate(self, client):
        # One declaration serves both jobs, so the published contract and the
        # enforced one cannot drift apart.
        schema = client.get('/openapi.json').get_json()['components']['schemas']['GenerationRequest']

        assert schema['properties']['job_posting']['minLength'] == 40
        assert schema['properties']['job_posting']['maxLength'] == 12000

    def test_nested_models_are_referenced_not_inlined(self, client):
        content = client.get('/openapi.json').get_json()['components']['schemas']['ResumeContentModel']

        assert content['properties']['findings']['items']['$ref'].endswith('FidelityFindingModel')

    def test_path_parameters_are_typed(self, client):
        document = client.get('/openapi.json').get_json()
        parameters = document['paths']['/api/resumes/{resume_id}/state']['get']['parameters']

        # A UUID, and the document says so: the id a client addresses a resume
        # by is not the key the database joins on, and a generated client should
        # be typed against what it will actually be handed.
        assert parameters[0] == {'name': 'resume_id', 'in': 'path', 'required': True,
                                 'schema': {'type': 'string', 'format': 'uuid'}}

    def test_the_documented_error_codes_are_the_ones_returned(self, client, post):
        document = client.get('/openapi.json').get_json()
        declared = set(document['paths']['/api/resumes']['post']['responses'])

        assert {'200', '422', '429', '401'} <= declared
        assert str(post(client, '/api/resumes', json={'job_posting': 'x'}).status_code) in declared

    def test_the_page_itself_is_not_in_the_api_document(self, client):
        assert '/' not in client.get('/openapi.json').get_json()['paths']


class TestDocumentationPages:
    def test_swagger_ui_points_at_the_document(self, client):
        assert "url: '/openapi.json'" in client.get('/docs').get_data(as_text=True)

    def test_redoc_points_at_the_document(self, client):
        assert 'spec-url="/openapi.json"' in client.get('/redoc').get_data(as_text=True)


class TestRateLimit:
    def test_generation_is_capped_per_caller(self, settings, stub_selector, post, monkeypatch):
        # The ceiling moved out of this route and into the policy table in
        # `throttling.py`, which is where every route's now lives. What is
        # checked here is unchanged and is the thing that matters: a generation
        # costs a model call and a compilation, and a loop must not be able to
        # spend them.
        from app import create_app
        from app.presentation.http.throttling import POLICIES, Policy
        from tests.conftest import POSTING, StubSelector, sign_in_as

        monkeypatch.setitem(
            POLICIES, 'resumes.generate', Policy(per_ip=2, per_account=2, ip_always=True)
        )
        application = create_app(settings)
        selector = StubSelector()
        object.__setattr__(application.extensions['resume_services'], 'selector', selector)
        application.extensions['resume_services'].queue._use_case._selector = selector
        # Signed in: the limiter sits behind the door, so an anonymous client
        # is refused with 401 three times and never reaches the ceiling.
        client = sign_in_as(application.test_client())

        codes = [post(client, '/api/resumes', json={'job_posting': POSTING}).status_code for _ in range(3)]

        assert codes[-1] == 429
