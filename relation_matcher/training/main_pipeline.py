# Нужно будет доработать, так как сейчас у нас грязные данные для обучения. Дубликаты, разные метки для 1 предложения. и предложения без связи.
# На данном этапе будет применен скрипт по очистке для этого.

import re
import numpy as np
from razdel import sentenize
from rank_bm25 import BM25Okapi
from tqdm import tqdm
import pymorphy2
import json
from collections import defaultdict

# ======================
# Настройки
# ======================

WINDOW_SIZE = 1
STEP = 1
TOP_K = 15
MAX_DISTANCE = 25
MIN_DISTANCE = 2
MIN_WORDS = 3

# ======================
# Инициализация
# ======================

morph = pymorphy2.MorphAnalyzer()

# ======================
# Очистка текста
# ======================

def clean_text(text):
    text = text.replace("\n", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()

# ======================
# Разбиение на предложения
# ======================

def split_sentences(text):
    return [s.text for s in sentenize(text)]

# ======================
# Sliding window
# ======================

def build_windows(sentences, window_size=3, step=1):
    windows = []
    for i in range(0, len(sentences) - window_size + 1, step):
        window = " ".join(sentences[i:i+window_size])
        windows.append(window)
    return windows

# ======================
# Нормализация (ВАЖНО ДЛЯ РУССКОГО)
# ======================

def normalize_word(word):
    return morph.parse(word)[0].normal_form

def normalize_text(text):
    return " ".join([normalize_word(w) for w in text.split()])

# ======================
# Проверка наличия понятий
# ======================

def contains_both(text, c1, c2):
    text_norm = normalize_text(text)
    c1_norm = normalize_word(c1)
    c2_norm = normalize_word(c2)

    return c1_norm in text_norm and c2_norm in text_norm

# ======================
# Проверка расстояния
# ======================

def close_enough(text, c1, c2, min_words=2, max_words=20):
    words = [normalize_word(w) for w in text.split()]

    c1_norm = normalize_word(c1)
    c2_norm = normalize_word(c2)

    idx1 = [i for i, w in enumerate(words) if w == c1_norm]
    idx2 = [i for i, w in enumerate(words) if w == c2_norm]

    for i in idx1:
        for j in idx2:
            dist = abs(i - j)

            if min_words <= dist <= max_words:
                return True

    return False

# ======================
# Построение BM25
# ======================

def build_bm25(windows):
    normalized_windows = [normalize_text(w) for w in windows]
    tokenized = [w.split() for w in normalized_windows]
    return BM25Okapi(tokenized), normalized_windows

# ======================
# Поиск
# ======================

def search(bm25, windows, c1, c2, top_k=10):
    query = normalize_text(f"{c1} {c2}").split()
    scores = bm25.get_scores(query)

    top_idx = np.argsort(scores)[-top_k:]
    results = [windows[i] for i in top_idx]

    return results

# ======================
# Проверка наличия смысловой связи (НОВОЕ)
# ======================

def has_relation_strict(text, c1, c2):
    triggers = [
        "является", "называется", "это", "представляет",
        "определяется", "называют", "считается",
        "входит", "состоит", "включает", "частный случай",
        "наследует свойства", "представляет", "обобщается",
        "часть", "принадлежит", "связан", "применяется", 
        "соответствует", "зависит", "вызывает", "влияет", 
        "использует", "требует", "обращается", "создаёт", "уточняет"
    ]

    text_lower = text.lower()
    c1 = c1.lower()
    c2 = c2.lower()

    # позиции сущностей
    if c1 not in text_lower or c2 not in text_lower:
        return False

    pos1 = text_lower.find(c1)
    pos2 = text_lower.find(c2)

    if pos1 > pos2:
        pos1, pos2 = pos2, pos1
        c1, c2 = c2, c1

    # текст между ними
    between = text_lower[pos1 + len(c1):pos2]

    # токены между
    tokens = re.findall(r"\w+", between)

    # 1. расстояние
    if len(tokens) > MAX_DISTANCE:
        return False

    # 2. триггер строго между
    if not any(t in between for t in triggers):
        return False

    # 3. фильтр перечислений
    if re.search(r",\s*\w+\s*и", between):
        return False

    return True

# ======================
# БОЛЕЕ МЯГКИЙ ФИЛЬТР
# ======================

def has_relation_soft(text, c1, c2):
    triggers = [
        "является", "называется", "это", "представляет",
        "определяется", "называют", "считается",
        "входит", "состоит", "включает", "частный случай",
        "наследует свойства", "представляет", "обобщается",
        "часть", "принадлежит", "связан", "применяется", 
        "соответствует", "зависит", "вызывает", "влияет", 
        "использует", "требует", "обращается", "создаёт", "уточняет"
    ]

    text_lower = text.lower()

    # 1. есть оба понятия
    if not contains_both(text, c1, c2):
        return False

    # 2. есть триггер ГДЕ УГОДНО
    if not any(t in text_lower for t in triggers):
        return False

    # 3. расстояние (но мягче)
    if not close_enough(text, c1, c2, max_words=20):
        return False

    return True

# ======================
# Маркеры, вместо сущностей
# ======================

def mark_entities(text, c1, c2):
    words = text.split()
    
    c1_norm = normalize_word(c1)
    c2_norm = normalize_word(c2)

    new_words = []

    for w in words:
        w_norm = normalize_word(w)

        if w_norm == c1_norm:
            new_words.append("[ENT1]")
        elif w_norm == c2_norm:
            new_words.append("[ENT2]")
        else:
            new_words.append(w)

    return " ".join(new_words)


# ======================
# Фильтрация
# ======================

def filter_results(results, c1, c2):
    filtered = []

    for r in results:
        if not contains_both(r, c1, c2):
            continue

        if not close_enough(r, c1, c2, MIN_DISTANCE, MAX_DISTANCE):
            continue

        #if not close_enough(r, c1, c2):
        #    continue

        if len(r.split()) < MIN_WORDS:
            continue
        
        #if not has_relation_soft(r, c1, c2):
        #    continue

        #if not has_relation_strict(r, c1, c2):
        #    continue

        filtered.append(r)

    return list(set(filtered))


# ======================
# Построение пар и предложений
# Построеение датасета с парой и куском текста, где эта пара встречается
# 1 версия (далее используется модифицированая версия, эта не используется) ***********************************************************************
# ======================

def build_pairs_sentence(text, concept_pairs):
    print("Очистка текста...")
    text = clean_text(text)

    print("Разбиение на предложения...")
    sentences = split_sentences(text)

    print("Создание окон...")
    windows = build_windows(sentences, WINDOW_SIZE, STEP)

    print(f"Всего окон: {len(windows)}")

    print("Строим BM25...")
    bm25, _ = build_bm25(windows)

    dataset = []

    print("Обработка пар понятий...")
    for c1, c2 in tqdm(concept_pairs):
        results = search(bm25, windows, c1, c2, TOP_K)
        results = filter_results(results, c1, c2)

        for r in results:
            dataset.append({
                "text": mark_entities(r, c1, c2),
                "concept1": c1,
                "concept2": c2
            })

    return dataset

# ======================
# Построение датасета
# Новая версия
# ======================

def build_dataset(text, ontology_dict):
    print("Очистка текста...")
    text = clean_text(text)

    print("Разбиение на предложения...")
    sentences = split_sentences(text)

    print("Создание окон...")
    windows = build_windows(sentences, WINDOW_SIZE, STEP)

    print(f"Всего окон: {len(windows)}")

    print("Строим BM25...")
    bm25, _ = build_bm25(windows)

    dataset = []

    print("Обработка пар понятий...")
    for (c1, c2), labels in tqdm(ontology_dict.items()):

        # нормализация формата (одна или несколько меток)
        if isinstance(labels, str):
            labels = [labels]

        results = search(bm25, windows, c1, c2, TOP_K)
        results = filter_results(results, c1, c2)

        for r in results:
            marked_text = mark_entities(r, c1, c2)

            for label in labels:
                dataset.append({
                    "concept1": c1,
                    "concept2": c2,
                    "text": marked_text,
                    "label": label
                })
    print(f"После фильтрации: {len(dataset)}") ###############
    return dataset


# ======================
# Очистка датасета
# ======================

def remove_duplicates(dataset):
    seen = set()
    unique_data = []

    for item in dataset:
        key = (
            item["concept1"],
            item["concept2"],
            item["text"],
            item["label"]
        )

        if key not in seen:
            seen.add(key)
            unique_data.append(item)

    return unique_data


def remove_conflicts(dataset):
    grouped = defaultdict(set)

    # собираем метки для одинаковых (concept1, concept2, text)
    for item in dataset:
        key = (item["concept1"], item["concept2"], item["text"])
        grouped[key].add(item["label"])

    clean_data = []

    for item in dataset:
        key = (item["concept1"], item["concept2"], item["text"])

        # оставляем только если нет конфликта (одна метка)
        if len(grouped[key]) == 1:
            clean_data.append(item)

    return clean_data


def clean_dataset(dataset):
    print("\nОчистка датасета...")

    before = len(dataset)

    dataset = remove_duplicates(dataset)
    after_dedup = len(dataset)

    dataset = remove_conflicts(dataset)
    after_conflicts = len(dataset)
    

    print(f"До очистки: {before}")
    print(f"После удаления дублей: {after_dedup}")
    print(f"После удаления конфликтов: {after_conflicts}")

    return dataset


# ======================
# Запуск
# ======================

if __name__ == "__main__":

    # 1. Читаем текст
    with open("data/text.txt", "r", encoding="utf-8") as f:
        text = f.read()
    
    # 2. СЛОВАРЬ
    set_theory_ontology = {
        ('семейство', 'множество'): 'generalization',
        ('элемент', 'множество'): ['generalization', 'aggregation'],
        ('бесконечное', 'множество'): 'generalization',
        ('счётное', 'бесконечное'): 'generalization',
        ('несчётное', 'бесконечное'): 'generalization',
        ('конечное', 'множество'): 'generalization',
        ('алфавит', 'конечное'): 'generalization',
        ('конечное', 'пустое'): 'dependency',
        ('алфавит', 'буква'): 'aggregation',
        ('слово', 'буква'): 'aggregation',
        ('слово', 'язык'): 'aggregation',
        ('слово', 'последовательность'): 'generalization',
        ('упорядоченность', 'последовательность'): 'generalization',
        ('мультимножество', 'множество'): 'generalization',
        ('мультимножество', 'последовательность'): 'generalization',
        ('подмножество', 'множество'): 'generalization',
        ('множество', 'булеан'): 'composition',
        ('булеан', 'покрытие'): 'generalization',
        ('разбиение', 'покрытие'): 'generalization',
        ('семейство', 'покрытие'): 'generalization',
        ('семейство', 'булеан'): 'generalization',
        ('бит', 'битовая шкала'): 'aggregation',
        ('односвязный список', 'упорядоченный список'): 'generalization',
        ('битовая шкала', 'множество'): 'dependency',
        ('односвязный список', 'множество'): 'dependency',
        ('элемент', 'упорядоченная пара'): ['generalization', 'aggregation'],
        ('бинарное отношение', 'множество'): 'generalization',
        ('бинарное отношение', 'отношение'): 'generalization',
        ('бинарное отношение', 'бинарное отношение на множестве'): 'generalization',
        ('тождественное отношение', 'бинарное отношение на множестве'): 'generalization',
        ('кортеж', 'упорядоченная пара'): 'generalization',
        ('кортеж', 'отношение'): 'aggregation',
        ('бинарное отношение', 'рефлексивное'): 'generalization',
        ('бинарное отношение', 'антирефлексивное'): 'generalization',
        ('бинарное отношение', 'симметричное'): 'generalization',
        ('бинарное отношение', 'антисимметричное'): 'generalization',
        ('бинарное отношение', 'транзитивное'): 'generalization',
        ('бинарное отношение', 'линейное'): 'generalization',
        ('инъективное', 'отношение'): 'generalization',
        ('тотальное', 'отношение'): 'generalization',
        ('сюръективное', 'отношение'): 'generalization',
        ('функциональное', 'отношение'): 'generalization',
        ('функциональное', 'функция'): 'association',
        ('изоморфизм', 'биекция'): 'generalization',
        ('изоморфизм', 'гомоморфизм'): 'generalization',
        ('гомоморфизм', 'множество'): 'association',
        ('функция', 'множество'): 'association',
        ('функция', 'монотонная'): 'generalization',
        ('монотонная', 'строго монотонно возрастающая'): 'generalization',
        ('монотонная', 'строго монотонно убывающая'): 'generalization',
        ('монотонная', 'монотонно убывающая'): 'generalization',
        ('монотонная', 'монотонно возрастающая'): 'generalization',
        ('непрерывная', 'монотонно возрастающая'): 'generalization',
        ('непрерывная', 'функция'): 'generalization',
        ('непрерывная', 'функция'): 'generalization',
        ('отношение порядка', 'множество'): 'generalization',
        ('элемент', 'минимальный'): 'generalization',
        ('наименьший', 'минимальный'): 'generalization',
        ('элемент', 'максимальный'): 'generalization',
        ('наибольший', 'максимальный'): 'generalization',
        ('вполне упорядоченное множество', 'множество'): 'generalization',
        ('вполне упорядоченное множество', 'минимальный'): 'dependency',
        ('элемент', 'супремум'): 'generalization',
        ('элемент', 'неподвижная точка'): 'generalization',
        ('элемент', 'инфимум'): 'generalization',
        ('характеристическая функция', 'функция'): 'generalization',
        ('характеристическая функция', 'классификатор'): 'generalization',
        ('фасетный', 'классификатор'): 'generalization',
        ('иерархический', 'классификатор'): 'generalization',
        ('характеристическая функция', 'неотрицательно целочисленная'): 'generalization',
        ('характеристическая функция', 'характеристическая функция мультимножества'): 'generalization',
        ('характеристическая функция', 'нечёткая'): 'generalization',
        ('характеристическая функция', 'бинарная'): 'generalization',
        ('характеристическая функция множества', 'бинарная'): 'generalization',
        ('характеристическая функция отношения', 'бинарная'): 'generalization',
        ('характеристическая функция отношения', 'предикат'): 'association',
    }
    # 3. Строим датасет
    dataset = build_dataset(text, set_theory_ontology)
    dataset = clean_dataset(dataset)

    # 4. Сохраняем
    with open("dataset_train_0.json", "w", encoding="utf-8") as f:
        json.dump(dataset, f, ensure_ascii=False, indent=2)

    print(f"\nГотово! Получено {len(dataset)} примеров.")