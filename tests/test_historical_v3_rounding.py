"""Regression tests for numerical rounding in headline seeds (8 Dec 2026 seed corruption).

A rounding pass once rewrote eight correct seeds ("exceeds 10%" -> 11%, "9.9%" -> "9.10%") and a currency seed said
23% for a 23.5% fact. Percentages in a seed must be the fact's own figure or its round-half-up integer; a threshold
or decimal never changes. The corpus test checks every packet, so a bad edit fails before any paid generation.
"""
import glob
import gzip
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from decimal import Decimal, ROUND_HALF_UP  # noqa: E402
import historical_v3_seed_case as seed_case  # noqa: E402


def half_up(x):
    return int(Decimal(str(abs(x))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

PCT = re.compile(r"(\d+(?:\.\d+)?)%")


def acceptable(figure):
    """Integers a seed may show for a fact figure printed to one decimal. The generator rounds the UNROUNDED value,
    which lies within 0.05 of the printed figure, so a printed 23.5 may truthfully seed as 23 (23.46) or 24 (23.52):
    rounding the printed figure again would double-round."""
    d = Decimal(str(figure))
    return {half_up(d - Decimal("0.05")), half_up(d + Decimal("0.049"))}


def seed_problems(record):
    """Percent tokens in the seed that no unrounded value behind a stated one-decimal figure could produce.

    A token within 1 point of a stated percentage must be that figure itself or an integer it can round to.
    Tokens with no stated figure nearby (a month-on-month move derived from stated prices) are not a rounding of a
    stated figure."""
    seed, facts = record["headline_seed"], " ".join(f["text"] for f in record["facts"])
    figures = [abs(float(x.replace("−", "-"))) for x in PCT.findall(facts)]
    out = []
    for token in PCT.findall(seed):
        value = float(token)
        near = [x for x in figures if abs(x - value) < 1.1]
        if near and not any(value == x or value in acceptable(x) for x in near):
            out.append(token)
    return out


class HalfUp(unittest.TestCase):
    def test_ties_round_up_not_to_even(self):
        for value, want in [(0.5, 1), (1.5, 2), (2.5, 3), (18.5, 19), (23.5, 24), (-25.5, 26), (9.95, 10)]:
            self.assertEqual(half_up(value), want, value)

    def test_below_half_rounds_down(self):
        for value, want in [(18.4, 18), (0.49, 0), (23.49, 23), (-25.4, 25)]:
            self.assertEqual(half_up(value), want, value)

    def test_float_noise_does_not_flip_ties(self):
        self.assertEqual(half_up(0.5), 1)
        self.assertEqual(half_up(2.675), 3)


class SeedConsistency(unittest.TestCase):
    def record(self, seed, fact):
        return {"headline_seed": seed, "facts": [{"text": fact}]}

    def test_catches_corruptions(self):
        self.assertTrue(seed_problems(self.record("Inflation exceeds 11%", "inflation passed 10%")))
        self.assertTrue(seed_problems(self.record("Inflation at 9.10%", "inflation was 9.9%")))
        self.assertTrue(seed_problems(self.record("Currency loses 22%", "a loss of 22.6%")))
        self.assertTrue(seed_problems(self.record("Revenue jumps 45% to $2.2 billion", "Revenue was 45.6% higher")))

    def test_accepts_either_side_of_a_displayed_tie(self):
        # 23.46% prints as 23.5% and seeds as 23%; 23.52% prints as 23.5% and seeds as 24%: both are right
        for seed in ("Mauritius' currency loses 23%", "Mauritius' currency loses 24%", "Currency loses 23.5%"):
            self.assertFalse(seed_problems(self.record(seed, "a 12-month loss of 23.5%")), seed)
        self.assertFalse(seed_problems(self.record("Inflation exceeds 10%", "inflation passed 10%")))

    def test_mauritius_unrounded_value_gives_23(self):
        loss = (1 - 25.8171 / 33.7308) * 100          # 23.4613: prints "23.5%", correctly seeds "23%"
        self.assertEqual(f"{loss:.1f}", "23.5")
        self.assertEqual(half_up(loss), 23)
        self.assertEqual(half_up(Decimal(f"{loss:.1f}")), 24)   # re-rounding the printed figure would be wrong

    def test_pink_seeds_are_not_rewritten_from_displayed_figures(self):
        self.assertFalse(hasattr(seed_case, "pink_seed"))


class Corpus(unittest.TestCase):
    def test_every_packet_seed_matches_its_facts(self):
        files = sorted(glob.glob(str(ROOT / "data/historical/v3/packets/*.jsonl.gz")))
        if not files:
            self.skipTest("no packets in this checkout")
        bad = []
        for name in files:
            for line in gzip.open(name, "rt"):
                record = json.loads(line)
                problems = seed_problems(record)
                if problems:
                    bad.append((Path(name).name, record["headline_seed"], problems))
        self.assertEqual(bad[:10], [], f"{len(bad)} seeds disagree with their facts")


if __name__ == "__main__":
    unittest.main()
