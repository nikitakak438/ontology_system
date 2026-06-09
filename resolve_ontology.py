#!/usr/bin/env python
"""resolve_ontology.py — сопоставить имена понятий онтологии с индексами DSL.

Онтология (pairs_w_relation.json) использует чистые имена классов («Множество»,
«Натуральное число»), а индексы DSL — двуязычные, с глоссами и иерархией:
«Множество (set)», «Число (number)!натуральное (natural)». Поэтому сопоставляем по
МНОЖЕСТВУ русских нормальных форм: убираем англоязычные глоссы в скобках, разбиваем
по «!» и пробелам, нормализуем pymorphy3. Берём только ТОЧНОЕ совпадение множеств
(высокая точность — неверный концепт дал бы бесполезный кусок).

Выход: pairs_resolved.json = [{a, b, relation_type, name1, name2}, ...] для пар, где
ОБА понятия сопоставлены — готов для build_chunks_dataset.py (он протащит relation_type
как ИСТИННЫЙ тип в chunks).

Запуск (.venv-relations: нужны pymorphy3 + PyYAML для парсинга DSL):
    python resolve_ontology.py --tex tex/all_lectures.tex \
        --ontology pairs_w_relation.json --out pairs_resolved.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Optional

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if os.path.isdir(_SRC) and _SRC not in sys.path:
    sys.path.insert(0, _SRC)

_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]+")
_GLOSS = re.compile(r"\(\s*[A-Za-z][^)]*\)")   # англоязычный глосс в скобках
_LATIN = re.compile(r"[A-Za-z]+")


@lru_cache(maxsize=1)
def _morph():
    import pymorphy3
    return pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=200000)
def _norm(word: str) -> str:
    return _morph().parse(word)[0].normal_form.replace("ё", "е")


def signature(s: str) -> frozenset:
    """Множество русских нормальных форм (без англо-глоссов, иерархии «!», порядка)."""
    s = _GLOSS.sub(" ", s)
    return frozenset(_norm(t) for t in _WORD.findall(s) if not _LATIN.fullmatch(t))


def load_indices(tex: str, config_dir: str) -> list[str]:
    import build_chunks_dataset as B
    from dsl import ActorDslEngine

    doc = B.load_document(tex, config_dir)
    concepts = B.load_concepts(ActorDslEngine(), doc)
    return list(concepts.keys())


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Онтология -> индексы DSL (pairs_resolved.json)")
    p.add_argument("--tex", default="tex/all_lectures.tex")
    p.add_argument("--config-dir", default="config/formats")
    p.add_argument("--ontology", default="pairs_w_relation.json")
    p.add_argument("--out", default="pairs_resolved.json")
    p.add_argument("--unmatched-out", default="pairs_resolved.unmatched.json")
    args = p.parse_args(argv)

    print(f"Парсинг {args.tex} и сбор индексов DSL ...")
    exact: dict[frozenset, str] = {}
    for idx in load_indices(args.tex, args.config_dir):
        g = signature(idx)
        if g:
            exact.setdefault(g, idx)   # только точное совпадение множества токенов

    def match(name: str) -> Optional[str]:
        return exact.get(signature(name))

    data = json.loads(Path(args.ontology).read_text(encoding="utf-8"))
    rels = data.get("relations", data) if isinstance(data, dict) else data

    resolved: list[dict] = []
    unmatched: Counter = Counter()
    for r in rels:
        n1, n2, rtype = r.get("name1"), r.get("name2"), r.get("type")
        if not (n1 and n2 and rtype):
            continue
        a, b = match(n1), match(n2)
        if a and b:
            resolved.append({"a": a, "b": b, "relation_type": rtype, "name1": n1, "name2": n2})
        else:
            if not a:
                unmatched[n1] += 1
            if not b:
                unmatched[n2] += 1

    Path(args.out).write_text(json.dumps(resolved, ensure_ascii=False, indent=1), encoding="utf-8")
    Path(args.unmatched_out).write_text(
        json.dumps([n for n, _ in unmatched.most_common()], ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    print(f"Отношений в онтологии: {len(rels)} | пар с обоими сопоставленными понятиями: {len(resolved)}")
    print(f"Типы (истинные): {dict(Counter(x['relation_type'] for x in resolved))}")
    print(f"-> {args.out}   (несопоставленные имена -> {args.unmatched_out})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
