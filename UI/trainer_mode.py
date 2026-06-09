"""trainer_mode.py — тонкий тренажёр поверх Qdrant.

Вопросы приходят из коллекции `questions` (см. ../load_questions_qdrant.py). Проверка ответа:

  closed (тест с вариантами) → точное совпадение выбранного варианта с правильным.
  open   (свободный ответ)    → ГИБРИД косинус + NLI:
      • косинус e5 (ответ `query:` · эталон `passage:`) — тематический гейт «вообще про это ли»;
      • RU-NLI двунаправленно: mean_ent = avg(ent(эталон→ответ), ent(ответ→эталон)),
        max_con = max(contra обоих направлений), nli_score = mean_ent − max_con — смысловая
        правильность (ловит ПРОТИВОПОЛОЖНЫЙ смысл через высокий contradiction).
      Верно ⇔ cos ≥ COS_GATE И nli_score ≥ NLI_THRESHOLD.

На размеченном наборе (UI/eval) NLI поднял F1 0.72→0.92; косинусный гейт не меняет метрики (NLI уже
ловит и отрицание, и офтоп), но служит дешёвой страховкой от краевых случаев и даёт UI «тематическую
близость». Гейт держим низким (0.80), чтобы не резать верные ответы с непохожей формулировкой.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np
import torch


@dataclass
class Question:
    question_id: str          # f"{point_id}#{i}"
    point_id: str
    kind: str                 # "closed" | "open"
    question: str
    question_type: str
    concept_a: str
    concept_b: str
    relation: str
    reference_chunk: str
    options: List[str] = field(default_factory=list)   # closed
    correct: Optional[str] = None                       # closed (клиенту не отдаём)
    reference_answer: str = ""                           # open  (клиенту не отдаём)

    def public(self) -> dict:
        return {
            "question_id":   self.question_id,
            "kind":          self.kind,
            "question":      self.question,
            "question_type": self.question_type,
            "options":       self.options,
            "concept_a":     self.concept_a,
            "concept_b":     self.concept_b,
            "relation":      self.relation,
        }


class Trainer:
    def __init__(
        self,
        nli_model,
        nli_tokenizer,
        embed_model,
        nli_threshold: float = 0.6,
        cos_gate: float = 0.80,
        max_length: int = 256,
    ) -> None:
        self.nli = nli_model
        self.tok = nli_tokenizer
        self.embed = embed_model
        self.nli_threshold = nli_threshold
        self.cos_gate = cos_gate
        self.max_length = max_length
        lab = {v.lower(): k for k, v in nli_model.config.id2label.items()}
        self.i_ent = lab.get("entailment", 0)
        self.i_con = lab.get("contradiction", 1)

    # ── косинус ответа и эталона (e5: query/passage), оба нормированы ──────────
    def _cosine(self, reference: str, answer: str) -> float:
        v = self.embed.encode(["passage: " + reference, "query: " + answer],
                              normalize_embeddings=True)
        return float(np.dot(np.asarray(v[0], dtype="float32"), np.asarray(v[1], dtype="float32")))

    # ── NLI: P(entailment), P(contradiction) для (premise ⊨ hypothesis) ───────
    def _nli(self, premise: str, hypothesis: str) -> tuple[float, float]:
        with torch.no_grad():
            x = self.tok(premise, hypothesis, return_tensors="pt",
                         truncation=True, max_length=self.max_length)
            p = torch.softmax(self.nli(**x).logits, dim=-1)[0]
        return float(p[self.i_ent]), float(p[self.i_con])

    def check_answer(
        self,
        question: Question,
        *,
        user_answer: Optional[str] = None,
        selected: Optional[str] = None,
    ) -> dict:
        if question.kind == "closed":
            chosen = (selected or "").strip()
            ok = bool(chosen) and chosen == (question.correct or "").strip()
            return {"is_correct": ok, "score": 1.0 if ok else 0.0}

        # open — гибрид: косинусный гейт + NLI
        ans = (user_answer or "").strip()
        ref = (question.reference_chunk or "").strip()
        if len(ans) < 2 or not ref:
            return {"is_correct": False, "score": 0.0, "entailment": 0.0,
                    "contradiction": 0.0, "cosine": 0.0}

        cos = self._cosine(ref, ans)
        ent_f, con_f = self._nli(ref, ans)
        ent_b, con_b = self._nli(ans, ref)
        mean_ent = (ent_f + ent_b) / 2.0
        max_con = max(con_f, con_b)
        nli_score = mean_ent - max_con

        on_topic = cos >= self.cos_gate          # тематический гейт
        entailed = nli_score >= self.nli_threshold  # смысловая правильность
        ok = bool(on_topic and entailed)
        return {
            "is_correct": ok,
            "score": round(nli_score, 3),
            "entailment": round(mean_ent, 3),
            "contradiction": round(max_con, 3),
            "cosine": round(cos, 3),
            "on_topic": on_topic,
        }
