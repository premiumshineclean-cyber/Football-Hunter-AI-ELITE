"""Optional external LLM providers with fallback, budget, cache and usage tracking.

Only a short statistical text built from public match data is ever sent, and only when the
user explicitly opts in. Betting-ticket images and user data are never sent. OpenRouter is
restricted to models whose id ends in ':free' so a paid model can never be used silently.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import date

import httpx

log = logging.getLogger("football_hunter.ai")
SYSTEM_PROMPT = ("أنت مساعد يشرح تقارير إحصائية لكرة القدم بالعربية. لا تضف أرقاماً غير موجودة في النص، "
                 "ولا تضمن أي نتيجة، وأشر إلى حدود البيانات.")


class AIError(Exception):
    pass


@dataclass
class Usage:
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    failures: int = 0
    estimated_cost_usd: float = 0.0  # free tiers only: always 0.0


@dataclass
class AIProvider:
    name: str
    key: str
    model: str
    url: str
    gemini: bool = False
    timeout: float = 25.0

    @property
    def configured(self) -> bool:
        return bool(self.key.strip())

    async def complete(self, prompt: str) -> tuple[str, int, int]:
        key = self.key.strip()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as c:
                if self.gemini:
                    r = await c.post(f"{self.url}/models/{self.model}:generateContent",
                                     headers={"x-goog-api-key": key},
                                     json={"systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                                           "contents": [{"parts": [{"text": prompt}]}]})
                else:
                    r = await c.post(f"{self.url}/chat/completions", headers={"Authorization": f"Bearer {key}"},
                                     json={"model": self.model, "temperature": 0.2, "max_tokens": 700,
                                           "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                                                        {"role": "user", "content": prompt}]})
            if r.status_code in (401, 403):
                raise AIError("المفتاح غير صالح")
            if r.status_code == 429:
                raise AIError("تجاوز الحد المجاني")
            if r.status_code >= 400:
                raise AIError(f"خطأ من المزوّد ({r.status_code})")
            data = r.json()
            if self.gemini:
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                u = data.get("usageMetadata", {})
                return text, u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0)
            u = data.get("usage", {})
            return data["choices"][0]["message"]["content"], u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
        except AIError:
            raise
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
            raise AIError("المزوّد غير متاح أو أعاد رداً غير صالح") from exc


def build_providers(settings) -> list[AIProvider]:
    model = settings.openrouter_model
    providers = [
        AIProvider("Gemini", settings.gemini_api_key, settings.gemini_model,
                   "https://generativelanguage.googleapis.com/v1beta", gemini=True),
        AIProvider("Groq", settings.groq_api_key, settings.groq_model, "https://api.groq.com/openai/v1"),
        AIProvider("Cerebras", settings.cerebras_api_key, settings.cerebras_model, "https://api.cerebras.ai/v1"),
    ]
    providers += [
        AIProvider("Mistral", settings.mistral_api_key, settings.mistral_model, "https://api.mistral.ai/v1"),
        AIProvider("GitHub Models", settings.github_models_token, settings.github_models_model,
                   "https://models.github.ai/inference"),
        AIProvider("SambaNova", settings.sambanova_api_key, settings.sambanova_model, "https://api.sambanova.ai/v1"),
        AIProvider("NVIDIA NIM", settings.nvidia_api_key, settings.nvidia_model, "https://integrate.api.nvidia.com/v1"),
        AIProvider("Hugging Face", settings.huggingface_api_key, settings.huggingface_model,
                   "https://router.huggingface.co/v1"),
    ]
    if model.endswith(":free"):
        providers.append(AIProvider("OpenRouter", settings.openrouter_api_key, model, "https://openrouter.ai/api/v1"))
    else:
        log.warning("OpenRouter disabled: only ':free' models are allowed")
    return providers


@dataclass
class AIRouter:
    providers: list[AIProvider]
    daily_budget: int = 50
    usage: dict[str, Usage] = field(default_factory=dict)
    cache: dict[str, tuple[str, list[str]]] = field(default_factory=dict)
    _day: date | None = None
    _used_today: int = 0

    def configured(self) -> list[str]:
        return [p.name for p in self.providers if p.configured]

    def _budget_left(self, today: date) -> bool:
        if self._day != today:
            self._day, self._used_today = today, 0
        return self._used_today < self.daily_budget

    async def explain(self, text: str, today: date | None = None) -> dict:
        """Returns {text, providers, cached, errors}. text is None when no external AI answered."""
        today = today or date.today()
        key = hashlib.sha256(f"{today}|{text}".encode()).hexdigest()
        if key in self.cache:
            answer, who = self.cache[key]
            return {"text": answer, "providers": who, "cached": True, "errors": []}
        errors = []
        for p in self.providers:
            if not p.configured:
                continue
            if not self._budget_left(today):
                errors.append("تم بلوغ الميزانية اليومية للطلبات")
                break
            self._used_today += 1
            u = self.usage.setdefault(p.name, Usage())
            try:
                answer, pt, ct = await p.complete(text)
            except AIError as exc:
                u.failures += 1
                errors.append(f"{p.name}: {exc}")
                continue
            u.requests += 1
            u.prompt_tokens += pt
            u.completion_tokens += ct
            self.cache[key] = (answer, [p.name])
            return {"text": answer, "providers": [p.name], "cached": False, "errors": errors}
        return {"text": None, "providers": [], "cached": False, "errors": errors}
