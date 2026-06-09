import json
import torch
import torch.nn.functional as F
import numpy as np
import random
from datasets import Dataset
from sklearn.model_selection import train_test_split
from sklearn.metrics import accuracy_score, f1_score
from transformers import (
    AutoTokenizer,
    AutoModelForSequenceClassification,
    Trainer,
    TrainingArguments,
    EarlyStoppingCallback,
    DataCollatorWithPadding,
)
from collections import Counter
from sklearn.utils.class_weight import compute_class_weight
import torch.nn as nn


MODEL_NAME = "DeepPavlov/rubert-base-cased"


class FocalLossTrainer(Trainer):
    """Focal Loss фокусируется на трудных примерах — лучше чем weighted CE при сильном дисбалансе."""
    def compute_loss(self, model, inputs, return_outputs=False, **kwargs):
        labels = inputs.get("labels")
        outputs = model(**inputs)
        logits = outputs.get("logits")

        ce_loss = F.cross_entropy(
            logits, labels,
            weight=class_weights.to(logits.device),
            reduction="none"
        )
        pt = torch.exp(-ce_loss)
        focal_loss = ((1 - pt) ** 2.0 * ce_loss).mean()

        return (focal_loss, outputs) if return_outputs else focal_loss


# ======================
# Загрузка данных
# ======================

with open("train_dataset.json", "r", encoding="utf-8") as f:
    data = json.load(f)

# ======================
# Label mapping
# ======================
def build_label_mapping(dataset):
    labels = sorted(list(set(item["label"] for item in dataset)))
    label2id = {l: i for i, l in enumerate(labels)}
    id2label = {i: l for l, i in label2id.items()}
    return label2id, id2label

label2id, id2label = build_label_mapping(data)


# ======================
# Dataset
# ======================

for item in data:
    item["label"] = label2id[item["label"]]

random.seed(43)
random.shuffle(data)

label_counts = Counter([x["label"] for x in data])
print("Распределение классов:", {id2label[k]: v for k, v in label_counts.items()})

rare_classes = {label for label, count in label_counts.items() if count < 2}
rare_data = [x for x in data if x["label"] in rare_classes]
normal_data = [x for x in data if x["label"] not in rare_classes]

# 0.2 вместо 0.3 — больше данных для обучения при маленьком датасете
train_data, val_data = train_test_split(
    normal_data,
    test_size=0.2,
    random_state=43,
    stratify=[x["label"] for x in normal_data],
)

train_data.extend(rare_data)


train_ds = Dataset.from_list(train_data)
val_ds = Dataset.from_list(val_data)

tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)

def preprocess(example):
    # Добавляем имена концептов перед текстом — помогает при зашумлённых длинных текстах
    augmented = f"{example['concept1']} — {example['concept2']}: {example['text']}"
    return tokenizer(augmented, truncation=True, max_length=256)

train_ds = train_ds.map(preprocess, remove_columns=["text", "concept1", "concept2"])
val_ds = val_ds.map(preprocess, remove_columns=["text", "concept1", "concept2"])

train_ds = train_ds.rename_column("label", "labels")
val_ds = val_ds.rename_column("label", "labels")

data_collator = DataCollatorWithPadding(tokenizer=tokenizer)

# ======================
# Модель
# ======================

model = AutoModelForSequenceClassification.from_pretrained(
    MODEL_NAME,
    num_labels=len(label2id),
    id2label=id2label,
    label2id=label2id,
    hidden_dropout_prob=0.2,
    attention_probs_dropout_prob=0.2,
)


# ======================
# Метрики
# ======================

def compute_metrics(eval_pred):
    logits, labels = eval_pred
    preds = np.argmax(logits, axis=1)
    return {
        "accuracy": accuracy_score(labels, preds),
        "f1": f1_score(labels, preds, average="macro"),
        "f1_weighted": f1_score(labels, preds, average="weighted"),
    }

# ======================
# Обучение
# ======================

training_args = TrainingArguments(
    output_dir="./results",
    per_device_train_batch_size=4,
    per_device_eval_batch_size=4,
    gradient_accumulation_steps=2,   # эффективный batch = 8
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
    save_total_limit=1,
    seed=43,
    max_grad_norm=1.0,
    label_smoothing_factor=0.1,      # снижает переобучение на маленьком датасете
    fp16=torch.cuda.is_available(),
)

labels_for_weights = [x["label"] for x in train_data]

class_weights = compute_class_weight(
    class_weight="balanced",
    classes=np.unique(labels_for_weights),
    y=labels_for_weights
)
# Убираем произвольный множитель *2 — balanced уже корректно обрабатывает дисбаланс
class_weights = torch.tensor(class_weights, dtype=torch.float)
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

print("\n--- Ошибки классификации ---")
for i in range(len(y_pred)):
    if y_pred[i] != y_true[i]:
        print(f"  pred: {id2label[y_pred[i]]:20s} | true: {id2label[y_true[i]]}")
        print(f"  text: {val_data[i]['text'][:100]}")
        print()

model.save_pretrained("relation_model")
tokenizer.save_pretrained("relation_model")
