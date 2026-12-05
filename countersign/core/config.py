"""Runtime settings, read once from the environment. No secrets live in the repo."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _f(name: str, default: str) -> float:
    return float(os.environ.get(name, default))


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens. Configurable: prices change, and the cap must be conservative."""
    input: float
    output: float


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.environ.get("DATABASE_URL", "postgresql://postgres@/postgres?host=/tmp&port=5433"))
    anthropic_api_key: str | None = field(default_factory=lambda: os.environ.get("ANTHROPIC_API_KEY"))
    model_primary: str = field(default_factory=lambda: os.environ.get("MODEL_PRIMARY", "claude-sonnet-5-5"))
    model_fallback: str = field(default_factory=lambda: os.environ.get("MODEL_FALLBACK", "claude-haiku-5-5"))
    daily_budget_usd: float = field(default_factory=lambda: _f("DAILY_BUDGET_USD", "4.0"))
    runs_per_ip_per_hour: int = field(default_factory=lambda: int(os.environ.get("RUNS_PER_IP_PER_HOUR", "5")))
    sandboxes_per_ip_per_hour: int = field(default_factory=lambda: int(os.environ.get("SANDBOXES_PER_IP_PER_HOUR", "30")))
    # Conservative defaults; override with PRICE_<MODEL>_IN / _OUT when prices are confirmed.
    default_price: ModelPrice = field(default_factory=lambda: ModelPrice(_f("PRICE_DEFAULT_IN", "5"), _f("PRICE_DEFAULT_OUT", "25")))

    # Claude Sonnet 5.5 list price (USD per million tokens), checked 5 Dec 2026.
    known_prices: dict = field(default_factory=lambda: {"claude-sonnet-5-5": (2.0, 10.0)})

    def price(self, model: str) -> ModelPrice:
        key = model.upper().replace("-", "_").replace(".", "_")
        if f"PRICE_{key}_IN" in os.environ:
            return ModelPrice(_f(f"PRICE_{key}_IN", "0"), _f(f"PRICE_{key}_OUT", "0"))
        if model in self.known_prices:
            return ModelPrice(*self.known_prices[model])
        return self.default_price


settings = Settings()
