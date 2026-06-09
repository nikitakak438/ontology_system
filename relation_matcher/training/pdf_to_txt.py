import fitz  # pymupdf
import re
from razdel import sentenize

# ======================
# Чтение PDF
# ======================

def extract_text_from_pdf(pdf_path):
    doc = fitz.open(pdf_path)
    text = ""
    for page in doc:
        text += page.get_text()
    return text

# ======================
# Очистка текста
# ======================

def clean_text(text):
    # 1. Убираем переносы строк
    text = text.replace("\n", " ")

    # 2. Склеиваем переносы слов (по- рядка → порядка)
    text = re.sub(r"(\w+)-\s+(\w+)", r"\1\2", text)

    # 3. Удаляем номера страниц типа "1 / 312"
    text = re.sub(r"\b\d+\s*/\s*\d+\b", " ", text)

    # 4. Удаляем конструкции с = (формулы)
    text = re.sub(r"[A-Za-zА-Яа-я0-9]+\s*=\s*[^,.]+", " ", text)

    # 5. Удаляем |α| и подобные
    text = re.sub(r"\|[^|]+\|", " ", text)

    # 6. Удаляем {a1, ..., an}
    text = re.sub(r"\{[^}]+\}", " ", text)

    # 7. Удаляем многоточия
    text = re.sub(r"\.\s*\.\s*\.", " ", text)

    # 8. Удаляем спецсимволы
    text = re.sub(r"[¬⩽⇒=:+*/^]", " ", text)

    # 9. Удаляем структуры оглавления (числовые пункты)
    text = re.sub(r"\b\d+(\.\d+)+\b", " ", text)

    # 10. Удаляем одиночные числа
    text = re.sub(r"\b\d+\b", " ", text)

    # 11. Убираем лишние пробелы
    text = re.sub(r"\s+", " ", text)

    #12 убираем повторяющиеся точки
    text = re.sub(r"\.\s*\.", ".", text)

    #13 убираем множественные точки (.... → .)
    text = re.sub(r"\.{2,}", ".", text)

    #14 убираем пробел перед точкой
    text = re.sub(r"\s+\.", ".", text)

    #15 убираем двойные пробелы после точки
    text = re.sub(r"\.\s+", ". ", text)

    return text.strip()

# ======================
# Фильтрация предложений
# ======================

def filter_sentences(sentences):
    good = []

    for s in sentences:
        words = s.split()

        # слишком короткие
        if len(words) < 4:
            continue

        # слишком много цифр
        digits = sum(c.isdigit() for c in s)
        if digits > len(s) * 0.2:
            continue

        good.append(s)

    return good

# ======================
# Удаление оглавления
# ======================

def remove_toc_sentences(sentences):
    cleaned = []

    for s in sentences:
        if len(s.split()) < 6:
            continue

        if s.count(".") > 2:
            continue

        cleaned.append(s)

    return cleaned

# ======================
# Удаление формульных предложений
# ======================

def remove_formula_sentences(sentences):
    cleaned = []

    for s in sentences:
        bad_chars = sum(c in "=|{}¬⩽⇒:+*/^" for c in s)

        if bad_chars > 2:
            continue

        cleaned.append(s)

    return cleaned

# ======================
# Удаление мусора (код, OCR)
# ======================

def is_code_like(text):
    keywords = ["for", "if", "return", "func", "end", "while"]
    count = sum(word in text.lower() for word in keywords)
    return count >= 2


def is_broken_text(text):
    words = text.split()

    if len(words) == 0:
        return True

    short_words = sum(len(w) <= 2 for w in words)
    return short_words / len(words) > 0.4


def is_too_much_latin(text):
    latin = sum(c.isascii() and c.isalpha() for c in text)
    total = sum(c.isalpha() for c in text)

    if total == 0:
        return True

    return latin / total > 0.5


def remove_bad_sentences(sentences):
    cleaned = []

    for s in sentences:
        if is_code_like(s):
            continue

        if is_broken_text(s):
            continue

        if is_too_much_latin(s):
            continue

        cleaned.append(s)

    return cleaned

# ======================
# Основной pipeline
# ======================

def process_pdf(pdf_path):
    print("Читаем PDF...")
    text = extract_text_from_pdf(pdf_path)

    print("Очищаем текст...")
    text = clean_text(text)

    print("Разбиваем на предложения...")
    sentences = [s.text for s in sentenize(text)]

    print("Фильтруем...")
    sentences = filter_sentences(sentences)
    sentences = remove_toc_sentences(sentences)
    sentences = remove_formula_sentences(sentences)
    sentences = remove_bad_sentences(sentences)

    print(f"Осталось предложений: {len(sentences)}")

    return "\n".join(sentences)

# ======================
# Запуск
# ======================

if __name__ == "__main__":
    input_pdf = "data/raw.pdf"
    output_txt = "data/text.txt"

    clean_result = process_pdf(input_pdf)

    with open(output_txt, "w", encoding="utf-8") as f:
        f.write(clean_result)

    print("Готово! Сохранено в", output_txt)
