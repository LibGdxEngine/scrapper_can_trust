"""The chat model. Each agent's config.py holds its default model name."""

from langchain_core.language_models import BaseChatModel

from marketing.providers.llm import build_model


def make_model(name: str) -> BaseChatModel:
    """The chat model for `name`, e.g. a cheaper model for tests.

    `name` is a model spec (providers/llm.py): a bare `claude-...` id or
    `anthropic:<id>` builds ChatAnthropic exactly as before (max_retries=6);
    `openrouter:<vendor>/<model>` builds ChatOpenRouter and is refused when the
    model has no price, so RESEARCH_MODEL, CONTENT_MODEL, ADS_MODEL and
    `run.py --model` can never run a model whose spend the budget cannot see.
    """
    return build_model(name)
