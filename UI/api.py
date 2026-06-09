"""api.py — бэкенд тренажёра (FastAPI), читает вопросы из Qdrant, проверяет ответы NLI.

Только тренажёр (режим поиска удалён). Вопросы лежат в коллекции `questions` основной БД
(`../qdrant_db`, см. ../load_questions_qdrant.py): одна точка = пара понятий+связь, в payload —
список вопросов (closed/open). На старте разворачиваем точки в плоский список с устойчивым
question_id = f"{point_id}#{i}".

Открытые ответы проверяются RU-NLI (entailment/contradiction) между эталоном и ответом — ловит
противоположный смысл (см. UI/eval/, F1 0.72→0.92). Закрытые — точным совпадением.

Запуск (из папки UI, окружение .venv-relations):
    python -m uvicorn api:app --port 8000
затем открыть http://localhost:8000/  (фронтенд отдаётся самим бэкендом, API под /api).
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from trainer_mode import Question, Trainer

# ── Конфигурация ─────────────────────────────────────────────────────────────
REPO_ROOT    = Path(__file__).resolve().parent.parent        # .../DiGr
QDRANT_PATH  = os.environ.get("QDRANT_PATH", str(REPO_ROOT / "qdrant_db"))
COLLECTION   = os.environ.get("QUESTIONS_COLLECTION", "questions")
NLI_MODEL    = os.environ.get("NLI_MODEL", "cointegrated/rubert-base-cased-nli-threeway")
EMBED_MODEL  = os.environ.get("EMBED_MODEL", "intfloat/multilingual-e5-base")
FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"

# Открытый ответ — ГИБРИД: верно ⇔ cos ≥ COS_GATE И nli_score ≥ NLI_THRESHOLD.
# nli_score = mean_entailment − max_contradiction. Пороги подобраны на UI/eval:
#   NLI_THRESHOLD=0.6 — лучший F1 (≈0.92, recall 1.0, ловит ~97% противоречий);
#   COS_GATE=0.80 — низкий тематический гейт «вообще про это ли» (страховка, не режет верные).
NLI_THRESHOLD = float(os.environ.get("NLI_THRESHOLD", "0.6"))
COS_GATE      = float(os.environ.get("COS_GATE", "0.80"))


def _load_questions(client, collection: str) -> list[Question]:
    """Развернуть точки коллекции (пара+связь со списком вопросов) в плоский список Question."""
    out: list[Question] = []
    offset = None
    while True:
        points, offset = client.scroll(
            collection, with_payload=True, with_vectors=False, limit=256, offset=offset
        )
        for pt in points:
            pl = pt.payload or {}
            pid = str(pt.id)
            for i, q in enumerate(pl.get("questions", [])):
                out.append(Question(
                    question_id=f"{pid}#{i}",
                    point_id=pid,
                    kind=q.get("kind", "open"),
                    question=q.get("question", ""),
                    question_type=q.get("question_type") or "",
                    concept_a=pl.get("concept_a", ""),
                    concept_b=pl.get("concept_b", ""),
                    relation=pl.get("relation", ""),
                    reference_chunk=pl.get("reference_chunk", ""),
                    options=q.get("options", []) or [],
                    correct=q.get("correct"),
                    reference_answer=q.get("reference_answer", "") or "",
                ))
        if offset is None:
            break
    return out


@asynccontextmanager
async def lifecycle(app: FastAPI):
    from qdrant_client import QdrantClient
    from sentence_transformers import SentenceTransformer
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    if not Path(QDRANT_PATH).exists():
        raise RuntimeError(
            f"Qdrant БД не найдена: {QDRANT_PATH}. Сначала запустите load_qdrant.py и "
            f"load_questions_qdrant.py из корня проекта."
        )

    print(f"    Подключаюсь к Qdrant: {QDRANT_PATH}")
    client = QdrantClient(path=QDRANT_PATH)
    if not client.collection_exists(COLLECTION):
        raise RuntimeError(f"Коллекция '{COLLECTION}' не найдена. Запустите load_questions_qdrant.py.")

    print(f"    Загрузка NLI-модели {NLI_MODEL} ...")
    tok = AutoTokenizer.from_pretrained(NLI_MODEL)
    nli = AutoModelForSequenceClassification.from_pretrained(NLI_MODEL)
    nli.eval()
    print(f"    Загрузка эмбеддера {EMBED_MODEL} (косинусный гейт) ...")
    embed = SentenceTransformer(EMBED_MODEL)

    questions = _load_questions(client, COLLECTION)
    by_id = {q.question_id: q for q in questions}
    print(f"    Загружено вопросов: {len(questions)} "
          f"(closed: {sum(q.kind=='closed' for q in questions)}, "
          f"open: {sum(q.kind=='open' for q in questions)}).")

    trainer = Trainer(nli, tok, embed, nli_threshold=NLI_THRESHOLD, cos_gate=COS_GATE)

    app.state.client = client
    app.state.trainer = trainer
    app.state.questions = questions
    app.state.by_id = by_id
    print(f"    Gotovo. Open answers: cos >= {COS_GATE} AND nli_score >= {NLI_THRESHOLD}")
    yield
    client.close()


app = FastAPI(title="DiGr Trainer", version="3.0.0", lifespan=lifecycle)


class CheckAnswerRequest(BaseModel):
    question_id: str
    user_answer: str | None = None   # для открытых
    selected: str | None = None      # для закрытых


def _perform_check(by_id, trainer, body: CheckAnswerRequest) -> dict:
    q: Question | None = by_id.get(body.question_id)
    if q is None:
        return {"error": "Question not found"}
    res = trainer.check_answer(q, user_answer=body.user_answer, selected=body.selected)
    gold = q.correct if q.kind == "closed" else q.reference_answer
    res.update({
        "kind": q.kind,
        "gold_answer": gold,
        "source_sentence": q.reference_chunk,
        "concept_a": q.concept_a,
        "concept_b": q.concept_b,
        "relation": q.relation,
    })
    return res


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/questions")
async def get_questions(request: Request):
    qs = request.app.state.questions
    return {"questions": [q.public() for q in qs]}


@app.post("/api/check_answer")
async def check_answer(body: CheckAnswerRequest, request: Request):
    try:
        result = await asyncio.to_thread(
            _perform_check, request.app.state.by_id, request.app.state.trainer, body
        )
        if "error" in result:
            raise HTTPException(status_code=404, detail=result["error"])
        return {"result": result}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# Фронтенд отдаётся самим бэкендом (API под /api, поэтому монтируем последним).
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


if __name__ == "__main__":
    uvicorn.run("api:app", host="0.0.0.0", port=8000, reload=False)
