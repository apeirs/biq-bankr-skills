"""Offline tests for each skill's logic, using the example responses from the Blockchain IQ catalog."""
import datetime as dt
import importlib.util
import json
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
SKILLS = ("biq-market-brief", "biq-trade-gate", "biq-x402-preflight")


def load(skill, name):
    sys.path.insert(0, str(ROOT / skill / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location(f"{skill}_{name}", ROOT / skill / "scripts" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.pop(0)


brief = load("biq-market-brief", "brief")
gate = load("biq-trade-gate", "gate")
pre = load("biq-x402-preflight", "preflight")
UTC = dt.timezone.utc


class Brief(unittest.TestCase):
    def test_render(self):
        out = brief.render(json.loads((FIX / "brief.json").read_text()))
        self.assertIn("BTC", out)
        self.assertIn("82,655.00", out)
        self.assertIn("Producer Price Index (PPI)", out)
        self.assertIn("not investment advice", out)

    def test_render_handles_nulls(self):
        out = brief.render({"data": {"coins": [{"symbol": "sol", "price": None, "change24h": None}], "events": [], "flags": []}})
        self.assertIn("n/a", out)
        self.assertIn("none", out)


class Gate(unittest.TestCase):
    cpi = {"date": "2026-10-14", "time": "08:30", "title": "CPI", "category": "Macro", "importance": 3}

    def at(self, s):
        return dt.datetime.fromisoformat(s).replace(tzinfo=UTC)

    def test_event_time_is_eastern(self):
        start, end = gate.event_window(self.cpi)
        self.assertEqual(start, self.at("2026-10-14T12:30"))  # 08:30 EDT = 12:30 UTC
        self.assertEqual(gate.event_window({**self.cpi, "date": "2026-12-10"})[0], self.at("2026-12-10T13:30"))  # EST

    def test_wait_before_release(self):
        v = gate.decide([self.cpi], self.at("2026-10-14T10:30"), 4, 1, 3)
        self.assertEqual(v["verdict"], "WAIT")
        self.assertEqual(v["blocking"][0]["when"], "in 2h 00m")

    def test_wait_just_after_release(self):
        self.assertEqual(gate.decide([self.cpi], self.at("2026-10-14T13:00"), 4, 1, 3)["verdict"], "WAIT")

    def test_go_outside_window_reports_next(self):
        v = gate.decide([self.cpi], self.at("2026-10-14T02:00"), 4, 1, 3)
        self.assertEqual(v["verdict"], "GO")
        self.assertEqual(v["next"]["title"], "CPI")
        self.assertEqual(gate.decide([self.cpi], self.at("2026-10-14T14:00"), 4, 1, 3)["verdict"], "GO")

    def test_importance_filter(self):
        low = {**self.cpi, "importance": 2}
        self.assertEqual(gate.decide([low], self.at("2026-10-14T12:00"), 4, 1, 3)["verdict"], "GO")
        self.assertEqual(gate.decide([low], self.at("2026-10-14T12:00"), 4, 1, 2)["verdict"], "WAIT")

    def test_untimed_event_blocks_its_whole_day(self):
        e = {**self.cpi, "time": None, "title": "Exchange upgrade"}
        self.assertEqual(gate.decide([e], self.at("2026-10-14T23:00"), 1, 0, 3)["verdict"], "WAIT")
        self.assertEqual(gate.decide([e], self.at("2026-10-16T12:00"), 1, 0, 3)["verdict"], "GO")

    def test_catalog_example(self):
        events = json.loads((FIX / "event-risk.json").read_text())["data"]["events"]
        self.assertEqual(gate.decide(events, self.at("2026-10-14T09:00"), 4, 1, 3)["verdict"], "WAIT")


class Preflight(unittest.TestCase):
    hist = json.loads((FIX / "x402-seller-history.json").read_text())

    def days(self, grades, uptime=0.95):
        return {"data": {"days": [{"day": f"2026-11-{i + 1:02d}", "grade": g, "score": 90, "rank": 5, "uptime7d": uptime,
                                   "valid402Share": 1} for i, g in enumerate(grades)],
                         "summary": {"latest": {"grade": grades[-1], "score": 90, "rank": 5}, "gradeChanges": []}}}

    def test_catalog_example_is_caution_for_short_history(self):
        v = pre.verdict(self.hist)
        self.assertEqual(v["grade"], "A")
        self.assertEqual(v["verdict"], "CAUTION")
        self.assertTrue(any("day(s) of history" in r for r in v["reasons"]))

    def test_pass(self):
        self.assertEqual(pre.verdict(self.days("A" * 30))["verdict"], "PASS")

    def test_fail_grade_avoids(self):
        self.assertEqual(pre.verdict(self.days("A" * 29 + "F"))["verdict"], "AVOID")

    def test_low_uptime_and_recent_downgrade(self):
        self.assertEqual(pre.verdict(self.days("A" * 30, uptime=0.5))["verdict"], "CAUTION")
        h = self.days("A" * 28 + "BB")
        h["data"]["summary"]["gradeChanges"] = [{"day": "2026-11-29", "from": "A", "to": "B"}]
        v = pre.verdict(h)
        self.assertEqual(v["verdict"], "CAUTION")
        self.assertIn("fell from A to B", v["reasons"][0])
        self.assertIn("A->B on 2026-11-29", v["notes"][0])

    def test_dip_and_recovery_is_a_note_not_a_caution(self):
        h = self.days("A" * 27 + "BAA")
        h["data"]["summary"]["gradeChanges"] = [{"day": "2026-11-28", "from": "A", "to": "B"},
                                                {"day": "2026-11-29", "from": "B", "to": "A"}]
        v = pre.verdict(h)
        self.assertEqual(v["verdict"], "PASS")
        self.assertEqual(len(v["notes"]), 1)

    def test_normalize_v1_and_v2(self):
        v1 = pre.normalize({"scheme": "exact", "network": "base", "maxAmountRequired": "1000",
                            "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "payTo": "0xabc"})
        self.assertEqual((v1["network"], v1["price"], v1["assetLabel"]), ("eip155:8453", "$0.001", "USDC (Base)"))
        sol = pre.normalize({"scheme": "exact", "network": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", "amount": "50000",
                             "asset": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "payTo": "x"})
        self.assertEqual(sol["price"], "$0.05")
        odd = pre.normalize({"network": "eip155:1", "amount": "7", "asset": "0xdead"})
        self.assertEqual(odd["assetLabel"], "unknown token")


class Package(unittest.TestCase):
    def test_lib_copies_identical(self):
        src = (ROOT / "shared" / "biq_x402.py").read_bytes()
        for s in SKILLS:
            self.assertEqual((ROOT / s / "scripts" / "biq_x402.py").read_bytes(), src, f"{s} copy is stale")

    def test_skill_frontmatter(self):
        for s in SKILLS:
            text = (ROOT / s / "SKILL.md").read_text()
            m = re.match(r"---\nname: (\S+)\ndescription: (.+?)\n---\n", text, re.S)
            self.assertTrue(m, f"{s}: missing frontmatter")
            self.assertEqual(m.group(1), s)

    def test_no_secrets_committed(self):
        pat = re.compile(r"(PRIVATE_KEY|privkey|mnemonic|seed)\s*[=:]\s*['\"]?(0x)?[0-9a-fA-F]{64}", re.I)
        for p in ROOT.rglob("*"):
            if p.is_file() and ".git" not in p.parts and ".venv" not in p.parts and p.suffix in (".py", ".md", ".txt", ".json", ""):
                self.assertIsNone(pat.search(p.read_text(errors="ignore")), f"possible key in {p}")


if __name__ == "__main__":
    unittest.main()
