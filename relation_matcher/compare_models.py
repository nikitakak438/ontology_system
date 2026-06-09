#!/usr/bin/env python
"""compare_models.py — сравнить старую и новую модель типов связи на реальных кусках.

Прогоняет обе модели (по умолчанию relation_model и relation_model_v2) по
chunks_ontology.jsonl, где relation_type — ИСТИННЫЙ тип из онтологии, и считает точность
по классам. Истинные типы приводятся к единому виду (Inheritance->generalization, нижний
регистр), как в обучении v2.

ВНИМАНИЕ: часть кусков из chunks_ontology попала в обучение v2 — для v2 это ОПТИМИСТИЧНАЯ
оценка (train-leak). Честная цифра v2 — Macro F1 на val в логе обучения. Этот скрипт
показывает РАЗНИЦУ поведения (новая модель использует больше классов, а не только
generalization).

Запуск (.venv-relations) из корня:
    python relation_matcher/compare_models.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import predict_relations as P  # noqa: E402

LABEL_MAP = {"inheritance": "generalization"}


def norm_label(t: str) -> str:
    return LABEL_MAP.get(t.lower(), t.lower())


def evaluate(model_dir: str, rows: list[dict]) -> dict:
    clf = P.RelationClassifier(model_dir)
    known = set(clf.id2label.values())
    correct = total = 0
    conf: dict = defaultdict(Counter)
    for r in rows:
        true = norm_label(r["relation_type"])
        marked = P.mark_entities(r["reference_chunk"], r["concept_a"], r["concept_b"])
        pred, _ = clf.predict(P.build_input(r["concept_a"], r["concept_b"], marked, "prefix"))
        conf[true][pred] += 1
        if true in known:           # считаем только классы, которые модель В ПРИНЦИПЕ умеет
            total += 1
            correct += int(pred == true)
    return {"labels": sorted(known), "accuracy_on_known": round(correct / total, 3) if total else None,
            "n_known": total, "confusion": {k: dict(v) for k, v in conf.items()}}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Сравнение моделей типов связи на реальных кусках")
    p.add_argument("--chunks", default="chunks_ontology_text.jsonl")
    p.add_argument("--models", nargs="+",
                   default=["relation_model", "relation_model_v2", "relation_model_v3"],
                   help="каталоги моделей (относительно relation_matcher/ или абсолютные)")
    args = p.parse_args(argv)

    rows = [json.loads(l) for l in Path(args.chunks).read_text(encoding="utf-8").splitlines() if l.strip()]
    print(f"Кусков: {len(rows)}; истинные типы: {dict(Counter(norm_label(r['relation_type']) for r in rows))}")
    print("ВНИМАНИЕ: часть кусков была в обучении v2/v3 — для них это ОПТИМИСТИЧНО (train-leak);")
    print("честные цифры — val Macro F1 из логов обучения каждой версии.\n")

    for name in args.models:
        path = name if os.path.isabs(name) else str(_HERE / name)
        if not Path(path).exists():
            print(f"[{name}] нет модели по пути {path} — пропуск\n")
            continue
        res = evaluate(path, rows)
        print(f"=== {name} ===")
        print(f"классы модели: {res['labels']}")
        print(f"accuracy на «знакомых» классах: {res['accuracy_on_known']} (n={res['n_known']})")
        print("матрица истина->предсказание:")
        for true, preds in sorted(res["confusion"].items()):
            print(f"  {true:16s} -> {dict(preds)}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
