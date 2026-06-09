"""
============================================================================================================================
generate_open_questions.py
генерирует открытые вопросы с эталонными ответами из исходного датасета и фильтрует мусор.

Источник по умолчанию — главный артефакт основного конвейера (../chunks_ontology_text.jsonl):
пары понятий с найденным эталонным куском. Поддерживает также train_dataset.json и source_items_*.json.

Запуск:
    python src/generate_open_questions.py
    python src/generate_open_questions.py --source ../chunks_ontology_text.jsonl --out data/open_questions_clean.json
============================================================================================================================
"""

import json
import re
import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from relations import normalize_relation

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = BASE_DIR.parent / "chunks_ontology_text.jsonl"

# Шаблоны открытых вопросов по КАНОНИЧЕСКОМУ типу связи (нижний регистр, см. relations.py).
TEMPLATES = {
    "generalization": [
        {"question": "Что такое {concept1}?",                                              "type": "definition"},
        {"question": "Дайте определение понятию «{concept1}».",                            "type": "definition"},
        {"question": "Что понимается под термином «{concept1}» в дискретной математике?",  "type": "definition"},
        {"question": "Как {concept1} соотносится с понятием «{concept2}»?",                "type": "relation"},
        {"question": "В чём состоит связь между {concept1} и {concept2}?",                 "type": "relation"},
        {"question": "Является ли «{concept1}» частным случаем «{concept2}»? Объясните.",  "type": "is_a"},
        {"question": "Почему «{concept1}» считается разновидностью «{concept2}»?",         "type": "is_a"},
        {"question": "Чем «{concept1}» отличается от «{concept2}» и что у них общего?",     "type": "compare"},
    ],
    "aggregation": [
        {"question": "Из чего состоит {concept2}? Какую роль играет {concept1}?",          "type": "composition"},
        {"question": "Как {concept1} входит в состав {concept2}?",                          "type": "part_of"},
        {"question": "Что является элементом {concept2}?",                                  "type": "composition"},
        {"question": "Какова структура {concept2} с точки зрения {concept1}?",              "type": "structure"},
        {"question": "Опишите связь между {concept1} и {concept2}.",                        "type": "relation"},
    ],
    "composition": [
        {"question": "Что такое {concept2} и как оно строится из «{concept1}»?",            "type": "definition"},
        {"question": "Как {concept1} используется при построении «{concept2}»?",            "type": "composition"},
        {"question": "Какова роль {concept1} в определении «{concept2}»?",                  "type": "role"},
        {"question": "Объясните, как {concept1} и {concept2} связаны между собой.",         "type": "explain"},
    ],
    "association": [
        {"question": "Как связаны понятия «{concept1}» и «{concept2}»?",                   "type": "relation"},
        {"question": "Какова роль «{concept1}» по отношению к «{concept2}»?",               "type": "role"},
        {"question": "Объясните взаимосвязь между {concept1} и {concept2}.",                "type": "explain"},
        {"question": "Каким образом {concept1} используется вместе с {concept2}?",          "type": "usage"},
    ],
    "dependency": [
        {"question": "От чего зависит понятие «{concept1}»?",                               "type": "dependency"},
        {"question": "Как «{concept1}» зависит от «{concept2}»?",                           "type": "dependency"},
        {"question": "Объясните, почему «{concept1}» определяется через «{concept2}».",     "type": "explain"},
    ],
    "input": [
        {"question": "Что подаётся на вход для понятия «{concept2}»?",                      "type": "input"},
        {"question": "Какую роль играет «{concept1}» как вход для «{concept2}»?",           "type": "role"},
        {"question": "Опишите, как «{concept1}» используется на входе «{concept2}».",       "type": "usage"},
    ],
    "output": [
        {"question": "Что является результатом (выходом) понятия «{concept1}»?",            "type": "output"},
        {"question": "Что получается в результате применения «{concept1}»?",                "type": "output"},
        {"question": "Как «{concept1}» порождает «{concept2}»?",                            "type": "explain"},
    ],
    "instance": [
        {"question": "Экземпляром какого понятия является «{concept1}»?",                   "type": "instance"},
        {"question": "Приведите пример понятия «{concept2}».",                              "type": "example"},
        {"question": "Почему «{concept1}» является частным примером «{concept2}»?",         "type": "explain"},
    ],
    "manifest": [
        {"question": "Проявлением (реализацией) какого понятия является «{concept1}»?",     "type": "manifest"},
        {"question": "Как «{concept2}» реализуется через «{concept1}»?",                    "type": "explain"},
        {"question": "Какую абстракцию реализует «{concept1}»?",                            "type": "role"},
    ],
    "default": [
        {"question": "Объясните связь между понятиями «{concept1}» и «{concept2}».",        "type": "relation"},
        {"question": "Что общего между {concept1} и {concept2}?",                           "type": "compare"},
        {"question": "Как соотносятся {concept1} и {concept2}?",                            "type": "relation"},
    ],
}

TRASH_PATTERNS = [
    r"^\s*\(.*\)\s*$",
    r"(?i)^\s*теорема\s+о\s+[а-яё\s\-]+(?:\.|\s*)$",
    r"(?i)^[а-яё\s\,]+теорема\s+о\s+[а-яё\s]+(?:\.|\s*)$",
    r"(?i)^\s*(?:теорема|следствие|определение)\s*\.?\s*$",
    r"(?i)^\s*(?:глава|раздел|параграф)\s+\d+.*$",
    r"[a-zA-Z]{3,}\d",
    r"\d[a-zA-Z]{2,}",
    r"\[\s*,\s*,",
]

