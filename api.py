"""HTTP API on top of the existing pipeline (followup.ask_with_context), and the GraphRAG agent (POST /agent/ask).

Run:  uvicorn api:app --reload --port 8000
Docs: http://localhost:8000/docs
"""
import config  # noqa: F401  (reads .env into the environment, must come first)

import asyncio
import json
import logging
import os
import re
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints

logger = logging.getLogger("api")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

# Only needed when the page comes from ANOTHER origin than the API. In production the API serves the page itself
# (FRONTEND_DIST below), and in development Vite forwards the calls (frontend/vite.config.js): same origin, no CORS.
ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "http://localhost:5173").split(",")
                   if o.strip()]
# the React build (npm run build). Served at "/" when it exists; without it the API works alone (development).
FRONTEND_DIST = Path(os.environ.get("FRONTEND_DIST", "frontend/dist"))
# 1 (default): answer through the LangGraph graph (graph.py); 0: the original followup.ask_with_context.
# Both give the same answer and sources (tests/test_graph.py); the /ask response format is the same.
USE_LANGGRAPH = os.environ.get("USE_LANGGRAPH", "1") == "1"
FEEDBACK_FILE = Path(os.environ.get("FEEDBACK_FILE", "feedback.jsonl"))
RATE_LIMIT = 20          # requests...
RATE_WINDOW = 60.0       # ...per this many seconds, per client IP
STATUS_FILE = Path("documents_status.json")   # edited by hand; its "titre" fields name the sources

INTERNAL_ERROR = "Une erreur interne est survenue. Réessayez plus tard."
TOO_MANY = "Trop de requêtes. Attendez une minute puis réessayez."

# filled once by lifespan(): the modules of the pipeline (they load the model and the embeddings on import)
# and the documents' titles
pipeline = {}


def load_titles(path=STATUS_FILE):
    """{file name: title} from the "titre" fields of documents_status.json.
    A missing or empty title is left out: the file name is shown instead. A broken file gives no titles
    (and a warning in the logs) rather than stopping the API."""
    try:
        documents = json.loads(path.read_text(encoding="utf-8")).get("documents", {})
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError) as e:
        logger.warning("%s cannot be read (%s): file names are shown instead of titles", path, e)
        return {}
    titles = {}
    for name, info in documents.items():
        title = info.get("titre") if isinstance(info, dict) else None
        if isinstance(title, str) and title.strip():
            titles[name] = title.strip()
    return titles


@asynccontextmanager
async def lifespan(app):
    if not os.environ.get("GEMINI_API_KEY"):
        # ask.py would call SystemExit on import; fail with a readable message instead
        raise RuntimeError("GEMINI_API_KEY is not set: copy .env.example to .env and put your key in it.")
    import ask            # its Gemini client has a timeout (ask.TIMEOUT_MS)
    import build_prompt
    import followup
    import graph          # compiles the LangGraph graph once

    pipeline.update(ask=ask, build_prompt=build_prompt, followup=followup, graph=graph, titles=load_titles())
    logger.info("Pipeline loaded: %d chunks, embeddings %s, %d document titles", len(build_prompt.chunks),
                build_prompt.embeddings.shape, len(pipeline["titles"]))
    untitled = sorted({c["source"] for c in build_prompt.chunks} - set(pipeline["titles"]))
    if untitled:
        logger.warning("No \"titre\" in %s for: %s (file name shown instead)", STATUS_FILE, ", ".join(untitled))
    yield
    await agent_runtime.close()
    pipeline.clear()


