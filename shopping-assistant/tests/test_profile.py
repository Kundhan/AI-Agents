"""Profile tool and memory callback tests."""

import asyncio
import os
import unittest
from unittest import mock

from agent.memory import save_memory_after_turn
from agent.prompts import ROOT_INSTRUCTION
from agent.tools.profile import PROFILE_KEY, forget_profile_item, save_profile


class FakeContext:
    def __init__(self, state=None):
        self.state = dict(state or {})


class ProfileTests(unittest.TestCase):
    def test_save_and_merge(self):
        ctx = FakeContext()
        save_profile(ctx, shops_for="men's", brand_sizes={"Levi's 511": "32x32"},
                     favorite_brands=["Levi's"])
        out = save_profile(ctx, brand_sizes={"J.Crew shirts": "M slim"},
                           favorite_brands=["Levi's", "J.Crew"], fit_preference="slim")
        p = out["profile"]
        self.assertEqual(p["shops_for"], "men's")
        self.assertEqual(p["brand_sizes"], {"Levi's 511": "32x32", "J.Crew shirts": "M slim"})
        self.assertEqual(p["favorite_brands"], ["Levi's", "J.Crew"])
        self.assertEqual(ctx.state[PROFILE_KEY]["fit_preference"], "slim")

    def test_update_overwrites_one_entry(self):
        ctx = FakeContext()
        save_profile(ctx, brand_sizes={"Levi's 511": "32x32"})
        save_profile(ctx, brand_sizes={"Levi's 511": "33x32"})
        self.assertEqual(ctx.state[PROFILE_KEY]["brand_sizes"], {"Levi's 511": "33x32"})

    def test_text_is_trimmed(self):
        ctx = FakeContext()
        save_profile(ctx, measurements={" chest ": "  40   in ", "waist": ""})
        self.assertEqual(ctx.state[PROFILE_KEY]["measurements"], {"chest": "40 in"})

    def test_forget(self):
        ctx = FakeContext()
        save_profile(ctx, brand_sizes={"A": "M", "B": "L"}, favorite_brands=["A", "B"],
                     fit_preference="slim")
        forget_profile_item(ctx, "brand_sizes", "A")
        forget_profile_item(ctx, "favorite_brands", "B")
        forget_profile_item(ctx, "fit_preference")
        p = ctx.state[PROFILE_KEY]
        self.assertEqual(p["brand_sizes"], {"B": "L"})
        self.assertEqual(p["favorite_brands"], ["A"])
        self.assertNotIn("fit_preference", p)
        self.assertEqual(forget_profile_item(ctx, "budget")["status"], "error")

    def test_instruction_injects_profile_optionally(self):
        self.assertIn("{user:profile?}", ROOT_INSTRUCTION)


class MemoryCallbackTests(unittest.TestCase):
    def test_saves_only_when_enabled(self):
        ctx = mock.MagicMock()
        ctx.add_session_to_memory = mock.AsyncMock()
        with mock.patch.dict(os.environ, {"SAVE_MEMORY_EACH_TURN": "0"}):
            asyncio.run(save_memory_after_turn(ctx))
        ctx.add_session_to_memory.assert_not_called()
        with mock.patch.dict(os.environ, {"SAVE_MEMORY_EACH_TURN": "1"}):
            asyncio.run(save_memory_after_turn(ctx))
        ctx.add_session_to_memory.assert_awaited_once()

    def test_memory_failure_never_breaks_reply(self):
        ctx = mock.MagicMock()
        ctx.add_session_to_memory = mock.AsyncMock(side_effect=RuntimeError("db locked"))
        with mock.patch.dict(os.environ, {"SAVE_MEMORY_EACH_TURN": "1"}):
            self.assertIsNone(asyncio.run(save_memory_after_turn(ctx)))


if __name__ == "__main__":
    unittest.main()
