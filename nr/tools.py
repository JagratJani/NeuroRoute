import ast
import logging
import math
import operator
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from threading import Lock, Thread

from fastapi import FastAPI, HTTPException

from nr.contracts import Expression, Passage, Search
from nr.media_tools import router as media_router

INDEX_LOCK = Lock()


def warm_index():
    try:
        with INDEX_LOCK:
            index()
    except Exception:
        logging.getLogger(__name__).exception("Could not warm the retrieval index")


@asynccontextmanager
async def lifespan(app):
    Thread(target=warm_index, daemon=True, name="retrieval-warmup").start()
    yield


app = FastAPI(title="NeuroRoute tools", lifespan=lifespan)
app.include_router(media_router)
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}


def evaluate(node):
    if isinstance(node, ast.Constant) and type(node.value) in (float, int):
        result = node.value
    elif isinstance(node, ast.BinOp) and type(node.op) in OPS:
        result = OPS[type(node.op)](evaluate(node.left), evaluate(node.right))
    elif isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
        result = OPS[type(node.op)](evaluate(node.operand))
    else:
        raise ValueError("Unsupported expression")
    if abs(result) > 1e15 or not math.isfinite(result):
        raise ValueError("Number outside supported range")
    return result


@app.post("/calculate")
def calculate(req: Expression):
    try:
        return {"result": evaluate(ast.parse(req.text.strip(), mode="eval").body)}
    except (ValueError, SyntaxError, ArithmeticError, RecursionError) as exc:
        raise HTTPException(422, "Invalid arithmetic expression") from exc


@lru_cache(maxsize=1)
def index():
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2", device="cpu")
    passages = [(p.stem, para.strip()) for p in sorted(Path("knowledge").glob("*.txt"))
                for para in p.read_text(encoding="utf-8").split("\n\n") if para.strip()]
    if not passages:
        return model, passages, None
    vectors = model.encode([p[1] for p in passages], normalize_embeddings=True)
    return model, passages, vectors


@app.post("/retrieve", response_model=list[Passage])
def retrieve(req: Search):
    with INDEX_LOCK:
        model, passages, vectors = index()
    if not passages:
        return []
    scores = vectors @ model.encode(req.text, normalize_embeddings=True)
    return [Passage(source=passages[i][0], text=passages[i][1], score=float(scores[i]))
            for i in scores.argsort()[::-1][:3]]


@app.get("/health")
def health():
    return {"status": "ok"}
