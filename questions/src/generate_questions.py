import argparse
import io
import json
import random
import sys
from pathlib import Path
import re

# Общая нормализация связи + русские формулировки (см. relations.py).
sys.path.insert(0, str(Path(__file__).resolve().parent))
from relations import (
    RELATION_GENITIVE,
    INHERITANCE_LABELS,
    AGGREGATION_LABELS,
    normalize_relation,
)

# Фикс кодировки для винды(можно в целом и убрать)
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

BASE_DIR       = Path(__file__).resolve().parent.parent
# Источник по умолчанию — главный артефакт основного конвейера (пары с найденным куском).
RELATIONS_PATH = BASE_DIR.parent / "chunks_ontology_text.jsonl"
DISTRACTORS    = 3


def _restore(text: str, c1: str, c2: str) -> str:
    return text.replace("[ENT1]", c1).replace("[ENT2]", c2)

_JUNK = re.compile(
    r'[∈∉∅⩽⩾∧∨¬↔]|:=|\bsup\b|\bdom\b|\(\s*\)\s*[А-ЯЁ]|→[A-Za-z]',
    re.IGNORECASE,
)


def _read_raw(path: Path) -> list[dict]:
    """JSONL (chunks_ontology_text.jsonl) или JSON-массив — в список словарей."""
    if path.suffix == ".jsonl":
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return json.loads(path.read_text(encoding="utf-8"))


def load_records(path: Path) -> list[dict]:
    """
    Поддерживает три формата входа:

    Формат 0 — основной конвейер (chunks_ontology_text.jsonl):
      {"concept_a","concept_b","relation_type","reference_chunk","index_a","index_b","source"}

    Формат 1 — (source_items_*.json):
      {"sentence","concept1","concept2","relation"}

    Формат 2 — (train_dataset.json):
      {"text" (с [ENT1]/[ENT2]),"concept1","concept2","label"}

    На выходе — единые записи с протянутыми ключами пары (для последующей загрузки в Qdrant):
      {concept1, concept2, relation(канон. нижн. регистр), sentence, index_a, index_b, source_file}
    """
    raw     = _read_raw(path)
    records = []
    skipped = 0

    for r in raw:
        # --- формат 0: chunks_ontology_text.jsonl ---
        if "concept_a" in r and "relation_type" in r:
            c1 = (r.get("concept_a") or "").strip()
            c2 = (r.get("concept_b") or "").strip()
            sentence = (r.get("reference_chunk") or "").strip()
            relation = normalize_relation(r.get("relation_type", ""))
            index_a  = (r.get("index_a") or c1).strip()
            index_b  = (r.get("index_b") or c2).strip()
            source_f = r.get("source")
            if not c1 or not c2 or not sentence or not relation:
                skipped += 1
                continue
            records.append({
                "concept1": c1, "concept2": c2, "relation": relation,
                "sentence": sentence, "index_a": index_a, "index_b": index_b,
                "source_file": source_f,
            })
            continue

        # --- форматы 1 и 2 ---
        c1 = (r.get("concept1") or "").strip()
        c2 = (r.get("concept2") or "").strip()
        if not c1 or not c2:
            skipped += 1
            continue

        if "text" in r and "label" in r:
            text     = r["text"]
            relation = normalize_relation(r["label"])
            if _JUNK.search(text):
                skipped += 1
                continue
            sentence = _restore(text, c1, c2)
            if len(sentence.split()) < 5:
                skipped += 1
                continue
        elif "sentence" in r and "relation" in r:
            sentence = (r.get("sentence") or "").strip()
            relation = normalize_relation(r.get("relation", ""))
            if not sentence or not relation:
                skipped += 1
                continue
        else:
            skipped += 1
            continue

        records.append({
            "concept1": c1, "concept2": c2, "relation": relation,
            "sentence": sentence, "index_a": c1, "index_b": c2,
            "source_file": None,
        })

    if skipped:
        print(f"  пропущено (мусор/неполные): {skipped}")

    return records


def _distract(correct: str, exclude: str, pool: list[str]) -> list[str]:
    candidates = [c for c in pool if c != correct and c != exclude]
    random.shuffle(candidates)
    return candidates[:DISTRACTORS]


