"""relations.py — единая нормализация типов связи + русские формулировки.

Источник вопросов теперь — основной конвейер (chunks_ontology_text.jsonl), где тип связи
лежит в поле relation_type в исходном регистре онтологии (Inheritance, Aggregation, Input, ...).
Здесь приводим его к КАНОНИЧЕСКОМУ нижнему регистру (как у модели relation_matcher:
Inheritance→generalization, остальное в нижний регистр) и держим словари формулировок для
9 типов UML, на которых строятся вопросы.
"""

# 9 канонических типов связи (нижний регистр).
RELATIONS = (
    "generalization", "aggregation", "composition", "association",
    "dependency", "input", "output", "instance", "manifest",
)

# Приведение разнообразных меток к канону.
_ALIASES = {
    "inheritance": "generalization",
    "generalization": "generalization",
    "наследование": "generalization",
    "aggregation": "aggregation",
    "агрегация": "aggregation",
    "composition": "composition",
    "композиция": "composition",
    "association": "association",
    "ассоциация": "association",
    "dependency": "dependency",
    "зависимость": "dependency",
    "input": "input",
    "output": "output",
    "instance": "instance",
    "manifest": "manifest",
}

# Родительный падеж для шаблона «Каким отношением связаны A и B?» → «отношением <…>».
RELATION_GENITIVE = {
    "generalization": "наследования",
    "aggregation": "агрегации",
    "composition": "композиции",
    "association": "ассоциации",
    "dependency": "зависимости",
    "input": "входа",
    "output": "выхода",
    "instance": "экземпляра",
    "manifest": "манифестации",
}

# Множества для шаблоно-специфичных вопросов (на КАНОНИЧЕСКИХ метках).
INHERITANCE_LABELS = {"generalization"}
AGGREGATION_LABELS = {"aggregation", "composition"}


def normalize_relation(label: str) -> str:
    """Любую метку связи → канонический нижний регистр (Inheritance→generalization и т.п.)."""
    if not label:
        return ""
    return _ALIASES.get(label.strip().lower(), label.strip().lower())
