"""Long-term memory wiring.

Recall: PreloadMemoryTool searches memory with each shopper message and adds
matching past-conversation snippets to the prompt.

Saving:
- Locally (adk web with a SQLite memory service), set SAVE_MEMORY_EACH_TURN=1
  in agent/.env and the session is saved to memory after every turn. Cheap,
  and it makes memory testable right away.
- Deployed on Agent Engine (Memory Bank), leave it unset. Memory generation
  costs a model call, so the API triggers it once per session (idle timeout,
  tab close, or catch-up at the next session start), as the design says.
"""

from __future__ import annotations

import logging
import os

from google.adk.agents.callback_context import CallbackContext

log = logging.getLogger(__name__)


async def save_memory_after_turn(callback_context: CallbackContext):
    if os.getenv("SAVE_MEMORY_EACH_TURN") != "1":
        return None
    try:
        await callback_context.add_session_to_memory()
    except ValueError:
        pass  # no memory service configured (e.g. plain `adk run`)
    except Exception:  # memory must never break a reply
        log.warning("Saving session to memory failed", exc_info=True)
    return None
