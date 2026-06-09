"""build_eval_set.py — авто-генерация размеченного набора для оценки проверки открытых ответов.

Из банка открытых вопросов (questions/data/open_questions_clean.json) для каждой «чистой» пары
понятий генерируем кандидатные ответы с метками:

  label=1 (ВЕРНО):
    - gold        : сам эталонный ответ
    - paraphrase  : правило-перефраз (смысл сохранён)
  label=0 (НЕВЕРНО):
    - contradiction : то же про те же понятия, но противоположный смысл (числа/антонимы/«не»/«Неверно, что»)
    - wrong_concept : эталон ДРУГОЙ пары (по теме, но не про это понятие)
    - offtopic      : предложение не из математики

Эти данные нужны, чтобы честно мерить precision/recall/F1/accuracy текущего (косинусного) и будущих
методов проверки. Сид фиксирован → воспроизводимо.

Запуск (из UI/eval, любое окружение — чистый stdlib):
    python build_eval_set.py            # -> eval_open_answers.json
"""
from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SRC = REPO_ROOT / "questions" / "data" / "open_questions_clean.json"
DEFAULT_OUT = Path(__file__).resolve().parent / "eval_open_answers.json"

OFFTOPIC = [
    "Летом в городе было жарко и шумно.",
    "Вчера весь день шёл дождь.",
    "Кофе по утрам помогает проснуться.",
    "В магазине была большая очередь.",
    "Поезд прибыл на платформу с опозданием.",
    "Котёнок спал на тёплом подоконнике.",
    "На завтрак были блины с мёдом.",
    "Мы гуляли в парке до самого вечера.",
    "Новый телефон быстро разряжается.",
    "Она купила билеты в кино на субботу.",
]

# --- антонимы/отрицания для генерации противоположного смысла ---
ANTONYMS = [
    (r"\bнекоммутативн", "коммутативн"), (r"\bкоммутативн", "некоммутативн"),
    (r"\bнеассоциативн", "ассоциативн"), (r"\bассоциативн", "неассоциативн"),
    (r"\bбесконечн", "конечн"), (r"\bконечн", "бесконечн"),
    (r"\bубыва", "возраста"), (r"\bвозраста", "убыва"),
    (r"\bнечётн", "чётн"), (r"\bчётн", "нечётн"),
    (r"\bнепуст", "пуст"), (r"\bпуст(ое|ой|ая|ым|ого)\b", "непуст\\1"),
    (r"\bантисимметричн", "симметричн"), (r"\bнесимметричн", "симметричн"), (r"\bсимметричн", "несимметричн"),
    (r"\bрефлексивн", "антирефлексивн"),
    (r"\bбольше\b", "меньше"), (r"\bменьше\b", "больше"),
    (r"\bвыполнено\b", "не выполнено"), (r"\bвыполняется\b", "не выполняется"),
    (r"\bсуществует\b", "не существует"), (r"\bвсегда\b", "никогда"),
]
NUMS = [(r"\bдва\b", "три"), (r"\bдве\b", "три"), (r"\bтри\b", "два"),
        (r"\bдвух\b", "трёх"), (r"\bтрёх\b", "двух"), (r"\b2\b", "3"), (r"\b3\b", "2")]
NEG_INSERT = [
    (r"\bявляется\b", "не является"), (r"\bназывается\b", "не называется"),
    (r"\bсодержит\b", "не содержит"), (r"\bвключает\b", "не включает"),
    (r"\bсостоит из\b", "не состоит из"), (r"\bимеет\b", "не имеет"),
    (r"\bсохраняет\b", "не сохраняет"),
]

# --- перефраз (сохраняем смысл) ---
SYNONYMS = [
    (r"\bсодержит\b", "включает"), (r"\bсостоит из\b", "включает в себя"),
    (r"\bто есть\b", "иными словами"), (r"\bтакже\b", "кроме того"),
    (r"\bназывается\b", "именуется"), (r"\bпредставляет собой\b", "является"),
]
DEF_TEMPLATES = ["Под понятием «{a}» понимают {rest}.",
                 "{a} определяется как {rest}.",
                 "{a}, по сути, есть {rest}."]


def _apply_first(text: str, rules) -> tuple[str, bool]:
    for pat, rep in rules:
        new = re.sub(pat, rep, text, count=1, flags=re.IGNORECASE)
        if new != text:
            return new, True
    return text, False