app = FastAPI(title="Assistant ENICarthage", version="1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    """Last safety net: the details go to the logs, never to the client."""
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR})


# ------------------------------------------------------------------ rate limit

class RateLimiter:
    """At most `limit` requests per `window` seconds per IP, kept in memory (one process only)."""

    def __init__(self, limit, window):
        self.limit, self.window = limit, window
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key):
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True

    def reset(self):
        with self.lock:
            self.hits.clear()


limiter = RateLimiter(RATE_LIMIT, RATE_WINDOW)


def rate_limited(request: Request):
    ip = request.client.host if request.client else "unknown"
    if not limiter.allow(ip):
        raise HTTPException(status_code=429, detail=TOO_MANY)


# --------------------------------------------------------------------- schemas

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class AskRequest(BaseModel):
    question: Question
    previous: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class Source(BaseModel):
    n: int          # the number cited in the answer: [n]
    source: str     # readable title from documents_status.json ("titre"), or the file name if it has none
    file: str       # the file name in documents/
    page: int
    text: str


class AskResponse(BaseModel):
    answer: str
    sources: list[Source]
    corrected_query: str | None   # the question after typo/accent fixes; null when nothing changed


class FeedbackRequest(BaseModel):
    question: Question
    answer: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2_000)] | None = None


class Health(BaseModel):
    status: str
    chunks: int
    model_loaded: bool


# ------------------------------------------------------------------- endpoints

def cited_numbers(answer, count):
    """The [n] numbers matching the sources returned by ask_with_context, in the same order.
    It keeps the cited numbers between 1 and len(selected), sorted: those are the smallest
    numbers >= 1, so the first `count` of them are exactly the ones it kept."""
    cited = sorted({int(n) for n in re.findall(r"\[(\d+)\]", answer)})
    return [n for n in cited if n >= 1][:count]


@app.get("/health", response_model=Health)
def health():
    bp = pipeline.get("build_prompt")
    return Health(
        status="ok" if bp else "loading",
        chunks=len(bp.chunks) if bp else 0,
        model_loaded=bool(bp and bp.model is not None),
    )


@app.post("/ask", response_model=AskResponse, dependencies=[Depends(rate_limited)])
def ask_endpoint(body: AskRequest):
    ask, followup, graph = pipeline["ask"], pipeline["followup"], pipeline["graph"]
    titles = pipeline.get("titles", {})
    try:
        if USE_LANGGRAPH:
            answer, sources, corrected = graph.run(body.question, body.previous or None)
        else:
            answer, sources = followup.ask_with_context(body.question, body.previous or None)
            corrected = graph.corrected_query(body.question)
    except ask.GeminiUnavailable as e:
        raise HTTPException(status_code=503, detail=e.user_message)
    except Exception:
        logger.exception("answering failed for question %r (USE_LANGGRAPH=%s)", body.question, USE_LANGGRAPH)
        raise HTTPException(status_code=500, detail=INTERNAL_ERROR)

    numbers = cited_numbers(answer, len(sources))
    return AskResponse(
        answer=answer,
        sources=[Source(n=n, source=titles.get(c["source"], c["source"]), file=c["source"],
                        page=c["page"], text=c["text"])
                 for n, c in zip(numbers, sources)],
        corrected_query=corrected,
    )


feedback_lock = threading.Lock()


@app.post("/feedback", status_code=201, dependencies=[Depends(rate_limited)])
def feedback(body: FeedbackRequest):
    line = {"timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"), **body.model_dump()}
    with feedback_lock, open(FEEDBACK_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return {"saved": True}


# ------------------------------------------------------------------- GraphRAG agent

class AgentAskRequest(BaseModel):
    question: Question


class Citation(BaseModel):
    type: str              # "node" (graph) or "passage" (chunk of a document)
    id: str | int


class Grounding(BaseModel):
    status: str            # "verified", "failed_then_refused", "failed" or "not_checked" (refusal)
    verified: int          # checks passed (cited ids that exist, numbers that match their source)
    total: int
    failures: list[str]    # why each failed check failed (French)


class Tokens(BaseModel):
    input: int
    output: int            # thinking tokens included


class AgentAskResponse(BaseModel):
    answer: str
    refused: bool
    citations: list[Citation]
    grounding: Grounding
    retried: bool          # the grounding check failed once and the model answered again
    latency_seconds: float
    tokens: Tokens
    llm_calls: int
    tool_calls: list[dict]  # [{"name", "args", "error"}]


class AgentRuntime:
    """The agent and its MCP server subprocess, started on the first /agent/ask call (so /ask never pays for it).
    A dedicated task opens and closes the MCP client: anyio requires both in the same task."""

    def __init__(self):
        self.agent, self.task, self.error = None, None, None
        self.lock = self.ready = self.stop = None

    async def get(self):
        if self.lock is None:
            self.lock = asyncio.Lock()
        async with self.lock:
            if self.agent is None:
                self.ready, self.stop, self.error = asyncio.Event(), asyncio.Event(), None
                self.task = asyncio.create_task(self.run())
                await self.ready.wait()
                if self.agent is None:
                    raise RuntimeError("the agent could not start") from self.error
            return self.agent

    async def run(self):
        from agent.graph_agent import GraphAgent, mcp_tools
        from agent.grounding import Checker, GraphLookup
        from agent.llm import GeminiLLM
        try:
            async with mcp_tools() as client:
                self.agent = GraphAgent(client, GeminiLLM(), checker=Checker(GraphLookup()))
                logger.info("GraphRAG agent ready (MCP server started)")
                self.ready.set()
                await self.stop.wait()
        except Exception as e:
            logger.exception("GraphRAG agent stopped")
            self.error = e
        finally:
            self.agent = None
            self.ready.set()

    async def close(self):
        if self.task is not None:
            self.stop.set()
            await self.task
            self.task = None


agent_runtime = AgentRuntime()


def grounding_of(result):
    g = result.get("grounding")
    if g is None:
        return Grounding(status="not_checked", verified=0, total=0, failures=[])
    status = "failed_then_refused" if g.get("refused") else "verified" if g["ok"] else "failed"
    return Grounding(status=status, verified=g["verified"], total=g["total"],
                     failures=[f["reason"] for f in g["failures"]])


@app.post("/agent/ask", response_model=AgentAskResponse, dependencies=[Depends(rate_limited)])
async def agent_ask(body: AgentAskRequest):
    """The GraphRAG agent: Neo4j graph + document search through MCP, answer checked against the graph."""
    from agent.llm import LLMUnavailable
    try:
        agent = await agent_runtime.get()
        result = await agent.ask(body.question)
    except LLMUnavailable:
        raise HTTPException(status_code=503, detail=pipeline["ask"].BUSY_MESSAGE)
    except Exception:
        logger.exception("agent failed for question %r", body.question)
        raise HTTPException(status_code=500, detail=INTERNAL_ERROR)
    return AgentAskResponse(
        answer=result["answer"], refused=result["refused"],
        citations=[Citation(**c) for c in result["citations"]], grounding=grounding_of(result),
        retried=result["retried"], latency_seconds=result["seconds"],
        tokens=Tokens(input=result["input_tokens"], output=result["output_tokens"]),
        llm_calls=result["llm_calls"], tool_calls=result["tool_calls"])


# ------------------------------------------------------------------- web page
# Mounted last, so /ask, /health, /feedback and /docs keep priority over the files.
if (FRONTEND_DIST / "index.html").exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
    logger.info("Serving the web interface from %s", FRONTEND_DIST)
else:
    logger.info("No %s/index.html: API only (run `npm run build` in frontend/ to serve the page)", FRONTEND_DIST)
