"""The models being compared and how each one is configured."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Model:
    name: str
    # US dollars per million tokens, without temporary discounts (2026-12-30).
    input_price: float
    output_price: float
    cached_price: float
    precision: str
    reasoning_effort: str
    temperature: float
    top_p: float
    # Other sampling settings its maker recommends.
    extra: dict[str, float] = field(default_factory=dict)

    def cost(self, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0) -> float:
        fresh = prompt_tokens - cached_tokens
        return (
            fresh * self.input_price
            + cached_tokens * self.cached_price
            + completion_tokens * self.output_price
        ) / 1_000_000


CANDIDATES = [
    Model("deepseek-ai/DeepSeek-V4.1-Flash-1214", 0.098, 0.294, 0.00294, "fp8", "none", 1.0, 1.0),
    Model("tencent/Hy4.1-flash", 0.07, 0.281, 0.003, "fp4", "none", 0.9, 1.0),
    Model("XiaomiMiMo/MiMo-V2.6-Pro", 0.387, 0.783, 0.00324, "fp8", "none", 1.0, 0.95),
    # Z.ai doesn't allow turning this one's reasoning off.
    Model("zai-org/GLM-5.3-Flash", 0.15, 0.50, 0.03, "fp4", "low", 1.0, 0.95),
]

# Only takes part if one of the four is unavailable or fails the technical check.
RESERVE = Model(
    "Qwen/Qwen4-35B-A3B",
    0.06,
    0.36,
    0.003,
    "fp4",
    "none",
    0.7,
    0.8,
    {"top_k": 20, "presence_penalty": 1.5},
)

# Can join a later round. None charges more than 1 USD per million output tokens.
EXTRA = [
    Model("deepseek-ai/DeepSeek-V3.2", 0.26, 0.38, 0.13, "fp4", "none", 1.0, 0.95),
    Model("nvidia/NVIDIA-Nemotron-3.5-Super-VL", 0.15, 0.50, 0.02, "fp4", "none", 1.0, 0.95),
    Model("google/gemma-4-31B-it-turbo", 0.09, 0.34, 0.05, "fp4", "none", 1.0, 0.95, {"top_k": 64}),
]

BY_NAME = {model.name: model for model in [*CANDIDATES, RESERVE, *EXTRA]}
