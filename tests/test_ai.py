import asyncio
from types import SimpleNamespace

from football_hunter.ai import router as R


def run(c):
    return asyncio.run(c)


class Fake(R.AIProvider):
    def __init__(self, name, key="k", fail=False):
        super().__init__(name, key, "m", "http://x")
        self.fail, self.calls = fail, 0

    async def complete(self, prompt):
        self.calls += 1
        if self.fail:
            raise R.AIError("تجاوز الحد المجاني")
        return f"رد {self.name}", 10, 5


def test_no_keys_means_no_external_ai():
    r = R.AIRouter([Fake("A", key=""), Fake("B", key=" ")])
    out = run(r.explain("x"))
    assert out["text"] is None and out["providers"] == [] and r.configured() == []


def test_fallback_reports_actual_provider_and_tracks_usage():
    a, b = Fake("A", fail=True), Fake("B")
    r = R.AIRouter([a, b])
    out = run(r.explain("x"))
    assert out["providers"] == ["B"] and out["errors"] == ["A: تجاوز الحد المجاني"]
    assert r.usage["A"].failures == 1 and r.usage["B"].prompt_tokens == 10 and r.usage["B"].estimated_cost_usd == 0


def test_cache_avoids_second_call_and_budget_is_enforced():
    b = Fake("B")
    r = R.AIRouter([b], daily_budget=1)
    assert run(r.explain("x"))["cached"] is False
    assert run(r.explain("x"))["cached"] is True and b.calls == 1
    out = run(r.explain("y"))
    assert out["text"] is None and "الميزانية" in out["errors"][0]


def test_all_providers_failing_returns_none_for_local_fallback():
    r = R.AIRouter([Fake("A", fail=True), Fake("B", fail=True)])
    assert run(r.explain("x"))["text"] is None


def test_paid_openrouter_model_is_never_enabled():
    s = SimpleNamespace(mistral_api_key="", github_models_token="", sambanova_api_key="", nvidia_api_key="", huggingface_api_key="", mistral_model="m", github_models_model="g", sambanova_model="s", nvidia_model="n", huggingface_model="h", gemini_api_key="", groq_api_key="", cerebras_api_key="", openrouter_api_key="k",
                        gemini_model="g", groq_model="q", cerebras_model="c", openrouter_model="openai/gpt-4o")
    assert "OpenRouter" not in [p.name for p in R.build_providers(s)]
    s.openrouter_model = "meta/x:free"
    assert "OpenRouter" in [p.name for p in R.build_providers(s)]


def test_all_free_providers_registered_and_unconfigured_by_default():
    s = SimpleNamespace(**{k: "" for k in ("gemini_api_key", "groq_api_key", "cerebras_api_key", "openrouter_api_key",
                                            "mistral_api_key", "github_models_token", "sambanova_api_key",
                                            "nvidia_api_key", "huggingface_api_key")},
                        gemini_model="a", groq_model="b", cerebras_model="c", mistral_model="d", github_models_model="e",
                        sambanova_model="f", nvidia_model="g", huggingface_model="h", openrouter_model="x:free")
    ps = R.build_providers(s)
    assert len(ps) == 9 and not any(p.configured for p in ps)
