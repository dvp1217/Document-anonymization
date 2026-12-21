# -*- coding: utf-8 -*-
"""Локальный ИИ-движок обезличивания (v1.1.1).

100% локально, без интернета. Три уровня, каждый следующий — необязательный:
  1. Правила + словари (detector.py) — работает всегда.
  2. Дополнительные детекторы с контрольными суммами (extra_detectors.py) — всегда.
  3. Нейросетевой NER (ONNX) — включается сам, если рядом лежит модель:

       models/ner/model.onnx
       models/ner/tokenizer.json
       models/ner/config.json      (с полем id2label)

     и установлены onnxruntime + tokenizers. Если чего-то нет — движок молча
     работает на уровнях 1–2 (ничего настраивать не нужно).
     Отключить принудительно: переменная окружения DOCANON_NER=0.
"""
import json
import os

from .detector import Entity, detect_entities, summarize

try:
    from .extra_detectors import detect_extra
except Exception:  # pragma: no cover
    detect_extra = None

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
_MODEL_CANDIDATES = [
    os.path.join(_ROOT, "models", "ner", "model.onnx"),
    os.path.join(_ROOT, "models", "ner.onnx"),
    os.path.join(_ROOT, "models", "model.onnx"),
]

# MISC намеренно не используется: в чертежах и таблицах он даёт много шума.
LABEL_MAP = {
    "PER": "fio", "PERSON": "fio", "FIO": "fio",
    "ORG": "org", "ORGANIZATION": "org",
    "LOC": "city", "GPE": "city", "CITY": "city",
    "STREET": "street", "ADDRESS": "street",
}

NER_MIN_CONFIDENCE = 0.85
_WINDOW = 400   # токенов в окне
_OVERLAP = 32   # перекрытие окон


