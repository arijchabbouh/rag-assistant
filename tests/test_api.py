"""API tests. Retrieval is real (needs chunks.json + embeddings.npy); Gemini is replaced by a fake.

Run: python -m pytest -q
"""
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)                                      # the pipeline opens chunks.json with a relative path
os.environ.setdefault("GEMINI_API_KEY", "test-key")  # never used: generate() is faked below

if not (ROOT / "chunks.json").exists() or not (ROOT / "embeddings.npy").exists():
    pytest.skip("chunks.json / embeddings.npy missing: run chunk_documents.py and embed_chunks.py",
                allow_module_level=True)

from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(api.app) as c:     # runs the lifespan: the model is loaded once for all tests
        yield c


@pytest.fixture(autouse=True)
def fresh_limits():
    api.limiter.reset()


@pytest.fixture
def fake_gemini(client, monkeypatch):
    """Replace the Gemini call; returns the list of prompts it received."""
    prompts = []

    def fake_generate(prompt):
        prompts.append(prompt)
        return "Le forum des entreprises a lieu à la date indiquée [1]. Voir aussi [99]."

    monkeypatch.setattr(api.pipeline["followup"], "generate", fake_generate)
    return prompts


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["model_loaded"] is True
    assert body["chunks"] == len(json.load(open("chunks.json", encoding="utf-8")))


def test_ask(client, fake_gemini):
    r = client.post("/ask", json={"question": "quand est le forum des entreprises ?", "previous": None})
    assert r.status_code == 200
    body = r.json()
    assert body["answer"].startswith("Le forum")
    assert len(fake_gemini) == 1 and "forum" in fake_gemini[0].lower()
    # [1] is a valid citation, [99] is out of range and dropped
    assert [s["n"] for s in body["sources"]] == [1]
    source = body["sources"][0]
    assert set(source) == {"n", "source", "file", "page", "text"}
    assert source["text"] in fake_gemini[0]     # the cited chunk is the first excerpt of the prompt
    assert "corrected_query" in body


def test_sources_show_the_title_from_documents_status(client, fake_gemini):
    r = client.post("/ask", json={"question": "quand est le forum des entreprises ?"})
    source = r.json()["sources"][0]
    assert source["file"] == "Calendrier_de_l'Année_Universitaire_26-27_1_1.pdf"
    assert source["source"] == api.load_titles()[source["file"]] == "Calendrier universitaire 2026-2027"


def test_sources_fall_back_to_the_file_name(client, fake_gemini, monkeypatch):
    monkeypatch.setitem(api.pipeline, "titles", {})
    source = client.post("/ask", json={"question": "quand est le forum des entreprises ?"}).json()["sources"][0]
    assert source["source"] == source["file"]


def test_load_titles_skips_missing_and_empty_titles(tmp_path):
    path = tmp_path / "status.json"
    path.write_text(json.dumps({"documents": {
        "a.pdf": {"titre": "  Calendrier  ", "status": "actuel"},
        "b.pdf": {"status": "actuel"},
        "c.pdf": {"titre": "", "status": "actuel"},
        "d.pdf": {"titre": None},
    }}), encoding="utf-8")
    assert api.load_titles(path) == {"a.pdf": "Calendrier"}


@pytest.mark.parametrize("content", ["{ not json", "[]", ""])
def test_load_titles_survives_a_broken_file(tmp_path, content):
    path = tmp_path / "status.json"
    path.write_text(content, encoding="utf-8")
    assert api.load_titles(path) == {}
    assert api.load_titles(tmp_path / "missing.json") == {}


def test_every_indexed_document_has_a_title(client):
    files = {c["source"] for c in api.pipeline["build_prompt"].chunks}
    assert files <= set(api.pipeline["titles"]), files - set(api.pipeline["titles"])


def test_ask_corrected_query(client, fake_gemini):
    r = client.post("/ask", json={"question": "QUAND EST LE FORUM DES ENTREPRISES"})
    assert r.status_code == 200
    assert r.json()["corrected_query"] == "quand est le forum des entreprises"


@pytest.mark.parametrize("question", ["", "   ", "x" * 501])
def test_ask_invalid_question(client, fake_gemini, question):
    r = client.post("/ask", json={"question": question})
    assert r.status_code == 422
    assert fake_gemini == []


def test_ask_gemini_unavailable(client, monkeypatch):
    ask = api.pipeline["ask"]

    def down(prompt):
        raise ask.GeminiUnavailable(ask.BUSY_MESSAGE)

    monkeypatch.setattr(api.pipeline["followup"], "generate", down)
    r = client.post("/ask", json={"question": "quand est le forum des entreprises ?"})
    assert r.status_code == 503
    assert r.json()["detail"] == ask.BUSY_MESSAGE


