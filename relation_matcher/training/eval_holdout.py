"""eval_holdout.py — ЧЕСТНОЕ «реальное качество» модели: grouped CV ПО ПАРАМ (без train-leak).

Прежние цифры завышены: train/val делились по ОКНАМ, а у пары несколько окон (top_k) →
окна одной пары попадали и в train, и в val. Здесь группировка по неупорядоченной паре
{concept1, concept2}: все окна пары целиком в одной части. Делаем 2-fold StratifiedGroupKFold —
каждая пара ровно раз оказывается в тесте; собираем out-of-fold предсказания по ВСЕМ парам и
считаем честные метрики (по окнам и по парам — мажоритарно, как в реальном применении).
Рецепт обучения тот же, что train_model_v2.py. Модель НЕ сохраняется.

Запуск из relation_matcher/ (.venv-relations):  python training/eval_holdout.py
"""
import json
from collections import Counter, defaultdict

import numpy as np
import torch
import torch.nn.functional as F
from datasets import Dataset
from sklearn.metrics import accuracy_score, classification_report, f1_score
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.utils.class_weight import compute_class_weight
from transformers import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    DataCollatorWithPadding,
    EarlyStoppingCallback,
    Trainer,
    TrainingArguments,
)

MODEL_NAME = "DeepPavlov/rubert-base-cased"
DATASET = "train_dataset_v3.json"
SEED = 43
N_SPLITS = 2  # manifest=2 пары -> макс. 2 страт. фолда; каждая пара ровно раз в тесте

data = json.load(open(DATASET, encoding="utf-8"))
labels = sorted({d["label"] for d in data})
label2id = {l: i for i, l in enumerate(labels)}
id2label = {i: l for l, i in label2id.items()}
groups = [" ||| ".join(sorted((d["concept1"], d["concept2"]))) for d in data]  # СТРОКА (hashable)
y = np.array([label2id[d["label"]] for d in data])

tok = AutoTokenizer.from_pretrained(MODEL_NAME)
collator = DataCollatorWithPadding(tokenizer=tok)


def prep(e):
    return tok(f"{e['concept1']} — {e['concept2']}: {e['text']}", truncation=True, max_length=256)


def to_ds(rows):
    ds = Dataset.from_list([{**x, "label": label2id[x["label"]]} for x in rows])
    return ds.map(prep, remove_columns=["text", "concept1", "concept2"]).rename_column("label", "labels")


class_weights = None  # переустанавливается на каждый фолд; FocalTrainer читает глобал


class FocalTrainer(Trainer):
    def compute_loss(self, model, inputs, return_outputs=False, **kw):
        labs = inputs.get("labels")
        out = model(**inputs)
        logits = out.get("logits")
        ce = F.cross_entropy(logits, labs, weight=class_weights.to(logits.device), reduction="none")
        focal = ((1 - torch.exp(-ce)) ** 2.0 * ce).mean()
        return (focal, out) if return_outputs else focal


def metrics(ep):
    logits, labs = ep
    pr = np.argmax(logits, axis=1)
    return {"accuracy": accuracy_score(labs, pr), "f1": f1_score(labs, pr, average="macro")}


sgkf = StratifiedGroupKFold(n_splits=N_SPLITS, shuffle=True, random_state=SEED)
oof_pred = np.full(len(data), -1, dtype=int)  # out-of-fold предсказание на каждый пример

for fold, (tr_idx, te_idx) in enumerate(sgkf.split(data, y, groups), 1):
    assert not ({groups[i] for i in tr_idx} & {groups[i] for i in te_idx}), "УТЕЧКА пар!"
    train = [data[i] for i in tr_idx]
    test = [data[i] for i in te_idx]
    print(f"\n--- fold {fold}: train окон {len(train)}/пар {len({groups[i] for i in tr_idx})}, "
          f"test окон {len(test)}/пар {len({groups[i] for i in te_idx})} ---")

    train_ds, test_ds = to_ds(train), to_ds(test)
    tr_lab = [label2id[x["label"]] for x in train]
    class_weights = torch.tensor(
        compute_class_weight("balanced", classes=np.unique(tr_lab), y=tr_lab), dtype=torch.float
    )
    model = AutoModelForSequenceClassification.from_pretrained(
        MODEL_NAME, num_labels=len(labels), id2label=id2label, label2id=label2id,
        hidden_dropout_prob=0.2, attention_probs_dropout_prob=0.2,
    )
    args = TrainingArguments(
        output_dir="./results_holdout", per_device_train_batch_size=4, per_device_eval_batch_size=8,
        gradient_accumulation_steps=2, learning_rate=3e-5, num_train_epochs=15, weight_decay=0.01,
        warmup_ratio=0.15, eval_strategy="epoch", save_strategy="epoch", load_best_model_at_end=True,
        metric_for_best_model="eval_f1", greater_is_better=True, logging_strategy="no",
        save_total_limit=1, seed=SEED, label_smoothing_factor=0.1, fp16=False, report_to=[],
    )
    trainer = FocalTrainer(
        model=model, args=args, train_dataset=train_ds, eval_dataset=test_ds,
        data_collator=collator, compute_metrics=metrics,
        callbacks=[EarlyStoppingCallback(early_stopping_patience=3)],
    )
    trainer.train()
    preds = trainer.predict(test_ds).predictions.argmax(axis=1)
    for local_i, global_i in enumerate(te_idx):
        oof_pred[global_i] = preds[local_i]
    del trainer, model
    import gc
    gc.collect()

# ================= честные метрики по out-of-fold предсказаниям =================
lab_range = list(range(len(labels)))
print("\n================ РЕАЛЬНОЕ КАЧЕСТВО (grouped CV по парам) ================")
print(f"per-window ({len(data)} окон):  accuracy {accuracy_score(y, oof_pred):.3f}  "
      f"macroF1 {f1_score(y, oof_pred, average='macro'):.3f}  "
      f"weightedF1 {f1_score(y, oof_pred, average='weighted'):.3f}")
print(classification_report(y, oof_pred, labels=lab_range, target_names=labels, digits=3, zero_division=0))

by_pair_pred = defaultdict(list)
by_pair_true = {}
for i in range(len(data)):
    by_pair_pred[groups[i]].append(int(oof_pred[i]))
    by_pair_true[groups[i]] = int(y[i])
pp_true, pp_pred = [], []
for g, preds in by_pair_pred.items():
    pp_pred.append(Counter(preds).most_common(1)[0][0])
    pp_true.append(by_pair_true[g])
print(f"per-PAIR ({len(pp_true)} пар, мажоритарно): accuracy {accuracy_score(pp_true, pp_pred):.3f}  "
      f"macroF1 {f1_score(pp_true, pp_pred, average='macro', zero_division=0):.3f}")
print("\n(честная оценка обобщения на невиданные пары; модель не сохранялась)")

json.dump(
    {"per_window_accuracy": float(accuracy_score(y, oof_pred)),
     "per_window_macro_f1": float(f1_score(y, oof_pred, average="macro")),
     "per_pair_accuracy": float(accuracy_score(pp_true, pp_pred)),
     "per_pair_macro_f1": float(f1_score(pp_true, pp_pred, average="macro", zero_division=0)),
     "n_pairs": len(pp_true), "n_windows": len(data)},
    open("holdout_metrics.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1,
)
