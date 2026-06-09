"""compare_combiners.py — честное сравнение методов проверки открытого ответа.

Отвечает на вопрос: даёт ли ГИБРИД (косинус + NLI) точность ВЫШЕ, чем NLI в одиночку?

Берёт закэшированные признаки features.json (cosine, mean_ent, max_con, nli_score; считает
eval_nli_grader.py) и оценивает методы по СХЕМЕ БЕЗ УТЕЧКИ: StratifiedGroupKFold по ПАРАМ
(группа = pair_id — все примеры одной пары в одном фолде), пороги/комбайнер тюнятся на train,
предсказания собираются out-of-fold (каждый пример предсказан моделью, не видевшей его пару).

Методы:
  cosine-only      — порог cos, тюнинг по F1 на train
  NLI-only         — порог nli_score, тюнинг по F1 на train
  hybrid-AND       — accept ⇔ cos≥t_c И nli_score≥t_n (грид по train, max F1)
  hybrid-AND fixed — accept ⇔ cos≥0.90 И nli_score≥0.6 (без тюнинга, для деплоя)
  logistic         — LogReg на [cosine, mean_ent, max_con] (+порог по train)

Запуск (.venv-relations): python compare_combiners.py
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.preprocessing import StandardScaler

DEFAULT_IN = Path(__file__).resolve().parent / "features.json"


def f1_at(scores, y, thr):
    pred = (scores >= thr).astype(int)
    return f1(y, pred)


def f1(y, pred):
    tp = int(((y == 1) & (pred == 1)).sum()); fp = int(((y == 0) & (pred == 1)).sum())
    fn = int(((y == 1) & (pred == 0)).sum())
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return 2 * p * r / (p + r) if p + r else 0.0


def best_thr(scores, y, grid):
    return max(grid, key=lambda t: f1_at(scores, y, t))


def metrics(y, pred, subt):
    y = np.asarray(y); pred = np.asarray(pred)
    tp = int(((y == 1) & (pred == 1)).sum()); fp = int(((y == 0) & (pred == 1)).sum())
    fn = int(((y == 1) & (pred == 0)).sum()); tn = int(((y == 0) & (pred == 0)).sum())
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    acc = (tp + tn) / len(y)
    # пойманные негативы по подтипам
    def caught(st):
        idx = [i for i, s in enumerate(subt) if s == st]
        ok = sum(1 for i in idx if pred[i] == 0)
        return ok, len(idx)
    return dict(P=round(p, 3), R=round(r, 3), F1=round(f, 3), Acc=round(acc, 3),
                contra=caught("contradiction"), wrong=caught("wrong_concept"),
                offtopic=caught("offtopic"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default=str(DEFAULT_IN))
    ap.add_argument("--folds", type=int, default=5)
    args = ap.parse_args()

    rows = json.loads(Path(args.inp).read_text(encoding="utf-8"))
    cos = np.array([r["cosine"] for r in rows])
    nli = np.array([r["nli_score"] for r in rows])
    ent = np.array([r["mean_ent"] for r in rows])
    con = np.array([r["max_con"] for r in rows])
    y = np.array([int(r["label"]) for r in rows])
    subt = [r["subtype"] for r in rows]
    groups = [r["pair_id"] for r in rows]
    print(f"Примеров: {len(rows)}, пар: {len(set(groups))}, поз {int(y.sum())} / нег {int(len(y)-y.sum())}")

    skf = StratifiedGroupKFold(n_splits=args.folds, shuffle=True, random_state=42)

    cos_grid = [round(x, 3) for x in np.arange(0.74, 0.97, 0.01)]
    nli_grid = [round(x, 3) for x in np.arange(-0.4, 0.95, 0.05)]

    # out-of-fold предсказания на каждый метод
    methods = ["cosine-only", "NLI-only", "hybrid-AND(tuned)", "hybrid-AND(0.90&0.6)", "logistic"]
    oof = {m: np.zeros(len(rows), dtype=int) for m in methods}

    for tr, va in skf.split(np.zeros(len(y)), y, groups):
        ytr = y[tr]
        # cosine-only
        tc = best_thr(cos[tr], ytr, cos_grid)
        oof["cosine-only"][va] = (cos[va] >= tc).astype(int)
        # NLI-only
        tn = best_thr(nli[tr], ytr, nli_grid)
        oof["NLI-only"][va] = (nli[va] >= tn).astype(int)
        # hybrid-AND tuned (грид по двум порогам, max F1 на train)
        best = None
        for a in cos_grid:
            ca = cos[tr] >= a
            for b in nli_grid:
                pred = (ca & (nli[tr] >= b)).astype(int)
                fscore = f1(ytr, pred)
                if best is None or fscore > best[0]:
                    best = (fscore, a, b)
        _, ba, bb = best
        oof["hybrid-AND(tuned)"][va] = ((cos[va] >= ba) & (nli[va] >= bb)).astype(int)
        # hybrid-AND fixed
        oof["hybrid-AND(0.90&0.6)"][va] = ((cos[va] >= 0.90) & (nli[va] >= 0.6)).astype(int)
        # logistic на [cos, ent, con]
        Xtr = np.column_stack([cos[tr], ent[tr], con[tr]])
        Xva = np.column_stack([cos[va], ent[va], con[va]])
        sc = StandardScaler().fit(Xtr)
        lr = LogisticRegression(class_weight="balanced", max_iter=1000).fit(sc.transform(Xtr), ytr)
        ptr = lr.predict_proba(sc.transform(Xtr))[:, 1]
        pva = lr.predict_proba(sc.transform(Xva))[:, 1]
        tl = best_thr(ptr, ytr, [round(x, 2) for x in np.arange(0.2, 0.85, 0.02)])
        oof["logistic"][va] = (pva >= tl).astype(int)

    print("\n================= СРАВНЕНИЕ (out-of-fold, без утечки по парам) =================")
    print(f"{'метод':22s} {'P':>5} {'R':>5} {'F1':>5} {'Acc':>5}  против.  чужое   офтоп")
    summary = {}
    for m in methods:
        mm = metrics(y, oof[m], subt)
        summary[m] = mm
        print(f"{m:22s} {mm['P']:>5.3f} {mm['R']:>5.3f} {mm['F1']:>5.3f} {mm['Acc']:>5.3f}"
              f"  {mm['contra'][0]:>3}/{mm['contra'][1]:<3} {mm['wrong'][0]:>3}/{mm['wrong'][1]:<3} {mm['offtopic'][0]:>2}/{mm['offtopic'][1]:<2}")

    best_method = max(summary, key=lambda k: summary[k]["F1"])
    nli_f1 = summary["NLI-only"]["F1"]
    print(f"\nЛучший по F1: {best_method} (F1={summary[best_method]['F1']})  ·  NLI-only F1={nli_f1}")
    if summary[best_method]["F1"] > nli_f1:
        print(f"=> Гибрид/комбайнер ВЫШЕ NLI-only на {summary[best_method]['F1']-nli_f1:+.3f} F1.")
    else:
        print("=> Гибрид НЕ превзошёл NLI-only на честной val-схеме.")

    Path(DEFAULT_IN).with_name("metrics_combiners.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Сохранено: metrics_combiners.json")


if __name__ == "__main__":
    main()