def _make_options(correct: str, distractors: list[str]) -> list[str]:
    opts = [correct] + distractors
    random.shuffle(opts)
    return opts


def _pair_keys(r: dict) -> dict:
    """Общие для всех вопросов пары ключи — для группировки/загрузки в Qdrant."""
    return {
        "concept_a":       r["concept1"],
        "concept_b":       r["concept2"],
        "index_a":         r["index_a"],
        "index_b":         r["index_b"],
        "relation":        r["relation"],
        "reference_chunk": r["sentence"],
        "source_file":     r.get("source_file"),
    }


def _q(r, question, correct, distractors, qtype) -> dict | None:
    if len(distractors) < DISTRACTORS:
        return None
    return {
        "kind":     "closed",
        "question": question,
        "options":  _make_options(correct, distractors),
        "correct":  correct,
        "source":   r["sentence"],
        "type":     qtype,
        **_pair_keys(r),
    }


def _rel_word(relation: str) -> str:
    return RELATION_GENITIVE.get(relation, relation)


# ── Универсальные вопросы (для любой связи) ──────────────────────────────────
def q1_related_to_c1(r, pool):
    """Какое понятие связано с «C1» отношением X? → C2"""
    return _q(
        r,
        question    = f'Какое понятие связано с понятием «{r["concept1"]}» отношением {_rel_word(r["relation"])}?',
        correct     = r["concept2"],
        distractors = _distract(r["concept2"], r["concept1"], pool),
        qtype       = "related_to_c1",
    )


def q2_related_to_c2(r, pool):
    """Какое понятие связано с «C2» отношением X? → C1"""
    return _q(
        r,
        question    = f'Какое понятие связано с понятием «{r["concept2"]}» отношением {_rel_word(r["relation"])}?',
        correct     = r["concept1"],
        distractors = _distract(r["concept1"], r["concept2"], pool),
        qtype       = "related_to_c2",
    )


def q3_what_relation(r, pool):
    """Каким отношением связаны «C1» и «C2»? → relation"""
    correct = _rel_word(r["relation"])
    others  = [w for w in set(RELATION_GENITIVE.values()) if w != correct]
    random.shuffle(others)
    if len(others) < DISTRACTORS:
        return None
    opts = [correct] + others[:DISTRACTORS]
    random.shuffle(opts)
    return {
        "kind":     "closed",
        "question": f'Каким отношением связаны понятия «{r["concept1"]}» и «{r["concept2"]}»?',
        "options":  opts,
        "correct":  correct,
        "source":   r["sentence"],
        "type":     "what_relation",
        **_pair_keys(r),
    }


# ── Типо-специфичные вопросы ─────────────────────────────────────────────────
def q4_subtype_of(r, pool):
    """Что является частным случаем «C2»? → C1 (наследование: C1 — подтип C2)"""
    if r["relation"] not in INHERITANCE_LABELS:
        return None
    return _q(
        r,
        question    = f'Что является частным случаем понятия «{r["concept2"]}»?',
        correct     = r["concept1"],
        distractors = _distract(r["concept1"], r["concept2"], pool),
        qtype       = "subtype_of",
    )


def q5_consists_of(r, pool):
    """Из чего состоит «C2»? → C1 (агрегация/композиция: C2 — целое, C1 — часть)"""
    if r["relation"] not in AGGREGATION_LABELS:
        return None
    return _q(
        r,
        question    = f'Из чего состоит (что включает в себя) понятие «{r["concept2"]}»?',
        correct     = r["concept1"],
        distractors = _distract(r["concept1"], r["concept2"], pool),
        qtype       = "consists_of",
    )


def q6_input(r, pool):
    """Что подаётся на вход для «C2»? → C1 (input: C1 — вход процесса C2)"""
    if r["relation"] != "input":
        return None
    return _q(
        r,
        question    = f'Что подаётся на вход для понятия «{r["concept2"]}»?',
        correct     = r["concept1"],
        distractors = _distract(r["concept1"], r["concept2"], pool),
        qtype       = "input_of",
    )


