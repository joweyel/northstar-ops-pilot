"""One thin model interface for both providers, plus a fake for tests.

``complete_json`` sends a system prompt and a (masked) user text and returns
an instance of a Pydantic schema, validated by the provider's structured
output support, together with token usage and cost.

- ``AnthropicLLM``: ``client.messages.parse`` with ``output_format``.
- ``OpenAILLM``: ``client.responses.parse`` with ``text_format``.
- ``FakeLLM``: scripted answers, so everything around the model runs
  deterministically and without a key.

The model never decides an action. Its output is a proposal that the gates
check afterwards.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from northstar import config

if TYPE_CHECKING:
    import anthropic
    import openai

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """The model call failed or returned no usable output."""


@dataclass(frozen=True)
class Usage:
    """Tokens, cost and latency of one model call.

    Attributes
    ----------
    provider : str
    model : str
    input_tokens : int
    output_tokens : int
    cost_usd : float or None
        None when no price is known for the model.
    latency_ms : float
    """

    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    latency_ms: float


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Cost of a call from tokens and the price table.

    Parameters
    ----------
    model : str
    input_tokens : int
    output_tokens : int

    Returns
    -------
    float or None
        None when the model has no price in ``config.PRICES_PER_MTOK``.

    Examples
    --------
    >>> cost_usd("claude-haiku-5-5", 1_000_000, 0)
    0.1
    >>> cost_usd("unknown-model", 10, 10) is None
    True
    """
    price = config.PRICES_PER_MTOK.get(model)
    if price is None:
        return None
    return round(input_tokens / 1e6 * price[0] + output_tokens / 1e6 * price[1], 6)


class LLM(Protocol):
    """What the pipeline needs from a model provider."""

    provider: str
    router_model: str
    strong_model: str

    def complete_json(
        self, system: str, user: str, schema: type[T], model: str | None = None
    ) -> tuple[T, Usage]:
        """Return a validated schema instance and the usage of the call."""
        ...


class AnthropicLLM:
    """Claude through the official Anthropic SDK.

    Parameters
    ----------
    router_model, strong_model : str, optional
        Defaults from ``config.model_for``.
    client : anthropic.Anthropic, optional
        Injected client, for tests.
    """

    provider = "anthropic"

    def __init__(
        self,
        router_model: str | None = None,
        strong_model: str | None = None,
        client: anthropic.Anthropic | None = None,
    ) -> None:
        import anthropic

        self.router_model = router_model or config.model_for("router", "anthropic")
        self.strong_model = strong_model or config.model_for("strong", "anthropic")
        key = config.env("ANTHROPIC_API_KEY")
        self.client = client or (
            anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
        )

    def complete_json(
        self, system: str, user: str, schema: type[T], model: str | None = None
    ) -> tuple[T, Usage]:
        """Call the model with structured output.

        Parameters
        ----------
        system : str
        user : str
        schema : type of BaseModel
        model : str, optional
            Defaults to the router model.

        Returns
        -------
        tuple of (BaseModel, Usage)

        Raises
        ------
        LLMError
            On API errors, refusals, cut-off output or a missing parse.
        """
        import anthropic

        model = model or self.router_model
        start = time.perf_counter()
        try:
            response = self.client.messages.parse(
                model=model,
                max_tokens=4096,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_format=schema,
                output_config={"effort": "low"},
            )
        except anthropic.APIError as exc:
            raise LLMError(f"Anthropic API error: {exc}") from exc
        latency = round((time.perf_counter() - start) * 1000, 1)
        if (
            response.stop_reason in ("refusal", "max_tokens")
            or response.parsed_output is None
        ):
            raise LLMError(f"no usable output (stop_reason {response.stop_reason})")
        usage = Usage(
            self.provider,
            model,
            response.usage.input_tokens,
            response.usage.output_tokens,
            cost_usd(model, response.usage.input_tokens, response.usage.output_tokens),
            latency,
        )
        return response.parsed_output, usage


