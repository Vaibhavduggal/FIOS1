"""
Optional AI briefs (free models). The LLM only *summarises* evidence that the
engine already collected — it never creates signals, links or numbers.

Enabled when OPENROUTER_API_KEY (free ":free" models) or GROQ_API_KEY is set.
"""

from __future__ import annotations

import logging
import os

import httpx

logger = logging.getLogger("fios.signals.llm")


def _provider() -> tuple[str, str, str] | None:
    if os.getenv("OPENROUTER_API_KEY"):
        return ("https://openrouter.ai/api/v1/chat/completions", os.environ["OPENROUTER_API_KEY"],
                os.getenv("SIGNALS_LLM_MODEL", "google/gemma-4-31b-it:free"))
    if os.getenv("GROQ_API_KEY"):
        return ("https://api.groq.com/openai/v1/chat/completions", os.environ["GROQ_API_KEY"],
                os.getenv("SIGNALS_LLM_MODEL", "llama-3.3-70b-versatile"))
    return None


def enabled() -> bool:
    return _provider() is not None


async def brief(label: str, headlines: list[str], chain: list[str]) -> str | None:
    p = _provider()
    if not p:
        return None
    url, key, model = p
    evidence = "\n".join(f"- {h}" for h in headlines[:8])
    prompt = (
        "You write 2-sentence briefs for an Indian equity trader. Use ONLY the headlines below; "
        "do not add facts, numbers or companies that are not in them. Sentence 1: what happened. "
        "Sentence 2: why it matters for Indian markets, following this causal chain: "
        f"{' -> '.join(chain[1:4])}. If headlines conflict, say so.\n\n"
        f"Signal: {label}\nHeadlines:\n{evidence}"
    )
    try:
        async with httpx.AsyncClient(timeout=40) as c:
            r = await c.post(url, headers={"Authorization": f"Bearer {key}"}, json={
                "model": model, "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 160, "temperature": 0.2,
            })
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:  # noqa: BLE001
        logger.warning("LLM brief failed: %s", str(e) or type(e).__name__)
        return None