def test_ask_unexpected_error_is_hidden(client, monkeypatch, caplog):
    def broken(prompt):
        raise ValueError("secret internal detail")

    monkeypatch.setattr(api.pipeline["followup"], "generate", broken)
    r = client.post("/ask", json={"question": "quand est le forum des entreprises ?"})
    assert r.status_code == 500
    assert r.json()["detail"] == api.INTERNAL_ERROR
    assert "secret internal detail" not in r.text
    assert "secret internal detail" in caplog.text     # ...but it is in the logs


def test_feedback_appends_a_line(client, tmp_path, monkeypatch):
    path = tmp_path / "feedback.jsonl"
    monkeypatch.setattr(api, "FEEDBACK_FILE", path)
    for comment in ("La date est fausse", None):
        r = client.post("/feedback", json={"question": "quand est le forum ?", "answer": "Le 3 mars [1].",
                                           "comment": comment})
        assert r.status_code == 201
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["question"] == "quand est le forum ?"
    assert first["answer"] == "Le 3 mars [1]."
    assert first["comment"] == "La date est fausse"
    assert first["timestamp"].endswith("+00:00")
    assert json.loads(lines[1])["comment"] is None


def test_rate_limit(client, fake_gemini):
    codes = [client.post("/ask", json={"question": "forum"}).status_code for _ in range(api.RATE_LIMIT + 1)]
    assert codes[:-1] == [200] * api.RATE_LIMIT
    assert codes[-1] == 429


def test_cors_allows_react_dev_server(client):
    r = client.options("/ask", headers={"Origin": "http://localhost:5173",
                                        "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"
    r = client.options("/ask", headers={"Origin": "http://evil.example",
                                        "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in r.headers


# ------------------------------------------------------------------ web page served by the API

needs_build = pytest.mark.skipif(not (api.FRONTEND_DIST / "index.html").exists(),
                                 reason="frontend not built (npm run build in frontend/)")


@needs_build
def test_root_serves_the_web_page(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Assistant ENICarthage" in r.text


@needs_build
def test_api_routes_keep_priority_over_the_page(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/LOGO.jpg").headers["content-type"] == "image/jpeg"
    assert client.get("/no-such-file.js").status_code == 404


# ------------------------------------------------------------------ LangGraph path vs original path

def scripted(monkeypatch, replies):
    """Gemini faked for both the first answer (followup.generate) and the retry (ask.generate)."""
    queue = list(replies)

    def fake(prompt, temperature=None):
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(api.pipeline["followup"], "generate", fake)
    monkeypatch.setattr(api.pipeline["ask"], "generate", fake)


@pytest.mark.parametrize("replies, previous", [
    (["Le forum des entreprises a lieu le 17 novembre [1]."], None),
    (["Je ne trouve pas cette information dans les documents fournis.", "Quand a lieu le forum ?", "Le 17 nov [1]."], None),
    (["Je ne trouve pas cette information dans les documents fournis.", "Quand a lieu le forum ?",
      "Je ne trouve pas cette information dans les documents fournis."], None),
    (["La fête a lieu le 7 novembre [1]."], "quand est le forum des entreprises ?"),
])
def test_ask_same_response_with_and_without_langgraph(client, monkeypatch, replies, previous):
    question = "QUAND EST LE FORUM DES ENTREPRISES ?" if previous is None else "et la fête de remise des diplômes ?"
    responses = {}
    for use_graph in (True, False):
        monkeypatch.setattr(api, "USE_LANGGRAPH", use_graph)
        scripted(monkeypatch, replies)
        api.limiter.reset()
        r = client.post("/ask", json={"question": question, "previous": previous})
        assert r.status_code == 200
        responses[use_graph] = r.json()
    assert responses[True] == responses[False]
    assert set(responses[True]) == {"answer", "sources", "corrected_query"}


@pytest.mark.parametrize("use_graph", [True, False])
def test_gemini_unavailable_is_503_on_both_paths(client, monkeypatch, use_graph):
    monkeypatch.setattr(api, "USE_LANGGRAPH", use_graph)
    scripted(monkeypatch, [api.pipeline["ask"].GeminiUnavailable(api.pipeline["ask"].LIMIT_MESSAGE)])
    r = client.post("/ask", json={"question": "quand est le forum des entreprises ?"})
    assert r.status_code == 503
    assert r.json()["detail"] == api.pipeline["ask"].LIMIT_MESSAGE


def test_langgraph_is_the_default():
    assert os.environ.get("USE_LANGGRAPH", "1") != "1" or api.USE_LANGGRAPH is True
