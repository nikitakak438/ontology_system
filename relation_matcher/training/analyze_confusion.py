import json
import numpy as np
import matplotlib.pyplot as plt

from datasets import Dataset
from transformers import AutoTokenizer, AutoModelForSequenceClassification, Trainer
from sklearn.metrics import confusion_matrix, ConfusionMatrixDisplay

# ======================
# 1. Загружаем модель
# ======================

model_path = "relation_model"

model = AutoModelForSequenceClassification.from_pretrained(model_path)
tokenizer = AutoTokenizer.from_pretrained(model_path)

# ======================
# 2. Загружаем датасет
# ======================

with open("dataset_train.json", "r", encoding="utf-8") as f:
    data = json.load(f)

# ======================
# 3. Восстанавливаем label mapping
# ======================

labels = sorted(list(set(item["label"] for item in data)))
label2id = {l: i for i, l in enumerate(labels)}
id2label = {i: l for l, i in label2id.items()}

for item in data:
    item["label"] = label2id[item["label"]]

# ======================
# 4. Dataset + токенизация
# ======================

dataset = Dataset.from_list(data)

def preprocess(example):
    return tokenizer(example["text"], truncation=True, padding="max_length", max_length=128)

dataset = dataset.map(preprocess)

# ⚠️ тот же split как при обучении
dataset = dataset.train_test_split(test_size=0.2)

# ======================
# 5. Предсказания
# ======================

trainer = Trainer(model=model)

predictions = trainer.predict(dataset["test"])

logits = predictions.predictions
y_true = predictions.label_ids
y_pred = np.argmax(logits, axis=1)

# ======================
# 6. Confusion Matrix
# ======================



unique_labels = sorted(list(set(y_true) | set(y_pred)))

cm = confusion_matrix(y_true, y_pred, labels=unique_labels)

labels_names = [id2label[i] for i in unique_labels]

disp = ConfusionMatrixDisplay(confusion_matrix=cm, display_labels=labels_names)

plt.figure(figsize=(8, 6))
disp.plot(cmap="Blues", xticks_rotation=45)
plt.title("Confusion Matrix")
plt.show()

# ======================
# 7. Вывод ошибок
# ======================

print("\n=== ОШИБКИ МОДЕЛИ ===\n")

for i in range(len(y_true)):
    if y_true[i] != y_pred[i]:
        print("TEXT:", dataset["test"][i]["text"])
        print("TRUE:", id2label[y_true[i]])
        print("PRED:", id2label[y_pred[i]])
        print("-" * 60)