GOOD_MARKERS = [
    r"—\s*это", r"называется", r"является", r"состоит из",
    r"содержит", r"включает", r"отображает", r"сохраняет",
    r"связывает", r"обобщение", r"частный случай",
]


def _read_raw(path: Path) -> list:
    """JSONL (chunks_ontology_text.jsonl) или JSON-массив — в список словарей."""
    if path.suffix == ".jsonl":
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Ожидался список JSON-объектов, получено: {type(data)}")
    return data


def load_items(path: str) -> list:
    """Любой из трёх форматов → единые записи:
    {concept1, concept2, relation(канон.), sentence, index_a, index_b, source_file}."""
    items = []
    for r in _read_raw(Path(path)):
        if "concept_a" in r and "relation_type" in r:          # формат основного конвейера
            items.append({
                "concept1": (r.get("concept_a") or "").strip(),
                "concept2": (r.get("concept_b") or "").strip(),
                "relation": normalize_relation(r.get("relation_type", "")),
                "sentence": (r.get("reference_chunk") or "").strip(),
                "index_a":  (r.get("index_a") or r.get("concept_a") or "").strip(),
                "index_b":  (r.get("index_b") or r.get("concept_b") or "").strip(),
                "source_file": r.get("source"),
            })
        else:                                                  # train_dataset / source_items
            c1 = (r.get("concept1") or "").strip()
            c2 = (r.get("concept2") or "").strip()
            text = (r.get("text") or r.get("sentence") or "")
            text = text.replace("[ENT1]", c1).replace("[ENT2]", c2)
            items.append({
                "concept1": c1, "concept2": c2,
                "relation": normalize_relation(r.get("label") or r.get("relation") or ""),
                "sentence": " ".join(text.split()),
                "index_a": c1, "index_b": c2, "source_file": None,
            })
    return items


def build_reference_answer(item: dict) -> str:
    return " ".join((item.get("sentence") or "").split())


def is_trash(text: str) -> bool:
    if not text or len(text.strip()) < 6:
        return True
    for pat in TRASH_PATTERNS:
        if re.search(pat, text):
            return True
    return False


def quality_score(text: str) -> int:
    score = 0
    length = len(text)
    if 30 <= length <= 250:
        score += 3
    elif length > 250:
        score += 1
    for pat in GOOD_MARKERS:
        if re.search(pat, text, re.IGNORECASE):
            score += 2
    return score


def best_reference(candidates: list) -> str:
    good = [t for t in candidates if not is_trash(t)]
    if not good:
        return max(candidates, key=len) if candidates else ""
    return max(good, key=quality_score)


def generate_questions(items: list, seed: int = 42, count: int = None) -> list:
    random.seed(seed)
    groups: dict = {}
    meta:   dict = {}

    for item in items:
        c1       = item.get("concept1", "").strip()
        c2       = item.get("concept2", "").strip()
        relation = item.get("relation") or "default"

        if not c1 or not c2:
            continue

        reference = build_reference_answer(item)
        if not reference:
            continue

        templates = TEMPLATES.get(relation, TEMPLATES["default"])

        for tmpl in templates:
            question_text = tmpl["question"].format(concept1=c1, concept2=c2)
            key = (question_text, c1, c2)

            if key not in groups:
                groups[key] = []
                meta[key]   = {
                    "kind":          "open",
                    "question":      question_text,
                    "question_type": tmpl["type"],
                    "concept_a":     c1,
                    "concept_b":     c2,
                    "index_a":       item.get("index_a", c1),
                    "index_b":       item.get("index_b", c2),
                    "relation":      relation,
                    "source_file":   item.get("source_file"),
                }
            groups[key].append(reference)

    result  = []
    skipped = 0

    for key, refs in groups.items():
        chosen = best_reference(refs)
        if is_trash(chosen):
            skipped += 1
            continue
        entry = dict(meta[key])
        entry["reference_answer"] = chosen
        entry["reference_chunk"]  = chosen
        result.append(entry)

    print(f"Уникальных пар вопрос-концепты: {len(groups)}")
    print(f"Удалено:                 {skipped}")
    print(f"Оставлено валидных вопросов:    {len(result)}")

    random.shuffle(result)
    if count:
        result = result[:count]
    return result


def main():
    parser = argparse.ArgumentParser(description="Генератор открытых вопросов с развёрнутым ответом")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE))
    parser.add_argument("--out",    default=str(BASE_DIR / "data" / "open_questions_clean.json"))
    parser.add_argument("--count",  type=int, default=None, help="Ограничить количество вопросов")
    parser.add_argument("--seed",   type=int, default=123)
    args = parser.parse_args()

    source_path = Path(args.source)
    if not source_path.exists():
        print(f"Входной файл не найден: {source_path}")
        return

    print(f"Загрузка данных из: {source_path}")
    items = load_items(str(source_path))
    print(f"Записей в исходном файле: {len(items)}")

    questions = generate_questions(items, seed=args.seed, count=args.count)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(questions, f, ensure_ascii=False, indent=2)
    print(f"Сохранено: {out_path}")


if __name__ == "__main__":
    main()