class _OnnxNer:
    """Токен-классификатор (BIO) на onnxruntime + tokenizers."""

    def __init__(self, model_path):
        import onnxruntime as ort  # type: ignore
        from tokenizers import Tokenizer  # type: ignore

        base = os.path.dirname(model_path)
        self.tok = Tokenizer.from_file(os.path.join(base, "tokenizer.json"))
        try:
            self.tok.no_truncation()
            self.tok.no_padding()
        except Exception:
            pass
        with open(os.path.join(base, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        self.id2label = {int(k): v for k, v in cfg["id2label"].items()}
        self.sess = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.sess.get_inputs()}
        self.cls_id, self.sep_id = self._special_ids()

    def _special_ids(self):
        for a, b in (("[CLS]", "[SEP]"), ("<s>", "</s>")):
            ca, cb = self.tok.token_to_id(a), self.tok.token_to_id(b)
            if ca is not None and cb is not None:
                return ca, cb
        return None, None

    def _run(self, ids):
        import numpy as np  # type: ignore

        if self.cls_id is not None:
            ids = [self.cls_id] + ids + [self.sep_id]
        arr = np.array([ids], dtype=np.int64)
        feed = {"input_ids": arr}
        if "attention_mask" in self.input_names:
            feed["attention_mask"] = np.ones_like(arr)
        if "token_type_ids" in self.input_names:
            feed["token_type_ids"] = np.zeros_like(arr)
        logits = self.sess.run(None, feed)[0][0]
        logits = logits - logits.max(axis=-1, keepdims=True)
        probs = np.exp(logits)
        probs /= probs.sum(axis=-1, keepdims=True)
        if self.cls_id is not None:
            probs = probs[1:-1]
        return probs

    def predict(self, text, enabled_types=None):
        enc = self.tok.encode(text, add_special_tokens=False)
        ids, offsets = enc.ids, enc.offsets
        n = len(ids)
        if n == 0:
            return []
        best = [None] * n  # (label, confidence)
        step = _WINDOW - _OVERLAP
        for start in range(0, n, step):
            chunk = ids[start:start + _WINDOW]
            probs = self._run(chunk)
            for i in range(len(chunk)):
                k = int(probs[i].argmax())
                conf = float(probs[i][k])
                cur = best[start + i]
                if cur is None or conf > cur[1]:
                    best[start + i] = (self.id2label.get(k, "O"), conf)
            if start + _WINDOW >= n:
                break

        # Склейка BIO-меток в сущности
        result, cur = [], None
        for i, item in enumerate(best):
            label, conf = item if item else ("O", 0.0)
            tag, typ = "O", None
            if label != "O":
                if "-" in label:
                    tag, typ = label.split("-", 1)
                else:
                    tag, typ = "I", label
            if typ is None:
                if cur:
                    result.append(cur)
                    cur = None
                continue
            s, e = offsets[i]
            if cur and cur["typ"] == typ and tag != "B":
                cur["end"] = e
                cur["confs"].append(conf)
            else:
                if cur:
                    result.append(cur)
                cur = {"typ": typ, "start": s, "end": e, "confs": [conf]}
        if cur:
            result.append(cur)

        entities = []
        for r in result:
            etype = LABEL_MAP.get(r["typ"].upper())
            if not etype or (enabled_types is not None and etype not in enabled_types):
                continue
            s, e = r["start"], r["end"]
            while s < e and text[s].isspace():
                s += 1
            raw = text[s:e]
            conf = sum(r["confs"]) / len(r["confs"])
            if len(raw.strip()) < 3 or conf < NER_MIN_CONFIDENCE:
                continue
            entities.append(Entity(raw, etype, s, e, round(conf, 3)))
        return entities


def _covered(ent, others, ratio=0.5):
    """Доля сущности ent, уже перекрытая сущностями others."""
    length = max(1, ent.end - ent.start)
    covered = 0
    for o in others:
        lo, hi = max(ent.start, o.start), min(ent.end, o.end)
        if hi > lo:
            covered += hi - lo
    return covered / length >= ratio


class LocalAIEngine:
    """Правила + дополнительные детекторы + (опционально) ONNX NER."""

    def __init__(self, model_path=None):
        self.model_path = model_path
        self.ner = None
        self.mode = "rules"  # rules | onnx
        self.ner_error = None
        if os.environ.get("DOCANON_NER", "1") != "0":
            self._try_load_onnx(model_path)

    def _try_load_onnx(self, model_path):
        candidates = [model_path] if model_path else _MODEL_CANDIDATES
        for cand in candidates:
            if not cand:
                continue
            cand = os.path.normpath(cand)
            if not os.path.exists(cand):
                continue
            try:
                self.ner = _OnnxNer(cand)
                self.model_path = cand
                self.mode = "onnx"
                return
            except Exception as exc:  # нет onnxruntime/tokenizers, битая модель и т.д.
                self.ner = None
                self.mode = "rules"
                self.ner_error = str(exc)

    def is_available(self):
        return True

    def info(self):
        if self.mode == "onnx":
            return f"Правила + проверка реквизитов + ONNX NER: {self.model_path}"
        return "Правила + словари + проверка контрольных сумм (офлайн)"

    def detect(self, text: str, enabled_types=None):
        """Список Entity. Базовые правила не меняются; новые находки добавляются,
        только если они ещё не покрыты найденным (>=50% длины)."""
        entities = list(detect_entities(text, enabled_types))

        if detect_extra is not None:
            try:
                for e in detect_extra(text, enabled_types):
                    if not _covered(e, entities):
                        entities.append(e)
            except Exception:
                pass

        if self.ner is not None:
            try:
                for e in self.ner.predict(text, enabled_types):
                    if not _covered(e, entities):
                        entities.append(e)
            except Exception as exc:
                self.ner_error = str(exc)

        entities.sort(key=lambda e: (e.start, e.end))
        return entities

    def analyze(self, text: str, enabled_types=None):
        entities = self.detect(text, enabled_types)
        return {
            "entities": [e.to_dict() for e in entities],
            "summary": summarize(entities),
            "mode": self.mode,
            "model": self.info(),
        }
