"""POST /agent/ask with a fake agent (no Gemini, no MCP subprocess). /ask itself is covered by test_api.py."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
os.environ.setdefault("GEMINI_API_KEY", "test-key")
if not (ROOT / "chunks.json").exists() or not (ROOT / "embeddings.npy").exists():
    pytest.skip("chunks.json / embeddings.npy missing", allow_module_level=True)

from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
from agent.llm import LLMUnavailable  # noqa: E402

POO = "informatique/s2/ue-tc-8/programmation-orientee-objet-c"
RESULT = {"question": "q", "answer": f"La POO dure 67,5 h [node:{POO}].", "refused": False,
          "citations": [{"type": "node", "id": POO}],
          "grounding": {"ok": True, "verified": 2, "total": 2, "checks": [], "failures": []},
          "retried": False, "tool_calls": [{"name": "get_course_info", "args": {"matiere": "POO"}, "error": None}],
          "llm_calls": 2, "input_tokens": 1500, "output_tokens": 80, "seconds": 3.2}


class FakeAgent:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.questions = result, error, []

    async def ask(self, question):
        self.questions.append(question)
        if self.error:
            raise self.error
        return self.result


@pytest.fixture(scope="module")
def client():
    with TestClient(api.app) as c:
        yield c


@pytest.fixture(autouse=True)
def fresh_limits():
    api.limiter.reset()


def use(monkeypatch, agent):
    async def get():
        return agent
    monkeypatch.setattr(api.agent_runtime, "get", get)


def test_agent_ask_returns_answer_citations_grounding_latency_tokens(client, monkeypatch):
    agent = FakeAgent(RESULT)
    use(monkeypatch, agent)
    response = client.post("/agent/ask", json={"question": "  Combien d'heures dure la POO ?  "})
    assert response.status_code == 200
    body = response.json()
    assert agent.questions == ["Combien d'heures dure la POO ?"]
    assert body["answer"] == RESULT["answer"] and body["citations"] == [{"type": "node", "id": POO}]
    assert body["grounding"] == {"status": "verified", "verified": 2, "total": 2, "failures": []}
    assert body["latency_seconds"] == 3.2 and body["tokens"] == {"input": 1500, "output": 80}
    assert body["tool_calls"][0]["name"] == "get_course_info"


def test_agent_ask_refused_after_failed_check(client, monkeypatch):
    failed = {**RESULT, "answer": "Je ne trouve pas cette information dans les documents officiels.",
              "refused": True, "citations": [], "retried": True,
              "grounding": {"ok": False, "refused": True, "verified": 1, "total": 2, "checks": [],
                            "failures": [{"reason": "« 60 h » ne correspond à aucune valeur"}]}}
    use(monkeypatch, FakeAgent(failed))
    body = client.post("/agent/ask", json={"question": "POO ?"}).json()
    assert body["refused"] and body["retried"]
    assert body["grounding"]["status"] == "failed_then_refused" and body["grounding"]["failures"]


def test_agent_ask_gemini_unavailable_is_503(client, monkeypatch):
    use(monkeypatch, FakeAgent(error=LLMUnavailable("quota")))
    response = client.post("/agent/ask", json={"question": "POO ?"})
    assert response.status_code == 503 and "Gemini" in response.json()["detail"]


def test_agent_ask_unexpected_error_is_500_without_details(client, monkeypatch):
    use(monkeypatch, FakeAgent(error=ValueError("secret detail")))
    response = client.post("/agent/ask", json={"question": "POO ?"})
    assert response.status_code == 500 and "secret" not in response.text


def test_agent_ask_validates_the_question(client):
    assert client.post("/agent/ask", json={"question": ""}).status_code == 422
    assert client.post("/agent/ask", json={"question": "x" * 501}).status_code == 422
