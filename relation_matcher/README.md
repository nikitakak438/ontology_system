# relation_matcher — классификатор типа связи между понятиями

Дообученный классификатор (RuBERT, `DeepPavlov/rubert-base-cased`), который по паре понятий и
фрагменту учебника предсказывает **тип связи**. Это шаг B пайплайна ВКР (см. `../README.md`):
заполняет поле `predicted_relation_type` в `chunks_ontology_text.jsonl`.

Актуальная модель — **`relation_model_v3/`** (9 классов UML, обучена на реальных кусках учебника).
Модели v1/v2 удалены как устаревшие.

| метка (lower) | онтология | смысл |
|---|---|---|
| `generalization` | Inheritance | обобщение / «является частным случаем» |
| `aggregation` | Aggregation | агрегация / «состоит из» |
| `composition` | Composition | композиция (сильная агрегация) |
| `association` | Association | ассоциация общего вида |
| `dependency` | Dependency | зависимость |
| `input` / `output` | Input / Output | вход/выход (напр. операнд/результат операции) |
| `instance` | Instance | экземпляр класса |
| `manifest` | Manifest | манифестация |

## Структура папки

```
relation_matcher/
├── relation_model_v3/        АКТУАЛЬНАЯ модель (config + веса + токенизатор)
├── predict_relations.py      ИНФЕРЕНС: проставляет predicted_relation_type парам из chunks
├── train_dataset_v3.json     датасет обучения: 829 примеров из РЕАЛЬНЫХ кусков, 9 классов
├── train_dataset.json        (старые ~100 искусственных шаблонов — для подмешивания/истории)
├── holdout_metrics.json      ЧЕСТНОЕ качество (grouped CV по парам)
├── compare_models.py         сравнение моделей на реальных кусках (chunks_ontology_text.jsonl)
├── example_simulation.json   образец «чистых» примеров без [ENT]-маркеров
├── data/                     raw.pdf (учебник) + text.txt (извлечённый текст)
├── training/                 ЗАПУСКАТЬ ИЗ relation_matcher/ (пути CWD-относительные):
│   ├── build_train_dataset.py  собрать train_dataset_v3.json (онтология → DSL CONTEXT → [ENT])
│   ├── train_model_v2.py       обучение (Focal Loss, 15 эпох, EarlyStopping); параметризован
│   ├── eval_holdout.py         ЧЕСТНАЯ оценка: 2-fold grouped CV ПО ПАРАМ (без train-leak)
│   ├── pdf_to_txt.py           data/raw.pdf → data/text.txt
│   ├── main_pipeline.py        (старое) сбор датасета через BM25+pymorphy
│   ├── train_model.py          (старое) обучение v1
│   └── analyze_confusion.py / LOG.md
└── TODO.md
```

## Полный цикл (всё из окружения `.venv-relations`)

```bash
# 1) Собрать датасет из реальных кусков учебника (онтология -> CONTEXT -> примеры с [ENT1]/[ENT2]).
#    --no-old = только реальные примеры (без подмешивания старых шаблонов).
cd relation_matcher && python training/build_train_dataset.py --no-old      # -> train_dataset_v3.json

# 2) Обучить модель v3 (скрипт параметризован --dataset/--output-model/--results-dir).
python training/train_model_v2.py --dataset train_dataset_v3.json \
       --output-model relation_model_v3 --results-dir ./results_v3
#    После обучения каталог чекпойнтов results_v3/ можно удалить (≈2 ГБ).

# 3) Честно измерить качество (grouped CV по парам — НЕ по окнам, иначе утечка).
python training/eval_holdout.py                                             # -> holdout_metrics.json

# 4) Проставить предсказанный тип в куски (из КОРНЯ репозитория):
cd .. && .venv-relations/Scripts/python relation_matcher/predict_relations.py \
    --chunks chunks_ontology_text.jsonl --model-dir relation_matcher/relation_model_v3 \
    --format prefix --inplace --with-confidence

# 5) Сравнить модели на реальных кусках (если несколько):
python relation_matcher/compare_models.py --models relation_model_v3
```

## Формат входа модели (ВАЖНО)
Обучение и инференс используют строку **`"{concept1} — {concept2}: {текст}"`** (тире U+2014,
`max_length=256`), где в тексте слова понятий заменены маркерами **`[ENT1]`/`[ENT2]`**.
`predict_relations.py` это воспроизводит: размечает понятия (нормализация pymorphy3, понимает
многословные и переставленные формы), направление `concept_a → [ENT1]`, `concept_b → [ENT2]`
(метка направленная). По умолчанию `--format auto` сам подбирает формат, но для v3 используйте
`--format prefix`.

## ⚠️ Честное качество
«Утечечная» оценка (train/val по ОКНАМ, у пары несколько окон) давала завышенные **0.81**.
Корректная оценка `eval_holdout.py` (разбиение **по парам**, out-of-fold) даёт **реальное
качество ≈0.58 accuracy / 0.41 macro-F1** на невиданных парах. Крупные классы
(generalization/input/output) рабочие; редкие (composition 5 пар, manifest 2, association 14)
почти не обобщаются — мало данных. Главный рычаг улучшения — **больше размеченных пар**
(особенно редких классов); порог близости в `CONTEXT` (`--window-blocks`) тоже влияет на охват.

> Замечание про обучение на CPU: чекпойнт `optimizer.pt` ~1.4 ГБ; держите ≥3 ГБ свободно,
> `save_total_limit=1`, и удаляйте `results_v3/` после. На CPU полный прогон ~15–50 мин.
