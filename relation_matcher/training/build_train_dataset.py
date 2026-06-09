#!/usr/bin/env python
"""build_train_dataset.py — обучающий датасет (кусок + тип связи) из РЕАЛЬНЫХ кусков.

Для каждой сопоставленной пары онтологии (pairs_resolved.json) извлекает из
объединённого учебника несколько окон совместной встречаемости (DSL), размечает
понятия маркерами [ENT1]/[ENT2] и формирует примеры {concept1, concept2, text, label}
в формате train_model.py. Метки унифицируются: Inheritance -> generalization,
остальные в нижний регистр (Aggregation->aggregation, Input->input, ...).
Опционально подмешивает старый train_dataset.json (там есть редкие классы).

Запуск (из корня; окружение .venv-relations — нужны DSL+PyYAML и pymorphy3):
    python relation_matcher/training/build_train_dataset.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

REPO = Path(__file__).resolve().parents[2]
for _p in (REPO, REPO / "src", REPO / "relation_matcher"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import build_chunks_dataset as B  # noqa: E402
from dsl import ActorDslEngine  # noqa: E402
from predict_relations import mark_entities  # noqa: E402

LABEL_MAP = {"inheritance": "generalization"}  # UML-синонимы


def norm_label(t: str) -> str:
    return LABEL_MAP.get(t.lower(), t.lower())


def _abs(path: str) -> str:
    return path if os.path.isabs(path) else str(REPO / path)


def make_opts(window_blocks: int, top_k: int, max_chunk_chars: int) -> SimpleNamespace:
    return SimpleNamespace(
        window_blocks=window_blocks,
        max_chunk_chars=max_chunk_chars, no_clean=False, debug=False,
        top_k=top_k, cue_words=B.DEFAULT_CUE_WORDS,
    )


def build_real(tex: str, config_dir: str, pairs_path: str,
               window_blocks: int, top_k: int, max_chunk_chars: int) -> list[dict]:
    """Реальные примеры из учебника: текстовый поиск пар (CONTEXT) + разметка [ENT1]/[ENT2].

    Пары берутся ПРЯМО из онтологии (pairs_w_relation.json: name1/name2/type) — понятия
    ищутся в тексте по словоформам, resolve в индексы DSL не нужен."""
    doc = B.load_document(tex, config_dir)
    full = doc.root.text
    engine = ActorDslEngine()
    blocks = B.load_semantic_blocks(engine, doc)
    block_index = B.BlockIndex(blocks)
    opts = make_opts(window_blocks, top_k, max_chunk_chars)
    source = Path(tex).name

    data = json.loads(Path(pairs_path).read_text(encoding="utf-8"))
    rels = data.get("relations", data) if isinstance(data, dict) else data
    out: list[dict] = []
    for r in rels:
        n1 = r.get("name1") or r.get("a")
        n2 = r.get("name2") or r.get("b")
        t = r.get("type") or r.get("relation_type")
        if not (n1 and n2 and t):
            continue
        recs = B.build_records_for_pair(n1, n2, engine, doc, full, block_index, source, opts,
                                        relation_type=t)
        for rec in recs:
            marked = mark_entities(rec.reference_chunk, n1, n2)
            if "[ENT1]" not in marked or "[ENT2]" not in marked:
                continue  # без обоих маркеров пример бесполезен для обучения
            out.append({"concept1": n1, "concept2": n2, "text": marked, "label": norm_label(t)})
    return out


def load_old(path: str) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [{"concept1": x["concept1"], "concept2": x["concept2"],
             "text": x["text"], "label": norm_label(x["label"])} for x in data]


def dedup_and_clean(items: list[dict]) -> list[dict]:
    seen: set = set()
    uniq: list[dict] = []
    for it in items:
        key = (it["concept1"], it["concept2"], it["text"], it["label"])
        if key not in seen:
            seen.add(key)
            uniq.append(it)
    # убрать конфликты: один и тот же (c1, c2, text) с разными метками
    grp: dict = defaultdict(set)
    for it in uniq:
        grp[(it["concept1"], it["concept2"], it["text"])].add(it["label"])
    return [it for it in uniq if len(grp[(it["concept1"], it["concept2"], it["text"])]) == 1]


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Обучающий датасет из реальных кусков учебника")
    p.add_argument("--tex", default="data/all_lectures.tex")
    p.add_argument("--config-dir", default="config/formats")
    p.add_argument("--pairs", default="pairs_w_relation.json")
    p.add_argument("--old", default="relation_matcher/train_dataset.json")
    p.add_argument("--out", default="relation_matcher/train_dataset_v3.json")
    p.add_argument("--real-out", default="relation_matcher/train_dataset_v3_real.json")
    p.add_argument("--window-blocks", type=int, default=2)
    p.add_argument("--top-k", type=int, default=4)
    p.add_argument("--max-chunk-chars", type=int, default=400)
    p.add_argument("--no-old", action="store_true", help="не подмешивать старый датасет")
    args = p.parse_args(argv)

    print(f"Парсинг {args.tex} и извлечение реальных кусков (текстовый поиск CONTEXT) ...")
    real = dedup_and_clean(build_real(
        _abs(args.tex), args.config_dir, _abs(args.pairs),
        args.window_blocks, args.top_k, args.max_chunk_chars,
    ))
    Path(_abs(args.real_out)).write_text(json.dumps(real, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Реальных примеров: {len(real)}; метки: {dict(Counter(x['label'] for x in real))}")

    combined = list(real)
    if not args.no_old:
        old = load_old(_abs(args.old))
        combined += old
        print(f"Подмешано старых примеров: {len(old)}")
    combined = dedup_and_clean(combined)
    Path(_abs(args.out)).write_text(json.dumps(combined, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Итоговый датасет: {len(combined)}; метки: {dict(Counter(x['label'] for x in combined))}")
    print(f"-> {args.out}   (только реальные -> {args.real_out})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
