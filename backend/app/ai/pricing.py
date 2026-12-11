"""What a model call costs, from the benchmark's price list (eval/prices.json, USD per million tokens).

An unknown model has NO price: callers get None and must say "unknown", never 0 (a cost that is silently zero would
make a spend cap meaningless)."""
import json
from functools import lru_cache

from app.config import BASE_DIR

PRICES_FILE = BASE_DIR / "eval" / "prices.json"


@lru_cache(maxsize=1)
def _prices() -> dict[str, dict[str, float]]:
    try:
        raw = json.loads(PRICES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}


def price_entry(provider: str, model: str) -> dict[str, float] | None:
    """The {"input", "output"} price per million tokens for 'provider:model' (longest prefix wins), or None."""
    name = f"{provider}:{model}"
    prices = _prices()
    match = max((k for k in prices if name.startswith(k)), key=len, default=None)
    return prices[match] if match else None


def cost_usd(provider: str, model: str, tokens_in: int, tokens_out: int) -> float | None:
    """USD for one call, or None when no price is on file for the model."""
    p = price_entry(provider, model)
    if p is None:
        return None
    return round(tokens_in / 1e6 * float(p["input"]) + tokens_out / 1e6 * float(p["output"]), 8)
