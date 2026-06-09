"""train_model_v2.py — дообучение классификатора типа связи на РЕАЛЬНЫХ кусках.

То же, что train_model.py, но: читает train_dataset_v2.json (реальные куски учебника +
старые примеры, унифицированные метки, до 9 классов) и сохраняет НОВУЮ модель в
relation_model_v2/ — старую relation_model/ НЕ трогает. Число классов выводится из данных.

Запуск из relation_matcher/ (окружение с torch/transformers/datasets/accelerate):
    cd relation_matcher && python training/train_model_v2.py
"""
import json
import random
from collections import Counter

import numpy as np
import torch
import torch.nn.functional as F
from datasets import Dataset
from sklearn.metrics import accuracy_score, f1_score
from sklearn.model_selection import train_test_split
from sklearn.utils.class_weight import compute_class_weight
from transformers import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    DataCollatorWithPadding,
    EarlyStoppingCallback,
    Trainer,
    TrainingArguments,
)

import argparse

_p = argparse.ArgumentParser(description="Дообучение классификатора типа связи")
_p.add_argument("--dataset", default="train_dataset_v2.json", help="JSON с примерами {concept1,concept2,text,label}")
_p.add_argument("--output-model", default="relation_model_v2", help="куда сохранить модель")
_p.add_argument("--results-dir", default="./results_v2", help="каталог чекпойнтов Trainer")
_args, _ = _p.parse_known_args()

MODEL_NAME = "DeepPavlov/rubert-base-cased"
DATASET = _args.dataset
OUTPUT_MODEL = _args.output_model
RESULTS_DIR = _args.results_dir


class FocalLossTrainer(Trainer):
    """Focal Loss фокусируется на трудных примерах — лучше weighted CE при дисбалансе."""

    def compute_loss(self, model, inputs, return_outputs=False, **kwargs):
        labels = inputs.get("labels")
        outputs = model(**inputs)
        logits = outputs.get("logits")
        ce = F.cross_entropy(logits, labels, weight=class_weights.to(logits.device), reduction="none")
        pt = torch.exp(-ce)
        focal = ((1 - pt) ** 2.0 * ce).mean()
        return (focal, outputs) if return_outputs else focal


with open(DATASET, "r", encoding="utf-8") as f:
    data = json.load(f)


def build_label_mapping(dataset):
    labels = sorted({item["label"] for item in dataset})
    label2id = {l: i for i, l in enumerate(labels)}
    return label2id, {i: l for l, i in label2id.items()}


label2id, id2label = build_label_mapping(data)
for item in data:
    item["label"] = label2id[item["label"]]

random.seed(43)
random.shuffle(data)
print("Распределение классов:", {id2label[k]: v for k, v in Counter(x["label"] for x in data).items()})

label_counts = Counter(x["label"] for x in data)
rare = {lab for lab, c in label_counts.items() if c < 2}
rare_data = [x for x in data if x["label"] in rare]
normal_data = [x for x in data if x["label"] not in rare]

train_data, val_data = train_test_split(
    normal_data, test_size=0.2, random_state=43,
    stratify=[x["label"] for x in normal_data],
)
train_data.extend(rare_data)

train_ds = Dataset.from_list(train_data)
val_ds = Dataset.from_list(val_data)

tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)


def preprocess(example):
    augmented = f"{example['concept1']} — {example['concept2']}: {example['text']}"
    return tokenizer(augmented, truncation=True, max_length=256)


train_ds = train_ds.map(preprocess, remove_columns=["text", "concept1", "concept2"])
val_ds = val_ds.map(preprocess, remove_columns=["text", "concept1", "concept2"])
train_ds = train_ds.rename_column("label", "labels")
val_ds = val_ds.rename_column("label", "labels")
data_collator = DataCollatorWithPadding(tokenizer=tokenizer)

model = AutoModelForSequenceClassification.from_pretrained(
    MODEL_NAME, num_labels=len(label2id), id2label=id2label, label2id=label2id,
    hidden_dropout_prob=0.2, attention_probs_dropout_prob=0.2,
)


def compute_metrics(eval_pred):
    logits, labels = eval_pred
    preds = np.argmax(logits, axis=1)
    return {
        "accuracy": accuracy_score(labels, preds),
        "f1": f1_score(labels, preds, average="macro"),
        "f1_weighted": f1_score(labels, preds, average="weighted"),
    }


training_args = TrainingArguments(
    output_dir=RESULTS_DIR,
    per_device_train_batch_size=4,
    per_device_eval_batch_size=4,
    gradient_accumulation_steps=2,
    learning_rate=3e-5,
    num_train_epochs=15,
    weight_decay=0.01,
    warmup_ratio=0.15,
    eval_strategy="epoch",
    save_strategy="epoch",
    load_best_model_at_end=True,
    metric_for_best_model="eval_f1",
    greater_is_better=True,
    logging_strategy="epoch",
    save_total_limit=1,                 # храним только лучший чекпойнт (экономия диска)
    seed=43,
    max_grad_norm=1.0,
    label_smoothing_factor=0.1,
    fp16=torch.cuda.is_available(),
)

labels_for_weights = [x["label"] for x in train_data]
class_weights = torch.tensor(
    compute_class_weight("balanced", classes=np.unique(labels_for_weights), y=labels_for_weights),
    dtype=torch.float,
)
print("Веса классов:", {id2label[i]: round(w, 3) for i, w in enumerate(class_weights.tolist())})

trainer = FocalLossTrainer(
    model=model,
    args=training_args,
    train_dataset=train_ds,
    eval_dataset=val_ds,
    data_collator=data_collator,
    compute_metrics=compute_metrics,
    callbacks=[EarlyStoppingCallback(early_stopping_patience=3)],
)

trainer.train()
trainer.evaluate()

preds = trainer.predict(val_ds)
y_pred = preds.predictions.argmax(axis=1)
y_true = preds.label_ids
print("\n=== Результаты на val ===")
print(f"Macro F1: {f1_score(y_true, y_pred, average='macro'):.4f}")
print(f"Accuracy: {accuracy_score(y_true, y_pred):.4f}")

model.save_pretrained(OUTPUT_MODEL)
tokenizer.save_pretrained(OUTPUT_MODEL)
print(f"\nМодель сохранена в {OUTPUT_MODEL}/ (старая relation_model/ не тронута).")