class OpenAILLM:
    """OpenAI models through the official OpenAI SDK (Responses API).

    Parameters
    ----------
    router_model, strong_model : str, optional
        Required, either here or in ``.env``. No defaults are guessed.
    client : openai.OpenAI, optional
        Injected client, for tests.

    Raises
    ------
    ValueError
        When no model name is set (fail fast).
    """

    provider = "openai"

    def __init__(
        self,
        router_model: str | None = None,
        strong_model: str | None = None,
        client: openai.OpenAI | None = None,
    ) -> None:
        import openai

        self.router_model = router_model or config.model_for("router", "openai")
        self.strong_model = (
            strong_model or config.model_for("strong", "openai") or self.router_model
        )
        if not self.router_model:
            raise ValueError(
                "set NORTHSTAR_MODEL_ROUTER to an OpenAI model name in .env"
            )
        self.client = client or openai.OpenAI(api_key=config.env("OPENAI_API_KEY"))

    def complete_json(
        self, system: str, user: str, schema: type[T], model: str | None = None
    ) -> tuple[T, Usage]:
        """Call the model with structured output.

        Parameters
        ----------
        system : str
        user : str
        schema : type of BaseModel
        model : str, optional
            Defaults to the router model.

        Returns
        -------
        tuple of (BaseModel, Usage)

        Raises
        ------
        LLMError
            On API errors or a missing parse.
        """
        import openai

        model = model or self.router_model
        start = time.perf_counter()
        try:
            response = self.client.responses.parse(
                model=model, instructions=system, input=user, text_format=schema
            )
        except openai.OpenAIError as exc:
            raise LLMError(f"OpenAI API error: {exc}") from exc
        latency = round((time.perf_counter() - start) * 1000, 1)
        if response.output_parsed is None:
            raise LLMError("no usable output")
        tokens_in, tokens_out = (
            response.usage.input_tokens,
            response.usage.output_tokens,
        )
        usage = Usage(
            self.provider,
            model,
            tokens_in,
            tokens_out,
            cost_usd(model, tokens_in, tokens_out),
            latency,
        )
        return response.output_parsed, usage


Script = Callable[[str, str, type], "dict | str | BaseModel | Exception"]


class FakeLLM:
    """Scripted model for tests and offline runs.

    Parameters
    ----------
    script : callable
        ``script(system, user, schema)`` returns a dict, a JSON string, a
        schema instance, or an exception to raise.
    tokens : tuple of int
        Input and output tokens reported per call.
    """

    provider = "fake"
    router_model = "fake-router"
    strong_model = "fake-strong"

    def __init__(self, script: Script, tokens: tuple[int, int] = (500, 100)) -> None:
        self.script = script
        self.tokens = tokens
        self.calls: list[str] = []

    def complete_json(
        self, system: str, user: str, schema: type[T], model: str | None = None
    ) -> tuple[T, Usage]:
        """Return the scripted answer, validated against the schema.

        Parameters
        ----------
        system : str
        user : str
        schema : type of BaseModel
        model : str, optional

        Returns
        -------
        tuple of (BaseModel, Usage)

        Raises
        ------
        LLMError
            When the script raises or its answer does not fit the schema.
        """
        self.calls.append(user)
        answer = self.script(system, user, schema)
        if isinstance(answer, Exception):
            raise LLMError(str(answer)) from answer
        try:
            if isinstance(answer, str):
                parsed = schema.model_validate_json(answer)
            elif isinstance(answer, BaseModel):
                parsed = schema.model_validate(answer.model_dump())
            else:
                parsed = schema.model_validate(answer)
        except ValidationError as exc:
            raise LLMError(
                f"output does not fit the schema: {exc.error_count()} errors"
            ) from exc
        usage = Usage(self.provider, model or self.router_model, *self.tokens, 0.0, 1.0)
        return parsed, usage


def make_llm(provider: str | None = None) -> LLM | None:
    """Build the client for the configured provider.

    Parameters
    ----------
    provider : str, optional
        ``anthropic`` or ``openai``. Defaults to ``LLM_PROVIDER``.

    Returns
    -------
    LLM or None
        None when no key is set. The pipeline then uses the keyword router.

    Raises
    ------
    ValueError
        For an unknown provider or a model name that does not fit it.
    """
    provider = (provider or config.LLM_PROVIDER).lower()
    if provider == "anthropic":
        return AnthropicLLM() if config.env("ANTHROPIC_API_KEY") else None
    if provider == "openai":
        return OpenAILLM() if config.env("OPENAI_API_KEY") else None
    raise ValueError(f"unknown LLM_PROVIDER: {provider}")
