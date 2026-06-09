# Использование онтологий для контроля понятийных знаний студентов

## DiGr — извлечение понятий и связей из учебных конспектов (ВКР)

**Цель:** система контроля понятийных знаний студентов. По учебнику (размеченный LaTeX) и
готовой онтологии понятий строится база **{пара понятий → эталонный фрагмент текста → тип
связи}**, по которой потом можно проверять ответы студентов (семантический поиск в Qdrant).

Что уже работает на данный момент (прототип, end-to-end):

```
учебник (data/all_lectures.tex)  +  онтология (pairs_w_relation.json, 414 пар, 9 типов связи)
        │
        ▼  build_chunks_dataset.py        (DSL CONTEXT — текстовый поиск пары в учебнике)
chunks_ontology_text.jsonl  =  372 пары × {истинный тип, ПРЕДСКАЗ. тип, эталонный кусок}
        │                              ▲
        │  relation_matcher/            │ predicted_relation_type заполняет модель v3
        ▼  (RuBERT-классификатор, 9 классов)
        │
        ▼  load_qdrant.py                (эмбеддинги e5 → векторная БД)
qdrant_db/  =  367 точек в коллекции concept_pairs  →  семантический поиск
        │
        ▼  questions/ (шаблонная генерация) + load_questions_qdrant.py
qdrant_db/  =  коллекция questions (367 точек пара+связь, 3563 вопроса closed+open)
        │
        ▼  UI/ (FastAPI + фронтенд)        тренажёр: вопрос → ответ студента → оценка
проверка знаний: closed = точное совпадение · open = косинус-гейт + RU-NLI (entailment/contradiction)
(ловит противоположный смысл; метрики и сравнение методов — UI/eval/, F1 0.72→0.92)
```

## Структура репозитория

```
DiGr/
├── src/  config/                DSL DiGr: парсер LaTeX + движок запросов (FIND/CONTEXT/DISTANCE)
│                                 запуск: PYTHONPATH=src ; см. docs/DSL_REFERENCE_FOR_ADAPTER.md
├── data/                         ИСТОЧНИК: all_lectures.tex (склейка лекций DM2022_0..10, \odmkey)
│                                 + сами главы DM2022_*.tex
├── pairs_w_relation.json         ОНТОЛОГИЯ-ИСТИНА: 414 связей {name1, name2, type}, 9 типов UML
│
├── build_chunks_dataset.py       шаг A: пара понятий → эталонный кусок (DSL CONTEXT, текстовый поиск)
├── chunks_ontology_text.jsonl    ← главный артефакт: 372 пары (см. формат ниже)
│
├── relation_matcher/             шаг B: классификатор ТИПА СВЯЗИ (RuBERT, модель v3)
│   ├── relation_model_v3/            обученная модель (9 классов)  ← ЕДИНСТВЕННАЯ актуальная
│   ├── predict_relations.py          инференс: проставляет predicted_relation_type
│   ├── train_dataset_v3.json         датасет обучения (829 примеров из реальных кусков)
│   ├── holdout_metrics.json          ЧЕСТНОЕ качество (см. ниже)
│   ├── compare_models.py             сравнение моделей на реальных кусках
│   ├── training/                     сборка датасета, обучение, честная оценка (см. README там)
│   └── data/                         raw.pdf (учебник-PDF) + text.txt (извлечённый текст)
│
├── load_qdrant.py                шаг C: эмбеддинги кусков (e5) → Qdrant (коллекция concept_pairs)
├── qdrant_db/                    локальная векторная БД (генерируется; в .gitignore)
│
├── questions/                    шаг D: шаблонная генерация вопросов из пар (closed + open), без LLM
│   └── src/{generate_questions,clean_questions,generate_open_questions,relations}.py
├── load_questions_qdrant.py      шаг D: банк вопросов → Qdrant (коллекция questions, пара+связь)
│
├── UI/                           шаг E: тренажёр (FastAPI + фронтенд) — вопрос → ответ → оценка
│   └── {api,trainer_mode}.py, frontend/index.html
│
├── resolve_ontology.py           (легаси) сопоставление имён онтологии с индексами DSL — НЕ нужно
│                                 текущему текстовому подходу, оставлено на всякий случай
├── docs/  tests/                 документация DSL и тесты DSL
└── requirements*.txt             зависимости (см. «Окружения»)
```

## Пайплайн — как запускать

Два окружения (части разного веса), см. «Окружения» ниже. Команды — из корня репозитория.