def make_contradiction(text: str) -> str:
    """Тот же набор понятий, но противоположный смысл."""
    for rules in (NUMS, ANTONYMS, NEG_INSERT):
        new, ok = _apply_first(text, rules)
        if ok:
            return new
    # универсальный fallback — явное отрицание утверждения
    t = text.strip()
    return "Неверно, что " + (t[0].lower() + t[1:] if t else t)


def make_paraphrase(text: str, concept_a: str) -> str | None:
    """Перефраз с сохранением смысла; None если не удалось заметно изменить."""
    # шаблон определения «A — это B» → другой оборот
    m = re.match(r"\s*(.{2,40}?)\s*(?:—|-|–)\s*это\s+(.+)", text, flags=re.IGNORECASE)
    if m:
        a, rest = m.group(1).strip(" ."), m.group(2).strip(" .")
        tmpl = random.choice(DEF_TEMPLATES)
        return tmpl.format(a=a, rest=rest)
    new, ok = _apply_first(text, SYNONYMS)
    if ok:
        return new
    return None


_BAD = re.compile(r"\bесли и\.|когда\.\s*$|тогда и только тогда|\[|\]|\(cid:")


def is_clean(text: str) -> bool:
    if not (25 <= len(text) <= 220):
        return False
    if _BAD.search(text):
        return False
    # обрывки вида «… если и.» / одиночные буквы-переменные подряд
    if re.search(r"\bи\.\s*$", text):
        return False
    letters = len(re.findall(r"[А-Яа-яЁё]", text))
    return letters >= 0.5 * len(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(DEFAULT_SRC))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--max-pairs", type=int, default=None, help="ограничить число пар (для отладки)")
    args = ap.parse_args()
    random.seed(args.seed)

    items = json.loads(Path(args.src).read_text(encoding="utf-8"))

    # уникальные пары (index_a|index_b|relation) с чистым эталоном
    pairs = {}
    for it in items:
        ref = (it.get("reference_answer") or it.get("reference_chunk") or "").strip()
        key = (it["index_a"], it["index_b"], it["relation"])
        if key in pairs or not is_clean(ref):
            continue
        pairs[key] = {
            "pair_id": f'{it["index_a"]}|{it["index_b"]}|{it["relation"]}',
            "index_a": it["index_a"], "index_b": it["index_b"],
            "concept_a": it.get("concept_a", it["index_a"].lower()),
            "concept_b": it.get("concept_b", it["index_b"].lower()),
            "relation": it["relation"], "reference_chunk": ref,
        }
    pairs = list(pairs.values())
    random.shuffle(pairs)
    if args.max_pairs:
        pairs = pairs[: args.max_pairs]
    print(f"Чистых пар: {len(pairs)}")

    all_refs = [(p["pair_id"], p["reference_chunk"], p["concept_a"], p["concept_b"]) for p in pairs]
    rows = []

    def add(p, candidate, label, subtype):
        rows.append({
            "pair_id": p["pair_id"], "index_a": p["index_a"], "index_b": p["index_b"],
            "relation": p["relation"], "reference_chunk": p["reference_chunk"],
            "candidate": candidate, "label": label, "subtype": subtype,
        })

    for p in pairs:
        ref = p["reference_chunk"]
        # позитивы
        add(p, ref, 1, "gold")
        para = make_paraphrase(ref, p["concept_a"])
        if para and para.strip().lower() != ref.strip().lower():
            add(p, para, 1, "paraphrase")
        # негатив-отрицание
        add(p, make_contradiction(ref), 0, "contradiction")
        # негатив «чужое понятие»: эталон другой пары, по возможности с общим понятием
        ca, cb = p["concept_a"], p["concept_b"]
        cands = [r for (pid, r, a, b) in all_refs if pid != p["pair_id"] and (a in (ca, cb) or b in (ca, cb))]
        if not cands:
            cands = [r for (pid, r, _, _) in all_refs if pid != p["pair_id"]]
        if cands:
            add(p, random.choice(cands), 0, "wrong_concept")

    # off-topic негативы — назначим на случайные пары (~четверть числа пар)
    for p in random.sample(pairs, max(1, len(pairs) // 4)):
        add(p, random.choice(OFFTOPIC), 0, "offtopic")

    random.shuffle(rows)
    Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")

    from collections import Counter
    pos = sum(r["label"] for r in rows)
    print(f"Примеров: {len(rows)}  (позитивов: {pos}, негативов: {len(rows)-pos})")
    print("По подтипам:", dict(Counter(r["subtype"] for r in rows)))
    print(f"Сохранено: {args.out}")


if __name__ == "__main__":
    main()
