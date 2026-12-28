"""GraphRAG agent: Gemini decides which MCP tools to call, then answers in French with its sources cited as
[node:<id>] or [passage:<id>]. A grounding check (agent/grounding.py) verifies the answer before it is returned.

The tools are reached through an MCP client (the server of mcp_server/server.py, started as a subprocess over stdio),
never by importing their functions: the agent only knows what the server announces (list_tools).

    START -> call_model --(tool calls)--> run_tools --> call_model ...      (at most MAX_TOOL_CALLS tool calls)
                        \\--(answer)----> check --(grounded, or refusal)------------------> END
                                                 \\--(failed, first time: feedback)--> call_model
                                                 \\--(failed again)--> refusal -----------> END

Usage:  python -m agent.graph_agent "quelles matières du semestre 3 en informatique ?"
"""
import asyncio
import json
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional, TypedDict

from google.genai import types
from langgraph.graph import END, START, StateGraph
from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
REFUSAL = "Je ne trouve pas cette information dans les documents officiels."
MAX_TOOL_CALLS = 6
GRAPH_TOOLS = ["list_courses", "get_course_info", "get_ue"]
ALL_TOOLS = GRAPH_TOOLS + ["search_documents"]
CITATION = re.compile(r"\[(node|passage):\s*([^\]\s]+)\s*\]")
# tool arguments filled by the agent itself, never by the model: hidden from the declarations given to Gemini
AGENT_ARGUMENTS = {"search_documents": {"student_question"}}

SYSTEM = f"""Tu es l'assistant des élèves ingénieurs de l'École Nationale d'Ingénieurs de Carthage (ENICarthage).
Tu réponds à leurs questions sur la scolarité à l'aide des outils, qui interrogent le graphe des plans d'études
et les documents officiels de l'école.

Règles :
1. Cherche l'information avec les outils. N'utilise jamais tes connaissances générales.
2. Réponds en français, uniquement avec des faits présents dans les résultats des outils.
3. Cite chaque fait juste après lui : [node:<id>] pour un élément du graphe (son champ "id"), [passage:<passage_id>]
   pour un passage de document. Un seul identifiant par crochet, recopié exactement.
4. Pour une matière, cite le nœud de la matière (son "id") dans la phrase qui donne ses heures ou ses crédits ;
   pour le coefficient d'une UE, cite le nœud de l'UE.
5. Le coefficient d'une matière est son champ "credits_coefficient". "coefficient_ue" est le coefficient de l'UE
   entière : ne le donne que si la question porte sur l'UE.
6. Écris les nombres en chiffres, comme dans les résultats (par exemple 22,5 h).
7. Si les outils ne donnent pas l'information demandée, réponds exactement « {REFUSAL} » et rien d'autre.
8. Sois bref. Pour plusieurs matières, fais une liste à puces avec une citation par ligne.
"""

logger = logging.getLogger("agent")


class AgentState(TypedDict, total=False):
    question: str
    contents: list           # the conversation sent to Gemini (google.genai types.Content)
    pending: list            # tool calls asked by the last model answer
    tool_log: list           # [{"name", "args", "error"}] every tool call made
    node_ids: list           # node ids seen in the tool results
    passages: dict           # {passage id: text, or None when the tool gave only the id}
    answer: str
    grounding: Optional[dict]
    retried: bool            # the grounding feedback has been sent once
    llm_calls: int
    input_tokens: int
    output_tokens: int


def collect_sources(data, node_ids, passages):
    """Add every node id and passage id found in a tool result (any depth) to node_ids / passages."""
    if isinstance(data, dict):
        if "passage_id" in data:
            passages[data["passage_id"]] = data.get("text")
        for key, value in data.items():
            if key in ("id", "ue_id") and isinstance(value, str):
                node_ids.add(value)
            elif key == "passage_ids" and isinstance(value, list):
                for p in value:
                    passages.setdefault(p, None)
            else:
                collect_sources(value, node_ids, passages)
    elif isinstance(data, list):
        for item in data:
            collect_sources(item, node_ids, passages)


