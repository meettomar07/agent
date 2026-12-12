"""Exercise the actual serverless entrypoint after Vercel replaces the path."""

from fastapi.testclient import TestClient

from api.index import app


def test_rewritten_api_returns_json_instead_of_dashboard():
    with TestClient(app) as client:
        response = client.get('/api/index.py?__route=/api/editorial/scans/recruitment/sources')
        assert response.status_code == 200
        assert response.headers['content-type'].startswith('application/json')
        assert any(source['code'] == 'SSC' for source in response.json())


def test_rewritten_notice_route_preserves_filters():
    with TestClient(app) as client:
        response = client.get('/api/index.py?__route=/editorial/notices&view=recruitment')
        assert response.status_code == 200
        assert 'href="/editorial/notices?view=recruitment" class="btn btn-primary"' in response.text
        assert 'Portal Archive Architecture Notice' not in response.text


def test_rewritten_post_keeps_method_and_unknown_routes_return_404():
    with TestClient(app) as client:
        response = client.post('/api/index.py?__route=/api/editorial/scans/recruitment/DOES_NOT_EXIST')
        assert response.status_code == 404
        assert response.headers['content-type'].startswith('application/json')
        assert client.get('/api/index.py?__route=/unknown').status_code == 404
