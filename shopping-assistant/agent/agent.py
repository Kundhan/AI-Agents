"""Root agent. ADK looks for `root_agent` in this module."""

from google.adk.agents.llm_agent import Agent
from google.adk.tools.agent_tool import AgentTool
from google.adk.tools.preload_memory_tool import PreloadMemoryTool

from .config import make_model
from .memory import save_memory_after_turn
from .prompts import ROOT_INSTRUCTION
from .search_agent import search_agent
from .tools.deal_check import check_deal
from .tools.deals import find_deals
from .tools.mall import clear_mall, find_mall, set_mall
from .tools.profile import forget_profile_item, save_profile
from .tools.wishlist import (
    add_wishlist_item,
    list_wishlist,
    mark_wishlist_item_bought,
    remove_wishlist_item,
)

root_agent = Agent(
    model=make_model(),
    name="clothing_deals_assistant",
    description="Finds clothing deals nearby and online in the shopper's size.",
    instruction=ROOT_INSTRUCTION,
    tools=[
        find_deals,
        check_deal,
        AgentTool(agent=search_agent),
        save_profile,
        forget_profile_item,
        add_wishlist_item,
        list_wishlist,
        remove_wishlist_item,
        mark_wishlist_item_bought,
        find_mall,
        set_mall,
        clear_mall,
        PreloadMemoryTool(),
    ],
    after_agent_callback=save_memory_after_turn,
)
