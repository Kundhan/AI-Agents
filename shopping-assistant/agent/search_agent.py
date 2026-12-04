"""Search-only agent.

ADK's built-in google_search tool cannot share an agent with function tools, so
it lives on its own agent and the root agent calls it through an AgentTool.
See https://adk.dev/tools/limitations/
"""

from google.adk.agents.llm_agent import Agent
from google.adk.tools import google_search

from .config import make_model
from .prompts import SEARCH_INSTRUCTION

search_agent = Agent(
    model=make_model(),
    name="web_search",
    description=(
        "Searches the web for clothing sale events, coupon codes, brand size "
        "charts and store addresses."
    ),
    instruction=SEARCH_INSTRUCTION,
    tools=[google_search],
)
