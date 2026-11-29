"""ask_human: pause the run and ask the person at the keyboard."""

from langchain_core.tools import tool
from langgraph.types import interrupt


@tool
def ask_human(question: str) -> str:
    """Pause and ask the human for help. Use this to clarify the request
    before research, and for CAPTCHAs, robot checks, logins, or anything that
    needs a person. Returns the human's reply."""
    return interrupt(question)
