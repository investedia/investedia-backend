import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import backfill16_fedreg as fr


def test_countries_longest_first():
    assert fr.countries_in("Blocking Property of the Government of North Korea") == ["KP"]
    assert fr.countries_in("Paper Plates From the People's Republic of China and Vietnam") == ["CN", "VN"]


def test_classify_drops_routine():
    doc = {"title": "Continuation of the National Emergency With Respect to Cuba", "type": "Presidential Document"}
    assert fr.classify(doc, "presdocu") is None
    doc = {"title": "Melamine From Germany: Countervailing Duty Order", "type": "Notice"}
    assert fr.classify(doc, "ita") == ("trade", "trade-adcvd-order")
    doc = {"title": "Certain Pipe From India: Preliminary Results of Antidumping Duty Administrative Review", "type": "Notice"}
    assert fr.classify(doc, "ita") is None