def q7_output(r, pool):
    """Что является результатом (выходом) «C1»? → C2 (output: C1 — процесс, C2 — результат)"""
    if r["relation"] != "output":
        return None
    return _q(
        r,
        question    = f'Что является результатом (выходом) понятия «{r["concept1"]}»?',
        correct     = r["concept2"],
        distractors = _distract(r["concept2"], r["concept1"], pool),
        qtype       = "output_of",
    )


def q8_dependency(r, pool):
    """От чего зависит «C1»? → C2 (dependency: C1 зависит от C2)"""
    if r["relation"] != "dependency":
        return None
    return _q(
        r,
        question    = f'От чего зависит понятие «{r["concept1"]}»?',
        correct     = r["concept2"],
        distractors = _distract(r["concept2"], r["concept1"], pool),
        qtype       = "depends_on",
    )


def q9_instance(r, pool):
    """Экземпляром какого понятия является «C1»? → C2 (instance: C1 — экземпляр C2)"""
    if r["relation"] != "instance":
        return None
    return _q(
        r,
        question    = f'Экземпляром какого понятия является «{r["concept1"]}»?',
        correct     = r["concept2"],
        distractors = _distract(r["concept2"], r["concept1"], pool),
        qtype       = "instance_of",
    )


def q10_manifest(r, pool):
    """Реализацией какого понятия является «C1»? → C2 (manifest: C1 — проявление C2)"""
    if r["relation"] != "manifest":
        return None
    return _q(
        r,
        question    = f'Проявлением (реализацией) какого понятия является «{r["concept1"]}»?',
        correct     = r["concept2"],
        distractors = _distract(r["concept2"], r["concept1"], pool),
        qtype       = "manifestation_of",
    )


GENERATORS = [
    q1_related_to_c1, q2_related_to_c2, q3_what_relation,
    q4_subtype_of, q5_consists_of,
    q6_input, q7_output, q8_dependency, q9_instance, q10_manifest,
]


def build_concept_pool(records: list[dict]) -> list[str]:
    pool = set()
    for r in records:
        pool.add(r["concept1"])
        pool.add(r["concept2"])
    return list(pool)


def generate_all(records: list[dict]) -> list[dict]:
    pool      = build_concept_pool(records)
    questions = []
    for r in records:
        for gen in GENERATORS:
            q = gen(r, pool)
            if q:
                questions.append(q)
    return questions


def print_questions(questions: list[dict]) -> None:
    for i, q in enumerate(questions, 1):
        print(f"\n{'─'*60}")
        print(f"Вопрос {i} [{q['type']}]")
        print(f"  {q['question']}")
        for j, opt in enumerate(q["options"], 1):
            mark = "+" if opt == q["correct"] else " "
            print(f"  {mark} {j}. {opt}")
        print(f"  Источник: {q['source']}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source",
        default=str(RELATIONS_PATH),
        help="Входной файл: ../chunks_ontology_text.jsonl (по умолчанию) | train_dataset.json | source_items_*.json",
    )
    parser.add_argument("--out",   default=str(BASE_DIR / "data" / "questions.json"))
    parser.add_argument("--count", type=int, default=None)
    parser.add_argument("--seed",  type=int, default=42)
    parser.add_argument("--print", dest="print_console", action="store_true")
    args = parser.parse_args()

    random.seed(args.seed)

    src_path = Path(args.source)
    if not src_path.exists():
        print(f"Файл не найден: {src_path}")
        return

    records = load_records(src_path)
    if not records:
        print("Нет записей. Проверьте формат файла.")
        return

    print(f"Загружено записей:    {len(records)}")
    print(f"Уникальных понятий:   {len(build_concept_pool(records))}")

    questions = generate_all(records)

    if args.count:
        random.shuffle(questions)
        questions = questions[:args.count]

    print(f"Сгенерировано вопросов: {len(questions)}")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(questions, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Сохранено: {out_path}")

    if args.print_console:
        print_questions(questions)


if __name__ == "__main__":
    main()


"""
запуск файла:
По умолчанию (главный артефакт основного конвейера):
python src/generate_questions.py

Явно указать источник:
python src/generate_questions.py --source ../chunks_ontology_text.jsonl
python src/generate_questions.py --source data/train_dataset.json
"""
