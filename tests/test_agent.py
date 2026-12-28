"""agent/graph_agent.py with a scripted (fake) LLM. The MCP side is a fake client in most tests; one test starts the
real MCP server subprocess over stdio (skipped when Neo4j is not reachable)."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from google.genai import types

from agent import graph_agent
from agent.graph_agent import REFUSAL, GraphAgent, citations, collect_sources
from agent.llm import LLMReply

POO = "informatique/s2/ue-tc-8/programmation-orientee-objet-c"
POO_INFO = {"recherche": "POO", "matches": [{"id": POO, "nom": "Programmation Orientée Objet C++",
                                              "volume_horaire": {"total": 67.5}, "credits_coefficient": 3.0,
                                              "passage_ids": [338, 413]}]}


def tool_call(name, **args):
    content = types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))])
    return LLMReply(text="", calls=[{"name": name, "args": args}], content=content, input_tokens=100,
                    output_tokens=10)


def text_answer(text):
    return LLMReply(text=text, content=types.Content(role="model", parts=[types.Part(text=text)]),
                    input_tokens=200, output_tokens=30)


class FakeLLM:
    """Gives the scripted replies in order and records what it was sent."""

    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    async def generate(self, contents, system, tools=None):
        self.sent.append({"contents": list(contents), "tools": [t.name for t in tools] if tools else None})
        return self.replies.pop(0)


class FakeMCP:
    """Stands for mcp.Client: list_tools and call_tool, with canned JSON results."""

    def __init__(self, results):
        self.results, self.calls = results, []

    async def list_tools(self):
        schema = {"type": "object", "properties": {"question": {"type": "string"}, "student_question": {}},
                  "required": ["question"]}
        return SimpleNamespace(tools=[SimpleNamespace(name=n, description=n, input_schema=schema)
                                      for n in graph_agent.ALL_TOOLS])

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        text = json.dumps(self.results[name], ensure_ascii=False)
        return SimpleNamespace(content=[SimpleNamespace(text=text)], is_error=False)


def ask(agent, question="Combien d'heures dure la POO ?"):
    return asyncio.run(agent.ask(question))


def test_tool_call_then_cited_answer():
    llm = FakeLLM(tool_call("get_course_info", matiere="POO"),
                  text_answer(f"La POO dure 67,5 h [node:{POO}]."))
    mcp = FakeMCP({"get_course_info": POO_INFO})
    result = ask(GraphAgent(mcp, llm))
    assert mcp.calls == [("get_course_info", {"matiere": "POO"})]
    assert result["answer"] == f"La POO dure 67,5 h [node:{POO}]."
    assert result["citations"] == [{"type": "node", "id": POO}]
    assert result["llm_calls"] == 2 and result["input_tokens"] == 300 and result["output_tokens"] == 40
    # the tool result went back to the model as a function response
    last = llm.sent[1]["contents"][-1]
    assert last.parts[0].function_response.response["result"] == POO_INFO


def test_only_the_allowed_tools_are_declared():
    llm = FakeLLM(text_answer(REFUSAL))
    ask(GraphAgent(FakeMCP({}), llm, tools=graph_agent.GRAPH_TOOLS))
    assert llm.sent[0]["tools"] == graph_agent.GRAPH_TOOLS


def test_a_tool_outside_the_config_is_refused_without_calling_the_server():
    llm = FakeLLM(tool_call("search_documents", question="x"), text_answer(REFUSAL))
    mcp = FakeMCP({})
    result = ask(GraphAgent(mcp, llm, tools=graph_agent.GRAPH_TOOLS))
    assert mcp.calls == [] and "non autorisé" in result["tool_calls"][0]["error"]


def test_tool_call_limit_forces_an_answer():
    llm = FakeLLM(*[tool_call("get_course_info", matiere=f"x{i}") for i in range(2)], text_answer(REFUSAL))
    mcp = FakeMCP({"get_course_info": {"error": "Aucune matière"}})
    result = ask(GraphAgent(mcp, llm, max_tool_calls=2))
    assert len(mcp.calls) == 2
    assert llm.sent[2]["tools"] is None          # third model call: no tools offered, it must answer
    assert result["refused"] and result["answer"] == REFUSAL


def test_search_documents_gets_the_students_question_hidden_from_the_model():
    question = "En 2017, quelles entreprises accueillaient les stagiaires du département informatique ?"
    llm = FakeLLM(tool_call("search_documents", question="entreprises stagiaires 2017"), text_answer(REFUSAL))
    mcp = FakeMCP({"search_documents": {"passages": []}})
    agent = GraphAgent(mcp, llm)
    asyncio.run(agent.ask(question))
    assert mcp.calls == [("search_documents", {"question": "entreprises stagiaires 2017",
                                               "student_question": question})]
    declared = {d.name: d.parameters_json_schema for d in agent.declarations}
    assert "student_question" not in declared["search_documents"]["properties"]
    assert "student_question" in declared["get_ue"]["properties"]          # hidden only where the agent fills it


def test_prompt_separates_course_and_ue_coefficients():
    assert "credits_coefficient" in graph_agent.SYSTEM and "coefficient_ue" in graph_agent.SYSTEM


def test_empty_answer_becomes_the_refusal():
    result = ask(GraphAgent(FakeMCP({}), FakeLLM(text_answer(""))))
    assert result["answer"] == REFUSAL and result["refused"] and result["citations"] == []


def test_collect_sources_finds_node_and_passage_ids():
    nodes, passages = set(), {}
    collect_sources(POO_INFO, nodes, passages)
    collect_sources({"passages": [{"passage_id": 7, "text": "Forum"}]}, nodes, passages)
    assert nodes == {POO} and passages == {338: None, 413: None, 7: "Forum"}


def test_citations_parses_both_kinds_once():
    text = f"A [node:{POO}] B [passage:12] C [passage: 12] D [node:{POO}]"
    assert citations(text) == [{"type": "node", "id": POO}, {"type": "passage", "id": 12}]


# ------------------------------------------------------------------- the real MCP server over stdio

def test_real_mcp_server_over_stdio():
    from mcp_server import server
    try:
        server.run_query("RETURN 1")
    except server.GraphUnavailable:
        pytest.skip("Neo4j not reachable")

    async def go():
        llm = FakeLLM(tool_call("list_courses", filiere="informatique", semestre=2),
                      text_answer(f"- Programmation Orientée Objet C++ [node:{POO}]"))
        async with graph_agent.mcp_tools() as client:
            return await GraphAgent(client, llm).ask("matières du S2 en informatique ?")

    result = asyncio.run(go())
    assert result["tool_calls"][0]["error"] is None
    assert result["citations"] == [{"type": "node", "id": POO}]
