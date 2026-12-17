import unittest
from datetime import datetime
import studio
import characters


class StudioTests(unittest.TestCase):
    def test_presets(self):
        chars = characters.merge_builtin_characters([dict(id="akari", name="Edited", user_edited=True)])
        self.assertEqual(len({c["id"] for c in chars}), 8)
        self.assertEqual(chars[0]["name"], "Edited")

    def test_schedule(self):
        state = dict(studio=studio.studio_config(dict(scheduled=True)))
        def at(t):
            return studio.on_duty(state, datetime.fromisoformat("2026-12-18T" + t + ":00+05:30").timestamp())
        self.assertEqual([at(t) for t in ("21:59","22:00","00:01","06:59","07:00")], [False,True,True,True,False])
        state["studio"]["start"] = "04:00"
        self.assertEqual([at(t) for t in ("03:59","04:00","07:00")], [False,True,False])
        self.assertTrue(studio.on_duty({}))

    def test_profile(self):
        profile = dict(id="kira", mood="playful", memory="x"*500, warmth=123)
        state = dict(active_character_id="kira", studio=studio.studio_config(dict(profiles=[profile], daily=2)))
        self.assertEqual(len(state["studio"]["profiles"][0]["memory"]), 360)
        self.assertRegex(studio.begin_reply("a",state,"hi"), r"playful.*warmth=100.*\n.*xxx")
        studio.finish_reply("a", True)
        self.assertIn("calm", studio.begin_reply("a",state,"hospital"))
        self.assertIsNone(studio.begin_reply("a",state,"hi"))
        self.assertEqual(studio.report("a")["blocked"], 1)
        self.assertEqual(studio.report("a")["replies"], 1)
        state["active_character_id"] = "nyx"
        self.assertEqual(studio.begin_reply("b",state,"sad"), "\nTone for this turn: caring. ")
        self.assertNotIn("xxx",str(studio.report("a")))
        for _ in range(30):
            studio.begin_reply("a",state,"hi")
        self.assertEqual(len(studio.report("a")["events"]),24)

    def test_burst(self):
        self.assertEqual([studio.reserve_provider() for _ in range(6)], [True]*5+[False])
