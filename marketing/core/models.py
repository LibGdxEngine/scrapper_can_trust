"""The chat model. Each agent's config.py holds its default model name."""

from langchain_anthropic import ChatAnthropic


def make_model(name: str) -> ChatAnthropic:
    """The chat model for `name`, e.g. a cheaper model for tests."""
    # The SDK retries connection errors, 429s and 5xx with backoff (default 2).
    return ChatAnthropic(model=name, max_retries=6)
