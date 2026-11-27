"""Local model adapters: Ollama over loopback HTTP (§58) and llama.cpp in-process (§59).

Neither is a dependency of the core: Ollama is reached with the standard library on
127.0.0.1 only; ``llama_cpp`` is imported lazily from the optional ``[llm]`` extra. Both ask
the model for JSON constrained by the closed schema (Ollama ``format`` / llama.cpp
``response_format``); the caller still validates the text, because constrained decoding is
an aid, not a guarantee.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from insightflow.models.base import (
    Gate,
    Generation,
    ModelError,
    Resident,
    require_loopback,
    verify_sha256,
)


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str, model: str, *, max_waiting: int = 4) -> None:
        self.base_url = require_loopback(base_url).rstrip("/")
        self.model = model
        self.gate = Gate(max_waiting)

    def generate_json(
        self, prompt: str, schema: dict[str, Any], *, max_tokens: int, timeout_s: float
    ) -> Generation:
        body = json.dumps(
            {
                "model": self.model,
                "prompt": prompt,
                "format": schema,
                "stream": False,
                "options": {"num_predict": max_tokens, "temperature": 0},
            }
        ).encode()
        req = urllib.request.Request(  # noqa: S310 - base_url is checked to be loopback http
            f"{self.base_url}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        t0 = time.monotonic()
        try:
            with (
                self.gate.slot(timeout_s),
                urllib.request.urlopen(req, timeout=timeout_s) as resp,  # noqa: S310 - loopback only
            ):
                payload = json.loads(resp.read(2_000_000))
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise ModelError(
                f"local model server did not answer: {type(exc).__name__}",
                code="IF-MODEL-UNAVAILABLE",
            ) from None
        text = payload.get("response")
        if not isinstance(text, str):
            raise ModelError("model server returned no text", code="IF-MODEL-OUTPUT")
        tokens = int(payload.get("eval_count") or 0) + int(payload.get("prompt_eval_count") or 0)
        return Generation(text, tokens, self.name, self.model, (time.monotonic() - t0) * 1000)


class LlamaCppProvider:
    name = "llamacpp"

    def __init__(
        self,
        model_path: Path,
        sha256: str | None,
        *,
        idle_unload_s: float,
        n_ctx: int = 4096,
        max_waiting: int = 4,
    ) -> None:
        self.path = model_path
        self.sha256 = sha256
        self.n_ctx = n_ctx
        self.resident = Resident(idle_unload_s)
        self.gate = Gate(max_waiting)  # a llama.cpp model object is not thread-safe

    def _load(self) -> Any:
        if not self.path.is_file():
            raise ModelError(f"model file {self.path} not found", code="IF-MODEL-UNAVAILABLE")
        verify_sha256(self.path, self.sha256)  # SEC2-11 before any load
        try:
            from llama_cpp import Llama  # type: ignore[import-not-found]
        except ImportError:
            raise ModelError(
                "llama.cpp needs the [llm] extra (llama-cpp-python)", code="IF-MODEL-UNAVAILABLE"
            ) from None
        return Llama(model_path=str(self.path), n_ctx=self.n_ctx, verbose=False)

    def generate_json(
        self, prompt: str, schema: dict[str, Any], *, max_tokens: int, timeout_s: float
    ) -> Generation:
        t0 = time.monotonic()
        with self.gate.slot(timeout_s):
            llm = self.resident.get(self._load)
            out = llm.create_chat_completion(
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                temperature=0,
                response_format={"type": "json_object", "schema": schema},
            )
        text = out["choices"][0]["message"]["content"]
        usage = out.get("usage") or {}
        return Generation(
            str(text),
            int(usage.get("total_tokens") or 0),
            self.name,
            self.path.name,
            (time.monotonic() - t0) * 1000,
        )
