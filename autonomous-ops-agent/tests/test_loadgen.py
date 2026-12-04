import io
import urllib.error

import loadgen


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_call_reports_success(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["auth"] = request.get_header("Authorization")
        return FakeResponse(b"{}")

    monkeypatch.setattr(loadgen.urllib.request, "urlopen", fake_urlopen)
    assert loadgen.call("https://demo/work", "tok") == "200"
    assert seen["auth"] == "Bearer tok"


def test_call_reports_http_errors_by_code(monkeypatch):
    def fake_urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(loadgen.urllib.request, "urlopen", fake_urlopen)
    assert loadgen.call("https://demo/work", "tok") == "429"


def test_call_reports_connection_failures_by_type(monkeypatch):
    def fake_urlopen(request, timeout):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(loadgen.urllib.request, "urlopen", fake_urlopen)
    assert loadgen.call("https://demo/work", "tok") == "URLError"


def test_token_comes_from_the_metadata_server(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["flavor"] = request.get_header("Metadata-flavor")
        return FakeResponse(b"id-token")

    monkeypatch.setattr(loadgen.urllib.request, "urlopen", fake_urlopen)
    assert loadgen.id_token("https://demo") == "id-token"
    assert seen["url"].startswith("http://metadata.google.internal/")
    assert seen["flavor"] == "Google"
