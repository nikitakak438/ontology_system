#!/usr/bin/env python
"""predict_relations.py — проставить тип связи (UML) парам понятий обученной моделью.

Читает chunks.jsonl (выход build_chunks_dataset.py), для каждой пары формирует вход
в ТОМ ЖЕ формате, на котором обучалась модель (см. training/train_model.py):

    "{concept_a} — {concept_b}: {текст, где понятия заменены на [ENT1]/[ENT2]}"

вхождения понятий размечаются маркерами [ENT1]/[ENT2] по нормальным формам слов
(pymorphy3 — как при обучении), прогоняет rubert-классификатор и пишет
relation_type ∈ {aggregation, association, composition, generalization}.

Направление связи: concept_a -> [ENT1], concept_b -> [ENT2] (метка направленная).

В обучающих скриптах было два варианта входа: с префиксом «c1 — c2:» (train_model.py)
и без него (Old.py). Какой из них дал финальную модель — неоднозначно, поэтому по
умолчанию формат определяется АВТОМАТИЧЕСКИ: оба варианта прогоняются по train_dataset.json
и берётся тот, что даёт большую точность (модель «помнит» свой обучающий формат).

Запуск (из корня репозитория, в окружении с torch/transformers/pymorphy3 —
см. requirements-relations.txt; например `.venv-relations`):
    python relation_matcher/predict_relations.py --chunks chunks.jsonl --out chunks_labeled.jsonl
    python relation_matcher/predict_relations.py --eval     # проверка на train_dataset.json
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Optional
import re

_HERE = Path(__file__).resolve().parent
DEFAULT_MODEL = _HERE / "relation_model"
DEFAULT_TRAINSET = _HERE / "train_dataset.json"

# Разделитель в префиксе — em-dash U+2014, ровно как в train_model.py.
_PREFIX_DASH = "—"
_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё]+")


# ---------------------------------------------------------------------------
# Нормализация словоформ и разметка понятий маркерами [ENT1]/[ENT2]
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _morph():
    import pymorphy3
    return pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=50000)
def normalize_word(word: str) -> str:
    return _morph().parse(word)[0].normal_form


def _norm_tokens(s: str) -> list[str]:
    return [normalize_word(t) for t in _WORD_RE.findall(s)]


def mark_entities(text: str, c1: str, c2: str) -> str:
    """Заменить вхождения понятий на [ENT1]/[ENT2] по нормальным формам.

    Понятия из DSL часто многословные и в тексте идут в другом порядке
    («регулярное выражение» vs индекс «выражение регулярное») или с опущенным общим
    словом («операция … или сцепления»). Поэтому:
      1) ищем всё понятие как мультимножество нормальных форм в окне (без учёта порядка);
      2) если не нашли — размечаем один РАЗЛИЧАЮЩИЙ токен (тот, что отличает понятие от
         парного: «выражение» vs «язык», «конкатенация» vs «сцепление»).
    c1 размечается раньше c2 — при пересечении приоритет у c1.
    """
    words = [(m.group(0), m.start(), m.end()) for m in _WORD_RE.finditer(text)]
    norms = [normalize_word(w) for (w, _, _) in words]
    used = [False] * len(words)

    c1t, c2t = _norm_tokens(c1), _norm_tokens(c2)
    shared = set(c1t) & set(c2t)
    distinct = {
        "[ENT1]": [t for t in c1t if t not in shared] or c1t,
        "[ENT2]": [t for t in c2t if t not in shared] or c2t,
    }

    def find_phrase(cn: list[str]) -> Optional[tuple[int, int]]:
        length = len(cn)
        want = Counter(cn)
        for i in range(len(words) - length + 1):
            if any(used[i:i + length]):
                continue
            if Counter(norms[i:i + length]) == want:
                return i, length
        return None

    def find_token(tokens: list[str]) -> Optional[tuple[int, int]]:
        wanted = set(tokens)
        for i, nw in enumerate(norms):
            if not used[i] and nw in wanted:
                return i, 1
        return None

    repls: list[tuple[int, int, str]] = []
    for tag, cn in (("[ENT1]", c1t), ("[ENT2]", c2t)):
        if not cn:
            continue
        hit = find_phrase(cn) if len(cn) > 1 else find_token(cn)
        if hit is None:  # понятие целиком не нашлось — берём различающий токен
            hit = find_token(distinct[tag])
        if hit is None:
            continue
        i, length = hit
        repls.append((words[i][1], words[i + length - 1][2], tag))
        for k in range(i, i + length):
            used[k] = True

    for cs, ce, tag in sorted(repls, reverse=True):
        text = text[:cs] + tag + text[ce:]
    return text


def build_input(c1: str, c2: str, marked_text: str, fmt: str) -> str:
    if fmt == "prefix":
        return f"{c1} {_PREFIX_DASH} {c2}: {marked_text}"
    return marked_text


# ---------------------------------------------------------------------------
# Модель
# ---------------------------------------------------------------------------
class RelationClassifier:
    def __init__(self, model_dir: str, max_length: int = 256):
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(model_dir)
        self.model = AutoModelForSequenceClassification.from_pretrained(model_dir).eval()
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.model.to(self.device)
        self.max_length = max_length
        self.id2label = self.model.config.id2label

    def predict(self, text: str) -> tuple[str, float]:
        enc = self.tokenizer(text, return_tensors="pt", truncation=True, max_length=self.max_length)
        enc = {k: v.to(self.device) for k, v in enc.items()}
        with self.torch.no_grad():
            logits = self.model(**enc).logits
        probs = logits.softmax(-1)[0]
        idx = int(probs.argmax())
        return self.id2label[idx], float(probs[idx])


# ---------------------------------------------------------------------------
# Автоопределение формата входа по обучающему датасету
# ---------------------------------------------------------------------------
def _accuracy_on(clf: RelationClassifier, dataset: list[dict], fmt: str) -> float:
    ok = 0
    for it in dataset:
        text = build_input(it["concept1"], it["concept2"], it["text"], fmt)
        lab, _ = clf.predict(text)
        ok += int(lab == it["label"])
    return ok / max(1, len(dataset))


def detect_format(clf: RelationClassifier, trainset_path: str) -> str:
    data = json.loads(Path(trainset_path).read_text(encoding="utf-8"))
    acc_prefix = _accuracy_on(clf, data, "prefix")
    acc_plain = _accuracy_on(clf, data, "plain")
    best = "prefix" if acc_prefix >= acc_plain else "plain"
    print(f"  автоопределение формата на {len(data)} примерах: "
          f"prefix={acc_prefix:.3f}, plain={acc_plain:.3f} -> '{best}'")
    return best


# ---------------------------------------------------------------------------
# Команды
# ---------------------------------------------------------------------------
def cmd_eval(args, clf: RelationClassifier) -> None:
    from sklearn.metrics import accuracy_score, classification_report, f1_score

    data = json.loads(Path(args.eval).read_text(encoding="utf-8"))
    print(f"Оценка на {len(data)} примерах из {args.eval}")
    for fmt in ("prefix", "plain"):
        y_true, y_pred = [], []
        for it in data:
            text = build_input(it["concept1"], it["concept2"], it["text"], fmt)
            lab, _ = clf.predict(text)
            y_true.append(it["label"])
            y_pred.append(lab)
        print(f"\n=== формат входа: '{fmt}' ===")
        print(f"accuracy = {accuracy_score(y_true, y_pred):.4f}   "
              f"f1_macro = {f1_score(y_true, y_pred, average='macro'):.4f}")
        print(classification_report(y_true, y_pred, digits=3, zero_division=0))


def cmd_label(args, clf: RelationClassifier) -> None:
    fmt = args.format if args.format != "auto" else detect_format(clf, args.trainset)

    lines = Path(args.chunks).read_text(encoding="utf-8").splitlines()
    records = [json.loads(ln) for ln in lines if ln.strip()]

    both_marked = 0
    dist: Counter = Counter()
    for rec in records:
        c1, c2 = rec["concept_a"], rec["concept_b"]
        marked = mark_entities(rec["reference_chunk"], c1, c2)
        if "[ENT1]" in marked and "[ENT2]" in marked:
            both_marked += 1
        label, conf = clf.predict(build_input(c1, c2, marked, fmt))
        rec["predicted_relation_type"] = label          # НЕ затираем истинный relation_type
        if args.with_confidence:
            rec["predicted_relation_confidence"] = round(conf, 4)
        dist[label] += 1

    out_path = args.chunks if args.inplace else args.out
    with open(out_path, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"Размечено пар: {len(records)} "
          f"(оба понятия найдены в тексте у {both_marked}). Формат входа: '{fmt}'.")
    print(f"Распределение типов связи: {dict(dist)}")
    print(f"-> {out_path}")


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Проставить тип связи парам понятий обученной моделью")
    p.add_argument("--chunks", default="chunks.jsonl", help="вход: JSONL с парами и reference_chunk")
    p.add_argument("--out", default="chunks_labeled.jsonl", help="выход с проставленным relation_type")
    p.add_argument("--inplace", action="store_true", help="перезаписать --chunks вместо записи в --out")
    p.add_argument("--model-dir", default=str(DEFAULT_MODEL))
    p.add_argument("--trainset", default=str(DEFAULT_TRAINSET), help="датасет для автоопределения формата")
    p.add_argument("--format", choices=["auto", "prefix", "plain"], default="auto",
                   help="формат входа модели; auto подбирает по train_dataset.json")
    p.add_argument("--max-length", type=int, default=256)
    p.add_argument("--with-confidence", action="store_true", help="добавить relation_confidence в вывод")
    p.add_argument("--eval", metavar="DATASET.json", nargs="?", const=str(DEFAULT_TRAINSET),
                   help="режим оценки на размеченном датасете (по умолчанию train_dataset.json)")
    args = p.parse_args(argv)

    clf = RelationClassifier(args.model_dir, args.max_length)
    if args.eval:
        cmd_eval(args, clf)
    else:
        cmd_label(args, clf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
