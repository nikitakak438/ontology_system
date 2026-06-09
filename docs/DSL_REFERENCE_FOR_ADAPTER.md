# DiGr DSL — справочник для Python-прокладок

> Практический справочник по языку DiGr и его Python API: что нужно, чтобы писать прокладки
> (`build_chunks_dataset.py` и т.п.) без переизучения исходников. Составлен по `docs/` и `src/`,
> ключевые факты проверены эмпирически на `GA_1_2025.tex`.

---

## 1. Что такое DiGr

DSL поверх **уже построенного AST** документа. DSL **сам не читает файл** и не меняет структуру —
он работает над `AstDocument`, который строит `document_ast`. Структура сущностей берётся из
YAML-конфига формата (`config/formats/<fmt>.yaml`).

Конвейер: `LaTeX/txt → document_ast (AST) → dsl (запросы) → результат (dict/JSON)`.

---

## 2. AST: сущности и иерархия

### Формат `tex` (`config/formats/tex.yaml`) — основной для конспектов
Иерархия вложенности:
```
document → section → subsection_scope → content_scope → semantic_block → definition → symbol
```
- `section` — корневой прикладной уровень (`\section{...}`).
- `subsection_scope` — подраздел или текст до первого `\subsection`.
- `content_scope` — область содержимого (frame/свободный текст).
- `semantic_block` — TeX-блок; **`metadata.kind`** ∈
  `theorem, lemma, proof, example, remark, digress, plain, itemize, enumerate, frametitle, subsubsection`.
- `definition` — **терминологическое определение из `\odmkey{name}{index}`**:
  - `metadata.name` — видимый термин (1-й аргумент). **Может быть пустым.**
  - `metadata.index` — индексная форма (2-й аргумент), напр. `Язык!регулярный`. **Это идентичность понятия.**
- `symbol` — один символ исходного текста. Создаётся под `semantic_block` (`symbols: true`),
  поэтому `distance(symbol)` ≈ расстояние в символах. Исключения настраиваются в `format.symbols.exclude`.

> ⚠️ **В формате `tex` НЕТ сущности `sentence` и `word`.** «Одно предложение» через DSL напрямую не
> выразить — аппроксимируется порогом `distance(symbol)` или разбиением текста блока в Python.

### Формат `txt` (`config/formats/txt.yaml`)
```
document → page → paragraph → sentence → clause → word → symbol
```
Здесь есть `sentence`, `word` и т.д. (для обычного текста, не LaTeX).

### Метаданные
Доступ в запросах через `metadata.<field>` (вложенность через точку: `metadata.kind`).

---

## 3. Три типа запросов

```dsl
FIND <entity> [WHERE <predicate>] [WITHIN <entity>[<count>]]* [RETURN <items>] [;]

CONTEXT <entity>[<count>] FOR <pat>, <pat>, ... [WITHIN <entity>[<count>]]*
        [WHERE <predicate>] [RETURN <items>] [;]

DISTANCE <selector> TO <selector> [WITHIN <entity>[<count>]]*
         [LIMIT_PAIRS nearest|all_nearest|all|<k>] RETURN <items> [;]
```

### FIND — выбрать узлы AST одного типа
```dsl
FIND definition RETURN nodes
FIND semantic_block WHERE metadata.kind = "theorem" RETURN text, count
```

### CONTEXT — минимальные окна из подряд идущих узлов базового типа, где есть все паттерны
Паттерны в `FOR`: строка `"..."`, regex `/.../flags`, или selector `entity[predicate]` (можно с алиасом `a: ...`).
Окно возвращается, только если найдены **все** паттерны. Оставляются минимальные (не вложенные) окна.
```dsl
CONTEXT semantic_block[<=8]
FOR th: semantic_block[metadata.kind = "theorem"],
    pr: semantic_block[metadata.kind = "proof"]
RETURN window, matches, distance(semantic_block), count
```
> **Важно для прокладок:** CONTEXT умеет находить окно с **парой понятий**:
> ```dsl
> CONTEXT semantic_block[<=1]
> FOR a: definition[metadata.index = "Грамматика!формальная"],
>     b: definition[metadata.index = "Грамматика!порождающая"]
> RETURN window, distance(symbol), count
> ```
> `[<=1]` ⇒ оба понятия в одном `semantic_block`; `window.text` — готовый кусок.

