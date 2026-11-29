"""The models behind the library, loaded lazily (each is only loaded when first needed) and
shared: a text embedder, a SigLIP 2 image-text model, Florence-2 captions, Whisper speech
recognition, a cross-encoder reranker and RapidOCR. On a GPU the vision and speech models run
in float16."""
from __future__ import annotations

import threading
from typing import Any

import numpy as np

from atlas.library.config import LibraryConfig


class ModelHub:
    def __init__(self, cfg: LibraryConfig) -> None:
        import torch
        self.cfg, self.torch = cfg, torch
        self.device = ("cuda" if torch.cuda.is_available() else "cpu") if cfg.device == "auto" else cfg.device
        self.dtype = torch.float16 if self.device == "cuda" else torch.float32
        detail = cfg.caption_detail if cfg.caption_detail != "auto" else (
            "more_detailed" if self.device == "cuda" else "detailed")
        self.caption_task = {"detailed": "<DETAILED_CAPTION>", "more_detailed": "<MORE_DETAILED_CAPTION>"}[detail]
        self._lock = threading.RLock()                 # models are shared by the indexer, watcher and server
        self._text: Any = None
        self._vis: Any = None
        self._cap: Any = None
        self._asr: Any = None
        self._rerank: Any = None
        self._ocr: Any = None

    def _half(self, inputs: Any) -> Any:
        inputs = inputs.to(self.device)
        if "pixel_values" in inputs:
            inputs["pixel_values"] = inputs["pixel_values"].to(self.dtype)
        return inputs

    # ------------------------------------------------------------------ text space
    @property
    def text(self) -> Any:
        """The text embedding model, loaded on first use."""
        with self._lock:
            if self._text is None:
                from sentence_transformers import SentenceTransformer
                self._text = SentenceTransformer(self.cfg.text_model, device=self.device)
            return self._text

    @property
    def text_dim(self) -> int:
        """The length of the text model's vectors."""
        m = self.text
        get = getattr(m, "get_embedding_dimension", None) or m.get_sentence_embedding_dimension
        return int(get())

    def embed_text(self, texts: list[str], *, query: bool = False) -> np.ndarray:
        """Normalised text vectors; `query` adds the retrieval instruction bge models expect for searches."""
        if query and "bge" in self.cfg.text_model.lower():   # bge's retrieval instruction for queries
            texts = ["Represent this sentence for searching relevant passages: " + t for t in texts]
        with self._lock:
            vecs = self.text.encode(texts, normalize_embeddings=True, batch_size=64, show_progress_bar=False)
        return np.asarray(vecs, dtype=np.float32).reshape(len(texts), -1)

    # ------------------------------------------------------------------ image space
    def _vision(self) -> tuple[Any, Any]:
        with self._lock:
            if self._vis is None:
                from transformers import AutoModel, AutoProcessor
                model: Any = AutoModel.from_pretrained(self.cfg.image_model, dtype=self.dtype)
                self._vis = (model.to(self.device).eval(), AutoProcessor.from_pretrained(self.cfg.image_model))
            return self._vis

    @property
    def image_dim(self) -> int:
        """The length of the image model's vectors."""
        model, _ = self._vision()
        return int(model.config.vision_config.hidden_size)

    @staticmethod
    def _features(out: Any) -> Any:
        return out if hasattr(out, "norm") else out.pooler_output   # transformers versions differ

    def embed_images(self, images: list[Any], batch: int = 32) -> np.ndarray:
        """Normalised image vectors (SigLIP 2), in batches."""
        model, proc = self._vision()
        out = []
        for i in range(0, len(images), batch):
            inp = self._half(proc(images=[im.convert("RGB") for im in images[i:i + batch]], return_tensors="pt"))
            with self._lock, self.torch.no_grad():
                v = self._features(model.get_image_features(**inp)).float()
            out.append((v / v.norm(dim=-1, keepdim=True)).cpu().numpy())
        return np.concatenate(out).astype(np.float32) if out else np.zeros((0, self.image_dim), np.float32)

    def embed_image_queries(self, texts: list[str]) -> np.ndarray:
        """Vectors for texts in the image space, to find pictures by description."""
        model, proc = self._vision()
        inp = proc(text=texts, padding="max_length", max_length=64, return_tensors="pt").to(self.device)
        with self._lock, self.torch.no_grad():
            v = self._features(model.get_text_features(**inp)).float()
        return (v / v.norm(dim=-1, keepdim=True)).cpu().numpy().astype(np.float32)

    def match_prob(self, cos: np.ndarray) -> np.ndarray:
        """SigLIP is trained with a sigmoid loss: p(text matches image) = sigmoid(scale * cos + bias)."""
        model, _ = self._vision()
        scale, bias = float(model.logit_scale.detach().float().exp()), float(model.logit_bias.detach().float())
        return 1 / (1 + np.exp(-(scale * cos + bias)))

    # ------------------------------------------------------------------ captions
    def caption(self, image: Any, *, fast: bool = False) -> str:
        """Photos get the configured detail; `fast` (figures inside documents) uses the quick settings."""
        with self._lock:
            if self._cap is None:
                from transformers import AutoProcessor, Florence2ForConditionalGeneration
                model: Any = Florence2ForConditionalGeneration.from_pretrained(self.cfg.caption_model, dtype=self.dtype)
                self._cap = (model.to(self.device).eval(), AutoProcessor.from_pretrained(self.cfg.caption_model))
            model, proc = self._cap
            task = "<DETAILED_CAPTION>" if fast else self.caption_task
            inp = self._half(proc(text=task, images=image.convert("RGB"), return_tensors="pt"))
            with self.torch.no_grad():
                ids = model.generate(**inp, max_new_tokens=160 if "MORE" in task else 80,
                                     num_beams=3 if self.device == "cuda" and not fast else 1, do_sample=False)
            return str(proc.batch_decode(ids, skip_special_tokens=True)[0]).strip()

    # ------------------------------------------------------------------ speech
    def transcribe(self, audio: np.ndarray, sr: int = 16000) -> list[dict[str, Any]]:
        """Whisper with timestamps: [{start, end, text}] in seconds."""
        with self._lock:
            if self._asr is None:
                from transformers import pipeline
                self._asr = pipeline("automatic-speech-recognition", model=self.cfg.asr_model, dtype=self.dtype,
                                     device=self.device)
            # Whisper's own sequential long-form decoding (more accurate than the pipeline's chunking)
            out = self._asr({"raw": audio, "sampling_rate": sr}, return_timestamps=True,
                            generate_kwargs={"task": "transcribe", "condition_on_prev_tokens": False})
        segs = []
        for c in out.get("chunks") or [{"timestamp": (0.0, len(audio) / sr), "text": out.get("text", "")}]:
            start, end = c["timestamp"]
            text = str(c["text"]).strip()
            if text:
                segs.append({"start": float(start or 0.0), "end": float(end if end is not None else len(audio) / sr),
                             "text": text})
        return segs

    # ------------------------------------------------------------------ reranker
    def rerank(self, query: str, docs: list[str]) -> np.ndarray:
        """A relevance score for each document against the query (cross-encoder)."""
        if not docs:
            return np.zeros(0, np.float32)
        with self._lock:
            if self._rerank is None:
                from sentence_transformers import CrossEncoder
                self._rerank = CrossEncoder(self.cfg.rerank_model, device=self.device)
            scores = self._rerank.predict([(query, d) for d in docs], show_progress_bar=False)
        return np.asarray(scores, dtype=np.float32)

    # ------------------------------------------------------------------ OCR
    @property
    def ocr(self) -> Any:
        """The OCR engine, loaded on first use."""
        with self._lock:
            if self._ocr is None:
                from rapidocr_onnxruntime import RapidOCR
                self._ocr = RapidOCR()
            return self._ocr

    def read_text(self, image: Any, offset: tuple[int, int] = (0, 0)) -> list[dict[str, Any]]:
        """The text in an image: each line with its box, shifted by `offset`, run-together words re-split."""
        from atlas.library.layout import respace
        dx, dy = offset
        with self._lock:
            res, _ = self.ocr(np.asarray(image.convert("RGB")))
        return [{"text": respace(t), "raw": t, "box": [[round(x + dx), round(y + dy)] for x, y in box],
                 "conf": round(float(c), 2)} for box, t, c in (res or [])]

    def text_boxes(self, image: Any, max_side: int = 960) -> tuple[float, int]:
        """Detection only (no reading): share of the image covered by text, and how many boxes."""
        small = image.convert("RGB")
        small.thumbnail((max_side, max_side))
        with self._lock:
            boxes, _ = self.ocr(np.asarray(small), use_rec=False)
        if not boxes:
            return 0.0, 0
        area = sum(_poly_area(b) for b in boxes)
        return area / (small.width * small.height), len(boxes)


def _poly_area(pts: list[list[float]]) -> float:
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return abs(sum(xs[i] * ys[i - 1] - xs[i - 1] * ys[i] for i in range(len(pts)))) / 2