```bash
# A. Пары онтологии → эталонные куски (DSL CONTEXT ищет, где пара встречается в тексте).
#    Лёгкое окружение .venv (DSL + PyYAML). PYTHONPATH=src обязателен.
PYTHONPATH=src .venv/Scripts/python build_chunks_dataset.py \
    --tex data/all_lectures.tex --pairs pairs_w_relation.json \
    --jsonl-out chunks_ontology_text.jsonl --window-blocks 2

# B. Проставить ПРЕДСКАЗАННЫЙ тип связи моделью v3 (истинный relation_type не трогается).
#    Тяжёлое окружение .venv-relations (torch/transformers/pymorphy3).
.venv-relations/Scripts/python relation_matcher/predict_relations.py \
    --chunks chunks_ontology_text.jsonl --model-dir relation_matcher/relation_model_v3 \
    --format prefix --inplace --with-confidence

# C. Загрузить куски в Qdrant (эмбеддинги e5) и/или искать.
.venv-relations/Scripts/python load_qdrant.py --chunks chunks_ontology_text.jsonl --qdrant-path ./qdrant_db
.venv-relations/Scripts/python load_qdrant.py --query "из чего состоит слово" --top 5

# D. Сгенерировать банк вопросов из пар (closed + open) и загрузить в Qdrant (коллекция questions).
#    Генерация — лёгкое .venv (чистый stdlib); загрузка — .venv-relations (e5 + qdrant).
cd questions && ../.venv/Scripts/python src/generate_questions.py && \
    ../.venv/Scripts/python src/clean_questions.py && \
    ../.venv/Scripts/python src/generate_open_questions.py && cd ..
.venv-relations/Scripts/python load_questions_qdrant.py --qdrant-path ./qdrant_db

# E. Запустить тренажёр (FastAPI + фронтенд), открыть http://127.0.0.1:8000/
cd UI && ../.venv-relations/Scripts/python -m uvicorn api:app --host 127.0.0.1 --port 8000
```

(Пере)обучение/оценка модели — в `relation_matcher/README.md`.
Генерация вопросов и тренажёр — в `questions/README.md` и `UI/README.md`.

## Формат `chunks_ontology_text.jsonl` (одна строка = одна пара)

| поле | смысл |
|------|-------|
| `concept_a`, `concept_b` | пара понятий (имена из онтологии, в нижнем регистре) |
| `relation_type` | **истинный** тип связи из онтологии (Inheritance/Aggregation/Input/Output/Dependency/Association/Instance/Manifest/Composition) |
| `predicted_relation_type` | тип, **предсказанный моделью v3** (метки в нижнем регистре, Inheritance→generalization); null до прогона `predict_relations.py` |
| `predicted_relation_confidence` | уверенность предсказания (0..1) |
| `reference_chunk` | чистый фрагмент учебника (целые предложения), где пара встречается |
| `index_a`, `index_b` | исходные имена понятий из онтологии (с заглавной) |
| `source` | имя файла-источника |

## Окружения

```bash
# .venv — DSL + сбор кусков (лёгкое: только PyYAML)
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt

# .venv-relations — модель связей + Qdrant (тяжёлое: torch/transformers/pymorphy3/...)
python -m venv .venv-relations
.venv-relations/Scripts/pip install torch --index-url https://download.pytorch.org/whl/cpu
.venv-relations/Scripts/pip install -r requirements-relations.txt   # обучение/инференс/оценка
.venv-relations/Scripts/pip install -r requirements-adapter.txt     # qdrant-client + sentence-transformers
```

## Статус и качество

- [x] DSL-парсер · сбор эталонных кусков (текстовый `CONTEXT`, **372/414 пар**) · истинные типы из онтологии
- [x] Классификатор типа связи **v3** (9 классов) · простановка `predicted_relation_type` · загрузка в Qdrant
- [x] Генерация вопросов (closed+open, 9 типов связи) → Qdrant (коллекция `questions`) · тренажёр UI
- [x] Проверка ответов: closed — точным совпадением; **open — гибрид косинус+RU-NLI** (косинусный
      тематический гейт + entailment/contradiction), ловит противоположный смысл. Авто-eval-набор +
      метрики (`UI/eval/`): **F1 0.72 (косинус) → 0.92 (NLI/гибрид)**
- [ ] Чистка шумных эталонов · калибровка `NLI_THRESHOLD` на реальных ответах · LLM-судья для частичного балла

**Честное качество модели v3** (grouped CV по парам, без train-leak — `holdout_metrics.json`):
**≈0.58 accuracy / 0.41 macro-F1** на невиданных парах (а НЕ 0.81 — то была утечка). Крупные
классы (generalization/input/output) рабочие; редкие (composition, manifest, association) слабы —
мало размеченных пар. Детали и пути улучшения — в [relation_matcher/README.md](relation_matcher/README.md).
