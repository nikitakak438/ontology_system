"""eval_open_grader.py — метрики ТЕКУЩЕЙ (косинусной) проверки открытых ответов.

Берёт размеченный набор (build_eval_set.py → eval_open_answers.json) и считает score ровно так же,
как тренажёр: эмбеддинг ответа `query: ` · косинус с эмбеддингом эталонного куска `passage: `
(тот же e5-base, что в Qdrant; вектор детерминирован, поэтому пересчёт == то, что лежит в БД).

Выдаёт precision/recall/F1/accuracy, развёртку порога, разбивку ошибок по подтипам
(где «течёт» отрицание/чужое понятие) и распределения косинуса. Сохраняет metrics_baseline.json.

Запуск (окружение .venv-relations):
    python eval_open_grader.py
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

DEFAULT_IN = Path(__file__).resolve().parent / "eval_open_answers.json"
DEFAULT_OUT = Path(__file__).resolve().parent / "metrics_baseline.json"


def prf(y_true, y_pred):
    """precision/recall/F1 для позитивного класса (1) + accuracy — вручную, без sklearn."""
    tp = sum(1 for t, p in zip(y_true, y_pred) if t == 1 and p == 1)
    fp = sum(1 for t, p in zip(y_true, y_pred) if t == 0 and p == 1)
    fn = sum(1 for t, p in zip(y_true, y_pred) if t == 1 and p == 0)
    tn = sum(1 for t, p in zip(y_true, y_pred) if t == 0 and p == 0)
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    acc = (tp + tn) / len(y_true) if y_true else 0.0
    return dict(precision=prec, recall=rec, f1=f1, accuracy=acc, tp=tp, fp=fp, fn=fn, tn=tn)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default=str(DEFAULT_IN))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--model", default="intfloat/multilingual-e5-base")
    ap.add_argument("--defaults", default="0.82,0.88,0.90", help="пороги для подробного отчёта")
    args = ap.parse_args()

    rows = json.loads(Path(args.inp).read_text(encoding="utf-8"))
    print(f"Примеров: {len(rows)}")

    from sentence_transformers import SentenceTransformer
    print(f"Загрузка {args.model} ...")
    model = SentenceTransformer(args.model)

    # уникальные эталоны (по pair_id) и кандидаты — батч-эмбеддинг
    ref_by_pair = {}
    for r in rows:
        ref_by_pair.setdefault(r["pair_id"], r["reference_chunk"])
    pair_ids = list(ref_by_pair)
    print("Эмбеддинг эталонов ...")
    ref_vecs = model.encode(["passage: " + ref_by_pair[p] for p in pair_ids],
                            normalize_embeddings=True, batch_size=32, show_progress_bar=False)
    ref_vec = {p: np.asarray(v, dtype="float32") for p, v in zip(pair_ids, ref_vecs)}

    print("Эмбеддинг ответов ...")
    cand_vecs = model.encode(["query: " + r["candidate"] for r in rows],
                             normalize_embeddings=True, batch_size=32, show_progress_bar=False)

    y_true, scores, subtypes = [], [], []
    for r, cv in zip(rows, cand_vecs):
        s = float(np.dot(np.asarray(cv, dtype="float32"), ref_vec[r["pair_id"]]))
        y_true.append(int(r["label"]))
        scores.append(s)
        subtypes.append(r["subtype"])
    scores = np.asarray(scores)

    # развёртка порога — ищем максимум F1
    sweep = []
    for t in [round(x, 3) for x in np.arange(0.74, 0.951, 0.005)]:
        y_pred = [1 if s >= t else 0 for s in scores]
        m = prf(y_true, y_pred)
        sweep.append((t, m))
    best_t, best_m = max(sweep, key=lambda x: x[1]["f1"])

    def report_at(t):
        y_pred = [1 if s >= t else 0 for s in scores]
        m = prf(y_true, y_pred)
        # разбивка ошибок по подтипам
        fp_by = Counter(st for st, yt, yp in zip(subtypes, y_true, y_pred) if yt == 0 and yp == 1)
        fn_by = Counter(st for st, yt, yp in zip(subtypes, y_true, y_pred) if yt == 1 and yp == 0)
        return m, dict(fp_by), dict(fn_by)

    print("\n================= РАЗВЁРТКА ПОРОГА =================")
    print("thr    P      R      F1     Acc")
    for t, m in sweep:
        mark = "  <= best F1" if t == best_t else ""
        if abs((t * 1000) % 50) < 1e-6 or t == best_t:  # печатаем по 0.05 + best
            print(f"{t:.3f}  {m['precision']:.3f}  {m['recall']:.3f}  {m['f1']:.3f}  {m['accuracy']:.3f}{mark}")

    print("\n============ ПОДРОБНО НА КЛЮЧЕВЫХ ПОРОГАХ ============")
    detail = {}
    for t in [float(x) for x in args.defaults.split(",")] + [best_t]:
        m, fp_by, fn_by = report_at(t)
        detail[f"{t:.3f}"] = {"metrics": m, "false_accept_by_subtype": fp_by, "false_reject_by_subtype": fn_by}
        print(f"\nthr={t:.3f}  P={m['precision']:.3f} R={m['recall']:.3f} F1={m['f1']:.3f} Acc={m['accuracy']:.3f}"
              f"  (TP={m['tp']} FP={m['fp']} FN={m['fn']} TN={m['tn']})")
        print(f"   ложно ПРИНЯТО (FP) по подтипам: {fp_by}")
        print(f"   ложно ОТКЛОНЕНО (FN) по подтипам: {fn_by}")

    # распределения косинуса по подтипам
    print("\n============ РАСПРЕДЕЛЕНИЕ КОСИНУСА ============")
    dist = {}
    by_sub = defaultdict(list)
    for st, s in zip(subtypes, scores):
        by_sub[st].append(s)
    for st in ["gold", "paraphrase", "contradiction", "wrong_concept", "offtopic"]:
        if st in by_sub:
            a = np.asarray(by_sub[st])
            dist[st] = dict(n=len(a), min=float(a.min()), mean=float(a.mean()), max=float(a.max()))
            print(f"  {st:14s} n={len(a):3d}  min={a.min():.3f} mean={a.mean():.3f} max={a.max():.3f}")

    out = {
        "n_examples": len(rows),
        "n_pairs": len(pair_ids),
        "label_balance": {"positive": int(sum(y_true)), "negative": int(len(y_true) - sum(y_true))},
        "best_f1": {"threshold": best_t, "metrics": best_m},
        "detail_at": detail,
        "score_distribution": dist,
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nЛучший F1: thr={best_t:.3f}  F1={best_m['f1']:.3f}  (P={best_m['precision']:.3f} R={best_m['recall']:.3f} Acc={best_m['accuracy']:.3f})")
    print(f"Сохранено: {args.out}")


if __name__ == "__main__":
    main()
