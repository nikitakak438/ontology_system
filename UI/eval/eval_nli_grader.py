"""eval_nli_grader.py — сравнение методов проверки открытых ответов на размеченном наборе.

Считает на одном и том же eval_open_answers.json:
  • cosine  — текущий метод (e5-base: query:ответ · passage:эталон);
  • NLI     — русская модель entailment/contradiction (двунаправленно):
              mean_ent = avg(P_ent(эталон→ответ), P_ent(ответ→эталон))
              max_con  = max(P_contra обоих направлений)
              nli_score = mean_ent − max_con  (порог развёрткой);
              правило: верно ⇔ max_con < CON_VETO И mean_ent ≥ ENT_MIN;
  • hybrid  — косинус-гейт «не по теме» (cos ≥ COS_GATE) И NLI-правило.

Печатает P/R/F1/Acc, лучший порог по F1, разбивку ошибок по подтипам и — главное — сколько
ПРОТИВОРЕЧИЙ поймано каждым методом. Сохраняет metrics_nli.json.

Запуск (.venv-relations):  python eval_nli_grader.py
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

DEFAULT_IN = Path(__file__).resolve().parent / "eval_open_answers.json"
DEFAULT_OUT = Path(__file__).resolve().parent / "metrics_nli.json"

COS_GATE = 0.80   # косинус ниже — точно «не по теме»
CON_VETO = 0.50   # P(contradiction) выше — ответ противоречит эталону → неверно
ENT_MIN = 0.50    # средняя выводимость ниже — ответ не подтверждает эталон → неверно


def prf(y_true, y_pred):
    tp = sum(1 for t, p in zip(y_true, y_pred) if t == 1 and p == 1)
    fp = sum(1 for t, p in zip(y_true, y_pred) if t == 0 and p == 1)
    fn = sum(1 for t, p in zip(y_true, y_pred) if t == 1 and p == 0)
    tn = sum(1 for t, p in zip(y_true, y_pred) if t == 0 and p == 0)
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    acc = (tp + tn) / len(y_true) if y_true else 0.0
    return dict(precision=round(prec, 3), recall=round(rec, 3), f1=round(f1, 3),
                accuracy=round(acc, 3), tp=tp, fp=fp, fn=fn, tn=tn)


def err_by_subtype(subtypes, y_true, y_pred):
    fp = Counter(s for s, t, p in zip(subtypes, y_true, y_pred) if t == 0 and p == 1)
    fn = Counter(s for s, t, p in zip(subtypes, y_true, y_pred) if t == 1 and p == 0)
    return dict(fp), dict(fn)


def caught(subtypes, y_pred, subtype):
    """Сколько примеров данного НЕГАТИВНОГО подтипа правильно отклонено (предсказано 0)."""
    total = sum(1 for s in subtypes if s == subtype)
    ok = sum(1 for s, p in zip(subtypes, y_pred) if s == subtype and p == 0)
    return ok, total


def best_by_f1(scores, y_true, lo, hi, step):
    best = None
    for t in [round(x, 3) for x in np.arange(lo, hi, step)]:
        y_pred = [1 if s >= t else 0 for s in scores]
        m = prf(y_true, y_pred)
        if best is None or m["f1"] > best[1]["f1"]:
            best = (t, m)
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default=str(DEFAULT_IN))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--embed-model", default="intfloat/multilingual-e5-base")
    ap.add_argument("--nli-model", default="cointegrated/rubert-base-cased-nli-threeway")
    ap.add_argument("--batch", type=int, default=16)
    args = ap.parse_args()

    rows = json.loads(Path(args.inp).read_text(encoding="utf-8"))
    y_true = [int(r["label"]) for r in rows]
    subtypes = [r["subtype"] for r in rows]
    print(f"Примеров: {len(rows)}  (поз {sum(y_true)}, нег {len(rows)-sum(y_true)})")

    import torch
    from sentence_transformers import SentenceTransformer
    from transformers import AutoTokenizer, AutoModelForSequenceClassification

    # ---------- cosine ----------
    print(f"e5: {args.embed_model} ...")
    emb = SentenceTransformer(args.embed_model)
    ref_by_pair = {}
    for r in rows:
        ref_by_pair.setdefault(r["pair_id"], r["reference_chunk"])
    pids = list(ref_by_pair)
    rv = emb.encode(["passage: " + ref_by_pair[p] for p in pids], normalize_embeddings=True, batch_size=32)
    ref_vec = {p: np.asarray(v, dtype="float32") for p, v in zip(pids, rv)}
    cv = emb.encode(["query: " + r["candidate"] for r in rows], normalize_embeddings=True, batch_size=32)
    cos = np.array([float(np.dot(np.asarray(v, dtype="float32"), ref_vec[r["pair_id"]]))
                    for r, v in zip(rows, cv)])

    # ---------- NLI (двунаправленно) ----------
    print(f"NLI: {args.nli_model} ...")
    tok = AutoTokenizer.from_pretrained(args.nli_model)
    nli = AutoModelForSequenceClassification.from_pretrained(args.nli_model)
    nli.eval()
    lab = {v.lower(): k for k, v in nli.config.id2label.items()}  # имя метки -> индекс
    i_ent, i_con = lab["entailment"], lab["contradiction"]

    def nli_probs(premises, hypotheses):
        out_ent, out_con = [], []
        for s in range(0, len(premises), args.batch):
            pb = premises[s:s + args.batch]; hb = hypotheses[s:s + args.batch]
            with torch.no_grad():
                x = tok(pb, hb, return_tensors="pt", truncation=True, max_length=256, padding=True)
                p = torch.softmax(nli(**x).logits, -1)
            out_ent.extend(p[:, i_ent].tolist())
            out_con.extend(p[:, i_con].tolist())
        return np.array(out_ent), np.array(out_con)

    refs = [r["reference_chunk"] for r in rows]
    cands = [r["candidate"] for r in rows]
    print("  forward (эталон→ответ) ...")
    ent_f, con_f = nli_probs(refs, cands)
    print("  backward (ответ→эталон) ...")
    ent_b, con_b = nli_probs(cands, refs)
    mean_ent = (ent_f + ent_b) / 2
    max_con = np.maximum(con_f, con_b)
    nli_score = mean_ent - max_con

    # ---------- кэш признаков для экспериментов с комбайнерами (compare_combiners.py) ----------
    feats_path = Path(args.out).with_name("features.json")
    feats = [{"pair_id": rows[i]["pair_id"], "label": y_true[i], "subtype": subtypes[i],
              "cosine": round(float(cos[i]), 4), "mean_ent": round(float(mean_ent[i]), 4),
              "max_con": round(float(max_con[i]), 4), "nli_score": round(float(nli_score[i]), 4)}
             for i in range(len(rows))]
    feats_path.write_text(json.dumps(feats, ensure_ascii=False), encoding="utf-8")
    print(f"Признаки сохранены: {feats_path}")

    # ---------- методы ----------
    results = {}

    def record(name, y_pred, extra=None):
        m = prf(y_true, y_pred)
        fp, fn = err_by_subtype(subtypes, y_true, y_pred)
        c_con = caught(subtypes, y_pred, "contradiction")
        c_wc = caught(subtypes, y_pred, "wrong_concept")
        c_ot = caught(subtypes, y_pred, "offtopic")
        results[name] = {"metrics": m, "fp_by": fp, "fn_by": fn,
                         "contradiction_caught": c_con, "wrong_concept_caught": c_wc,
                         "offtopic_caught": c_ot, **(extra or {})}
        print(f"\n[{name}]  P={m['precision']} R={m['recall']} F1={m['f1']} Acc={m['accuracy']}"
              f"  (TP={m['tp']} FP={m['fp']} FN={m['fn']} TN={m['tn']})")
        print(f"   противоречий поймано: {c_con[0]}/{c_con[1]} · чужое-понятие: {c_wc[0]}/{c_wc[1]} · офтоп: {c_ot[0]}/{c_ot[1]}")
        print(f"   FP по подтипам: {fp}")
        print(f"   FN по подтипам: {fn}")

    # cosine @ best-F1 и @0.88
    t_cos, _ = best_by_f1(cos, y_true, 0.74, 0.951, 0.005)
    record(f"cosine @best F1 (thr={t_cos})", [1 if s >= t_cos else 0 for s in cos], {"threshold": t_cos})
    record("cosine @0.88 (текущий)", [1 if s >= 0.88 else 0 for s in cos], {"threshold": 0.88})

    # NLI scalar @ best-F1
    t_nli, _ = best_by_f1(nli_score, y_true, -0.6, 0.96, 0.01)
    record(f"NLI nli_score @best F1 (thr={t_nli})", [1 if s >= t_nli else 0 for s in nli_score], {"threshold": t_nli})

    # NLI rule (фиксированное правило)
    nli_rule = [1 if (max_con[i] < CON_VETO and mean_ent[i] >= ENT_MIN) else 0 for i in range(len(rows))]
    record(f"NLI rule (con<{CON_VETO} & ent>={ENT_MIN})", nli_rule,
           {"con_veto": CON_VETO, "ent_min": ENT_MIN})

    # hybrid: косинус-гейт + NLI rule
    hybrid = [1 if (cos[i] >= COS_GATE and max_con[i] < CON_VETO and mean_ent[i] >= ENT_MIN) else 0
              for i in range(len(rows))]
    record(f"hybrid (cos>={COS_GATE} & NLI rule)", hybrid,
           {"cos_gate": COS_GATE, "con_veto": CON_VETO, "ent_min": ENT_MIN})

    # ---------- распределения NLI по подтипам ----------
    print("\n============ NLI по подтипам (mean_ent / max_con) ============")
    by = defaultdict(lambda: [[], []])
    for i, s in enumerate(subtypes):
        by[s][0].append(mean_ent[i]); by[s][1].append(max_con[i])
    nli_dist = {}
    for st in ["gold", "paraphrase", "contradiction", "wrong_concept", "offtopic"]:
        if st in by:
            e = np.array(by[st][0]); c = np.array(by[st][1])
            nli_dist[st] = {"n": len(e), "mean_ent": round(float(e.mean()), 3), "max_con_mean": round(float(c.mean()), 3)}
            print(f"  {st:14s} n={len(e):3d}  mean_ent={e.mean():.3f}  max_con(mean)={c.mean():.3f}")

    Path(args.out).write_text(json.dumps({"results": results, "nli_distribution": nli_dist},
                                         ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {args.out}")

    # ---------- сводка ----------
    print("\n================= СВОДКА =================")
    print(f"{'метод':42s} {'P':>5} {'R':>5} {'F1':>5} {'Acc':>5}  против.")
    for name, r in results.items():
        m = r["metrics"]; cc = r["contradiction_caught"]
        print(f"{name:42s} {m['precision']:>5.3f} {m['recall']:>5.3f} {m['f1']:>5.3f} {m['accuracy']:>5.3f}  {cc[0]}/{cc[1]}")


if __name__ == "__main__":
    main()