### DISTANCE — пары элементов и расстояние между ними
`distance(<entity>)` **обязателен** — задаёт единицу измерения (`symbol`, `semantic_block`, ...).
```dsl
DISTANCE definition[metadata.index = "A"]
TO definition[metadata.index = "B"]
LIMIT_PAIRS all
RETURN pairs, stats, distance(symbol), count
```
`LIMIT_PAIRS`: `nearest` (1 ближайшая, дефолт) · `all_nearest` (все с мин. расстоянием) · `<k>` (k ближайших) · `all`.
Расстояние = число узлов `distance(entity)` строго между концом первого и началом второго элемента пары.

---

## 4. Предикаты (WHERE и внутри `[...]` селектора)

### Сравнения
`field <op> value`, op ∈ `=  !=  ~=  !~=  <  <=  >  >=`
- `=` / `!=` — **строгое строковое** равенство/неравенство.
- `~=` / `!~=` — **регулярное выражение** (значение — `/.../` или строка-паттерн).
- `< <= > >=` — числовые (для `start`, `end`).

> ⚠️ Для точной идентичности понятия используйте `metadata.index = "Язык!регулярный"` (НЕ `~=`):
> в `~=` символы `!`, `()`, `.`, `+`, `*`, `[` `]`, `?` трактуются как regex и ломают совпадение.

### Поля
`entity`, `text`, `start`, `end`, `metadata.<field>` (любой вложенности).

### Функции
- Дерево: `has_child(sel)`, `has_descendant(sel)`, `has_ancestor(sel)`.
- Содержимое: `contains(sel|"str"|/re/)`.
- Последовательность: `follows(sel)`, `precedes(sel)` (соседи того же типа).
- Пространственно: `intersects(sel)`, `inside(sel)`.

### Логика
`AND`, `OR`, `NOT`, скобки `(...)`. Приоритет: `NOT` > `AND` > `OR`.

> ⚠️ Запрос идёт по **реальному** AST. В `tex` у `sentence` нет — а у `section`/`semantic_block`
> прямые дети не `word`. Если сомневаетесь в глубине — `has_descendant` вместо `has_child`.

---

## 5. RETURN и форма результата

`result.to_dict()` → `{"type", "count", "returns":[...], "items":[...], ["stats"], ["source"]}`.

### FIND (`RETURN nodes|text|span|count|source`, дефолт `nodes, count`)
```jsonc
{ "type": "find_query_execution_result", "count": N,
  "items": [ {
     "nodes": {"entity","text","start","end","metadata":{...}},  // при RETURN nodes
     "text":  "...",                                              // при RETURN text
     "span":  {"start","end"}                                     // при RETURN span
  } ] }
```
Для `definition`: `items[i]["nodes"]["metadata"]` = `{"name","index"}`.
Для `semantic_block`: `metadata` = `{"kind"}` (если есть).

### DISTANCE (`RETURN pairs|stats|distance(e)|count|source`, дефолт `pairs, stats, count`)
```jsonc
{ "type": "distance_query_execution_result", "count": N,
  "items": [ { "left": <node>, "right": <node>,
               "span": {"start","end"},                 // покрывает оба элемента
               "distance": {"unit": "symbol", "value": 344} } ],
  "stats": {"count","mean","variance","min","max"} }
```

### CONTEXT (`RETURN window|text|span|matches|distance(e)|count`, дефолт `window, count`)
```jsonc
{ "type": "context_query_execution_result", "count": N,
  "items": [ {
     "window": {"base_entity","span":{"start","end"},"text":"...","nodes":[...]},
     "matches": [ {"name","source_type","matched_text"?, "nodes"?:[...]} ],
     "distances": [ {"left_pattern","right_pattern","unit","value"} ]  // при RETURN distance(e)
  } ] }
```
`<node>` (компактный) = `{"entity","text","start","end","metadata"}`.
**`window.text` = `document.root.text[span.start:span.end]`** (точный срез исходника).

