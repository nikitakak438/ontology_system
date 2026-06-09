#!/usr/bin/env python
"""load_questions_qdrant.py — загрузка банка вопросов в Qdrant (коллекция `questions`).

Берёт сгенерированные вопросы (questions/data/questions_clean.json — закрытые,
questions/data/open_questions_clean.json — открытые) и кладёт их в ту же локальную БД
`./qdrant_db`, что и `concept_pairs`, НЕ затрагивая последнюю.

Модель данных (по требованию: одна строка = пара понятий + связь):
  point_id = uuid5(index_a | index_b | relation)        # связь в нижнем регистре
  vector   = эмбеддинг reference_chunk пары (e5-base, косинус, префикс "passage: ")
             — общий эталон для всех ОТКРЫТЫХ вопросов пары (тот же текст, что и в concept_pairs)
  payload  = concept_a, concept_b, index_a, index_b, relation, reference_chunk, source_file,
             questions: [ {kind, question, question_type, options?, correct?, reference_answer?}, ... ]

Несколько вопросов одной пары+связи складываются в список `questions` ОДНОЙ точки.
Открытый ответ студента потом проверяется так: эмбеддинг ответа (префикс "query: ") · косинус
с вектором точки ≥ порога (см. UI/trainer_mode.py).

Зависимости (.venv-relations): qdrant-client, sentence-transformers.
Запуск из корня:
    .venv-relations/Scripts/python load_questions_qdrant.py --qdrant-path ./qdrant_db
    .venv-relations/Scripts/python load_questions_qdrant.py --query "что такое алфавит"   # демо-поиск
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Optional

try:  # UTF-8 вывод (иначе Windows-консоль cp1251 падает на кириллице)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ID_NAMESPACE = uuid.UUID("8f1d2c5a-2b7e-4c3a-9d6f-0a1b2c3d4e5f")  # тот же namespace, что и в load_qdrant.py


def point_id(index_a: str, index_b: str, relation: str) -> str:
    """Стабильный id точки: упорядоченная пара понятий + тип связи (нижний регистр)."""
    return str(uuid.uuid5(ID_NAMESPACE, f"{index_a}|{index_b}|{relation}"))


def _load_json(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def _question_view(q: dict) -> dict:
    """Облегчённое представление вопроса для payload (без дублирования ключей пары)."""
    if q.get("kind") == "open":
        return {
            "kind":             "open",
            "question":         q["question"],
            "question_type":    q.get("question_type"),
            "reference_answer": q.get("reference_answer", ""),
        }
    return {
        "kind":          "closed",
        "question":      q["question"],
        "question_type": q.get("type") or q.get("question_type"),
        "options":       q.get("options", []),
        "correct":       q.get("correct"),
    }


def group_points(closed: list[dict], open_: list[dict]) -> dict[str, dict]:
    """Сгруппировать все вопросы по (index_a, index_b, relation) → одна точка со списком вопросов."""
    points: dict[str, dict] = {}
    for q in [*closed, *open_]:
        idx_a = (q.get("index_a") or q.get("concept_a") or "").strip()
        idx_b = (q.get("index_b") or q.get("concept_b") or "").strip()
        rel   = (q.get("relation") or "").strip().lower()
        if not idx_a or not idx_b or not rel:
            continue
        pid = point_id(idx_a, idx_b, rel)
        if pid not in points:
            points[pid] = {
                "concept_a":       q.get("concept_a", idx_a.lower()),
                "concept_b":       q.get("concept_b", idx_b.lower()),
                "index_a":         idx_a,
                "index_b":         idx_b,
                "relation":        rel,
                "reference_chunk": q.get("reference_chunk") or q.get("source") or "",
                "source_file":     q.get("source_file"),
                "questions":       [],
            }
        # эталонный кусок берём непустой (для вектора и проверки открытых ответов)
        if not points[pid]["reference_chunk"]:
            points[pid]["reference_chunk"] = q.get("reference_chunk") or q.get("source") or ""
        points[pid]["questions"].append(_question_view(q))
    return points


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Загрузка банка вопросов в Qdrant (коллекция questions)")
    p.add_argument("--closed", default="questions/data/questions_clean.json")
    p.add_argument("--open",   dest="open_", default="questions/data/open_questions_clean.json")
    p.add_argument("--qdrant-path", default="./qdrant_db", help="папка встроенного Qdrant (без сервера)")
    p.add_argument("--qdrant-url", default=None, help="URL сервера Qdrant (вместо --qdrant-path)")
    p.add_argument("--collection", default="questions")
    p.add_argument("--model", default="intfloat/multilingual-e5-base",
                   help="модель эмбеддингов (та же, что у concept_pairs: e5-base 768-dim)")
    p.add_argument("--passage-prefix", default="passage: ")
    p.add_argument("--query-prefix", default="query: ")
    p.add_argument("--batch", type=int, default=32)
    p.add_argument("--query", default=None, help="только демо-поиск по коллекции questions (без загрузки)")
    p.add_argument("--top", type=int, default=5)
    args = p.parse_args(argv)

    from sentence_transformers import SentenceTransformer
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, PointStruct, VectorParams

    def make_client():
        return QdrantClient(url=args.qdrant_url) if args.qdrant_url else QdrantClient(path=args.qdrant_path)

    print(f"Загрузка модели эмбеддингов {args.model} ...")
    model = SentenceTransformer(args.model)

    # --- демо-поиск по уже загруженной коллекции ---
    if args.query:
        client = make_client()
        qv = model.encode([args.query_prefix + args.query], normalize_embeddings=True)[0]
        hits = client.query_points(args.collection, query=[float(x) for x in qv], limit=args.top).points
        print(f"\nЗапрос: {args.query!r}")
        for h in hits:
            pl = h.payload
            qs = pl.get("questions", [])
            print(f"  {h.score:.3f}  {pl['concept_a']} -> {pl['concept_b']}  [{pl['relation']}]  "
                  f"вопросов: {len(qs)}; пример: {qs[0]['question'] if qs else '—'}")
        client.close()
        return 0

    # --- загрузка ---
    closed = _load_json(Path(args.closed))
    open_  = _load_json(Path(args.open_))
    print(f"Закрытых вопросов: {len(closed)}  ·  открытых: {len(open_)}")

    points_data = group_points(closed, open_)
    print(f"Точек (пара+связь): {len(points_data)}")
    if not points_data:
        print("Нет данных для загрузки. Сначала сгенерируйте вопросы (см. questions/README.md).")
        return 1

    pids   = list(points_data.keys())
    texts  = [args.passage_prefix + (points_data[pid]["reference_chunk"] or
                                     f'{points_data[pid]["concept_a"]} {points_data[pid]["concept_b"]}')
              for pid in pids]
    print("Считаю эмбеддинги ...")
    vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=True, batch_size=args.batch)
    dim = len(vectors[0])

    # ВАЖНО: НЕ трогаем папку БД целиком (там лежит concept_pairs) — пересоздаём только нашу коллекцию.
    client = make_client()
    if client.collection_exists(args.collection):
        client.delete_collection(args.collection)
    client.create_collection(args.collection, vectors_config=VectorParams(size=dim, distance=Distance.COSINE))

    points = [
        PointStruct(id=pid, vector=[float(x) for x in v], payload=points_data[pid])
        for pid, v in zip(pids, vectors)
    ]
    client.upsert(args.collection, points=points)
    total = client.count(args.collection).count
    n_questions = sum(len(pd["questions"]) for pd in points_data.values())
    print(f"\nЗагружено точек: {total} в коллекцию '{args.collection}' (dim={dim}, cosine); "
          f"всего вопросов в payload: {n_questions}.")

    # сосуществование с concept_pairs
    try:
        cp = client.count("concept_pairs").count
        print(f"Коллекция concept_pairs на месте: {cp} точек.")
    except Exception:
        print("Внимание: коллекция concept_pairs не найдена (запустите load_qdrant.py).")

    target = args.qdrant_url or args.qdrant_path
    print(f"\nГотово. БД: {target} · коллекция: {args.collection}")
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