def citations(answer):
    """[{"type": "node" | "passage", "id": ...}] in order, without duplicates. Passage ids become ints."""
    seen, result = set(), []
    for kind, value in CITATION.findall(answer or ""):
        if kind == "passage" and value.isdigit():
            value = int(value)
        if (kind, value) not in seen:
            seen.add((kind, value))
            result.append({"type": kind, "id": value})
    return result


def without_agent_arguments(tool_name, schema):
    """The tool's JSON schema without the arguments the agent fills itself (AGENT_ARGUMENTS)."""
    hidden = AGENT_ARGUMENTS.get(tool_name, set())
    if not hidden or not schema:
        return schema
    return {**schema, "properties": {k: v for k, v in schema.get("properties", {}).items() if k not in hidden},
            "required": [r for r in schema.get("required", []) if r not in hidden]}


def is_refusal(answer):
    return (answer or "").strip().lstrip("«\"' ").startswith(REFUSAL[:34])


def server_parameters():
    """How to start the MCP server: this Python, `-m mcp_server.server`, in the project folder. The variables the
    server needs are passed on (the subprocess only gets a minimal environment by default)."""
    keep = ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD", "HF_HUB_OFFLINE", "HF_HOME", "SEARCH_MODE")
    return StdioServerParameters(command=sys.executable, args=["-m", "mcp_server.server"], cwd=str(ROOT),
                                 env={k: os.environ[k] for k in keep if k in os.environ})


@asynccontextmanager
async def mcp_tools():
    """An MCP client connected to a new server subprocess, closed (and the subprocess stopped) on exit."""
    async with Client(server_parameters(), read_timeout_seconds=120) as client:
        yield client


