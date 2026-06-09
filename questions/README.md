# questions/ — генерация тестовых вопросов по парам понятий

Шаблонная генерация вопросов (без LLM) из пар понятий со связью. Источник — **главный артефакт
основного конвейера** `../chunks_ontology_text.jsonl` (пары, для которых найден эталонный кусок текста
и которые загружены в Qdrant). Раньше папка извлекала предложения из PDF — эта ветка удалена, её
заменил основной конвейер DSL→куски.

## Скрипты

```
questions/
├── src/
│   ├── relations.py              # нормализация типа связи (нижний регистр) + русские формулировки 9 типов
│   ├── generate_questions.py     # ЗАКРЫТЫЕ вопросы (тест с вариантами)
│   ├── clean_questions.py        # дедуп + фильтрация закрытых вопросов
│   └── generate_open_questions.py# ОТКРЫТЫЕ вопросы (+ эталонный ответ)
└── data/                         # выходные JSON (генерируются)
```

Вход — любой из трёх форматов (определяется автоматически):
- `../chunks_ontology_text.jsonl` — основной (`concept_a/concept_b/relation_type/reference_chunk/index_a/index_b/source`);
- `data/train_dataset.json` — курированный (`concept1/concept2/text c [ENT1]/[ENT2]/label`);
- `source_items_*.json` — (`sentence/concept1/concept2/relation`).

Тип связи всегда приводится к **каноническому нижнему регистру** (`Inheritance→generalization`,
остальные — в нижний регистр), как у модели `relation_matcher`. Поддержаны все 9 типов UML:
`generalization, aggregation, composition, association, dependency, input, output, instance, manifest`.

## Запуск (лёгкое окружение `../.venv`, чистый stdlib)

```bash
# Закрытые вопросы (по умолчанию источник = ../chunks_ontology_text.jsonl)
python src/generate_questions.py        --out data/questions.json
python src/clean_questions.py            --src data/questions.json --out data/questions_clean.json

# Открытые вопросы (вопрос + эталонный ответ)
python src/generate_open_questions.py    --out data/open_questions_clean.json
```

Затем банк загружается в Qdrant (коллекция `questions`) скриптом из корня — см.
[../README.md](../README.md): `python load_questions_qdrant.py`.

## Форматы выхода

Закрытый вопрос (`questions_clean.json`):
```json
{
  "kind": "closed", "type": "related_to_c1",
  "question": "Какое понятие связано с понятием «алфавит» отношением ассоциации?",
  "options": ["множество букв", "граф", "предикат", "функция"],
  "correct": "множество букв",
  "source": "Множество букв называется алфавитом.",
  "concept_a": "алфавит", "concept_b": "множество букв",
  "index_a": "Алфавит", "index_b": "Множество букв",
  "relation": "association", "reference_chunk": "Множество букв называется алфавитом.",
  "source_file": "all_lectures.tex"
}
```

Открытый вопрос (`open_questions_clean.json`):
```json
{
  "kind": "open", "question_type": "definition",
  "question": "Что такое слово?",
  "concept_a": "слово", "concept_b": "последовательность",
  "index_a": "Слово", "index_b": "Последовательность",
  "relation": "generalization",
  "reference_answer": "Слово — это последовательность символов из заданного алфавита.",
  "reference_chunk": "Слово — это последовательность символов из заданного алфавита.",
  "source_file": "all_lectures.tex"
}
```

Сквозные ключи пары (`concept_a/concept_b/index_a/index_b/relation/reference_chunk`) нужны загрузчику
`load_questions_qdrant.py`, чтобы сгруппировать вопросы по точке **пара+связь**.

### Типы закрытых вопросов

| Тип               | Шаблон                                           | Применим к связи |
|-------------------|--------------------------------------------------|------------------|
| `related_to_c1`   | Какое понятие связано с «A» отношением X? → B     | любая            |
| `related_to_c2`   | Какое понятие связано с «B» отношением X? → A     | любая            |
| `what_relation`   | Каким отношением связаны «A» и «B»? → тип связи    | любая            |
| `subtype_of`      | Что является частным случаем «B»? → A             | generalization   |
| `consists_of`     | Из чего состоит «B»? → A                          | aggregation/composition |
| `input_of`        | Что подаётся на вход для «B»? → A                 | input            |
| `output_of`       | Что является результатом (выходом) «A»? → B        | output           |
| `depends_on`      | От чего зависит «A»? → B                          | dependency       |
| `instance_of`     | Экземпляром какого понятия является «A»? → B       | instance         |
| `manifestation_of`| Проявлением какого понятия является «A»? → B        | manifest         |