---

## 6. Python API

```python
from document_ast import ActorAstParser
from dsl import ActorDslEngine

parser = ActorAstParser.from_config_dir("config/formats")
document = parser.parse("GA_1_2025.tex")     # format авто-определяется по расширению; ~1 c
engine = ActorDslEngine()                     # держать один экземпляр и переиспользовать

result = engine.execute(document, 'FIND definition RETURN nodes')
data = result.to_dict()                       # обычный dict, JSON-сериализуемый

full_text = document.root.text                # полный исходный текст документа
```
- `AstDocument`: `.source_path`, `.format_name`, `.root_entity`, `.root` (корневой `AstNode`).
- `AstNode`: `.entity`, `.text`, `.start`, `.end`, `.children`, `.metadata`, `.to_dict()`.
- Классы результатов: `FindQueryExecutionResult`, `ContextQueryExecutionResult`,
  `DistanceQueryExecutionResult` (все с `.to_dict()`), импортируемы из `dsl`.

Запуск скриптов (как `run_examples.py`), из корня репозитория:
```bash
PYTHONPATH=src python build_chunks_dataset.py ...     # WSL/Linux/macOS
```

---

## 7. Проверенные факты и подводные камни

- **Полный текст = `document.root.text`.** `node.start/end` — смещения **в этой строке**;
  `full_text[node.start:node.end] == node.text` (даже после trim сегментатора). Отдельный
  `open(tex).read()` не нужен (и рискует рассинхроном CRLF/кодировки).
- **Runtime синхронный** (`ManualActorDriver`): без процессов/потоков ⇒ guard `if __name__ == "__main__"`
  не обязателен для корректности. Но **каждый `execute()` пересобирает `DocumentIndex`** (обход всего
  дерева, включая все `symbol`) ⇒ **~0.5–0.6 c на запрос**, парсинг ~1 c.
  - Мало запросов (≤ десятков пер-парных) — ок.
  - Много — лучше 1–2 раза `FIND` и дальше считать в Python по offsets.
- `metadata.index` — **точное** совпадение через `=`, не `~=` (см. §4).
- В тексте литерала запроса экранировать `\` → `\\` и `"` → `\"`.
- **Понятия повторяются**: `FIND definition` отдаёт по одному item на **каждое** вхождение
  `\odmkey` (в `GA_1_2025.tex`: **325** вхождений, **281** уникальный `index`). Дедуп — по `index`.
- `metadata.name` бывает пустым (напр. `\odmkey{}{Грамматика!порождающая}`) — для идентичности
  использовать `index`, имя — только как подпись (с фолбэком на index).
- `semantic_block` внутри одного `content_scope` — **не вложены** друг в друга, идут плоско и
  не пересекаются ⇒ для «в каком блоке offset» можно бинпоиском по отсортированным границам.

---

## 8. Карта файлов (для быстрого возврата)

| Что | Где |
|---|---|
| Грамматика (EBNF) | `docs/dsl_grammar.ebnf` |
| Язык, примеры | `docs/dsl_language.md`, `docs/dsl_quickstart.md` |
| DISTANCE/CONTEXT примеры | `docs/dsl_distance_functionality.md` |
| Форма `to_dict()` | `src/dsl/execution/query_results.py` |
| Семантика `=` vs `~=` | `src/dsl/execution/predicate_evaluator.py` |
| `document.root.text` = полный текст | `src/document_ast/runtime/ast_builder.py` |
| Модель AST | `src/document_ast/model/ast_node.py`, `ast_document.py` |
| Парсер документа (API) | `src/document_ast/api/document_parser.py` |
| Движок DSL (API) | `src/dsl/api/engine.py` |
| Конфиг tex/txt | `config/formats/tex.yaml`, `config/formats/txt.yaml` |