class GraphAgent:
    """One agent = one MCP client + one LLM + the tools it may use + an optional grounding checker.

    checker(answer, node_ids, passages) -> {"ok": bool, "failures": [...], ...} (agent/grounding.py).
    enforce=False runs the checker for the metrics only: the answer is returned even if the check fails."""

    def __init__(self, client, llm, tools=ALL_TOOLS, checker=None, enforce=True, max_tool_calls=MAX_TOOL_CALLS):
        self.client, self.llm, self.tools = client, llm, list(tools)
        self.checker, self.enforce, self.max_tool_calls = checker, enforce, max_tool_calls
        self.declarations = None
        self.graph = self.build_graph()

    async def tool_declarations(self):
        """The allowed tools as Gemini function declarations, from the server's own list (asked once)."""
        if self.declarations is None:
            listed = (await self.client.list_tools()).tools
            self.declarations = [
                types.FunctionDeclaration(name=t.name, description=t.description,
                                          parameters_json_schema=without_agent_arguments(
                                              t.name, getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)))
                for t in listed if t.name in self.tools]
        return self.declarations

    # ------------------------------------------------------------------- nodes

    async def call_model(self, state: AgentState) -> dict:
        budget_left = self.max_tool_calls - len(state.get("tool_log", []))
        tools = await self.tool_declarations() if budget_left > 0 else None   # no budget: the model must answer
        reply = await self.llm.generate(state["contents"], SYSTEM, tools)
        contents = state["contents"] + ([reply.content] if reply.content is not None else [])
        return {"contents": contents, "pending": reply.calls if tools else [], "answer": reply.text,
                "llm_calls": state.get("llm_calls", 0) + 1,
                "input_tokens": state.get("input_tokens", 0) + reply.input_tokens,
                "output_tokens": state.get("output_tokens", 0) + reply.output_tokens}

    async def run_tools(self, state: AgentState) -> dict:
        log = list(state.get("tool_log", []))
        node_ids, passages = set(state.get("node_ids", [])), dict(state.get("passages", {}))
        parts = []
        for call in state["pending"]:
            if call["name"] not in self.tools:
                data = {"error": f"Outil inconnu ou non autorisé : {call['name']}."}
            elif len(log) >= self.max_tool_calls:
                data = {"error": "Limite d'appels d'outils atteinte : réponds avec ce que tu as."}
            else:
                if call["name"] == "search_documents":
                    # the archive filter and the number of passages follow the student's words, as in the RAG
                    call = {**call, "args": {**call["args"], "student_question": state["question"]}}
                result = await self.client.call_tool(call["name"], call["args"])
                text = result.content[0].text if result.content else "{}"
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    data = {"error": text}
                if not result.is_error:
                    collect_sources(data, node_ids, passages)
            log.append({"name": call["name"], "args": call["args"], "error": data.get("error")})
            parts.append(types.Part.from_function_response(name=call["name"], response={"result": data}))
        contents = state["contents"] + [types.Content(role="user", parts=parts)]
        return {"contents": contents, "pending": [], "tool_log": log, "node_ids": sorted(node_ids),
                "passages": passages}

    async def check(self, state: AgentState) -> dict:
        answer = state.get("answer") or ""
        if not answer or is_refusal(answer):
            return {"answer": REFUSAL if not answer else answer, "grounding": None}
        if self.checker is None:
            return {"grounding": None}
        result = await asyncio.to_thread(self.checker, answer, state.get("node_ids", []), state.get("passages", {}))
        if result["ok"] or not self.enforce:
            return {"grounding": result}
        if not state.get("retried"):
            feedback = ("Vérification de ta réponse : ces citations ou ces nombres ne sont pas confirmés par les "
                        "résultats des outils :\n- " + "\n- ".join(f["reason"] for f in result["failures"]) +
                        f"\nCorrige ta réponse avec uniquement les résultats des outils, ou réponds « {REFUSAL} ».")
            return {"grounding": result, "retried": True,
                    "contents": state["contents"] + [types.Content(role="user", parts=[types.Part(text=feedback)])]}
        return {"grounding": {**result, "refused": True}, "answer": REFUSAL}

    # ------------------------------------------------------------------- edges

    def after_model(self, state: AgentState) -> str:
        return "run_tools" if state.get("pending") else "check"

    def after_check(self, state: AgentState) -> str:
        g = state.get("grounding")
        if g and not g["ok"] and self.enforce and not g.get("refused") and state.get("answer") != REFUSAL:
            return "call_model"           # feedback sent: one more try
        return END

    def build_graph(self):
        g = StateGraph(AgentState)
        g.add_node("call_model", self.call_model)
        g.add_node("run_tools", self.run_tools)
        g.add_node("check", self.check)
        g.add_edge(START, "call_model")
        g.add_conditional_edges("call_model", self.after_model, ["run_tools", "check"])
        g.add_edge("run_tools", "call_model")
        g.add_conditional_edges("check", self.after_check, ["call_model", END])
        return g.compile()

    async def ask(self, question):
        """Answer one question. Returns a JSON-ready dict (answer, citations, grounding, tools, tokens, seconds)."""
        start = time.perf_counter()
        first = types.Content(role="user", parts=[types.Part(text=question)])
        state: Any = await self.graph.ainvoke({"question": question, "contents": [first]},
                                              {"recursion_limit": 4 * self.max_tool_calls + 10})
        answer = state.get("answer") or REFUSAL
        return {
            "question": question, "answer": answer, "refused": is_refusal(answer),
            "citations": [] if is_refusal(answer) else citations(answer),
            "grounding": state.get("grounding"), "retried": bool(state.get("retried")),
            "tool_calls": state.get("tool_log", []), "llm_calls": state.get("llm_calls", 0),
            "input_tokens": state.get("input_tokens", 0), "output_tokens": state.get("output_tokens", 0),
            "seconds": round(time.perf_counter() - start, 2),
        }


async def main(question):
    import config  # noqa: F401  (GEMINI_API_KEY and NEO4J_* from .env)
    from agent.grounding import Checker, GraphLookup
    from agent.llm import GeminiLLM

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    async with mcp_tools() as client:
        agent = GraphAgent(client, GeminiLLM(), checker=Checker(GraphLookup()))
        result = await agent.ask(question)
    print("\n" + result["answer"] + "\n")
    print(json.dumps({k: result[k] for k in ("citations", "grounding", "tool_calls", "llm_calls", "input_tokens",
                                             "output_tokens", "seconds")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:])))
