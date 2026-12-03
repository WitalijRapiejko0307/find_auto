import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from extract.parse import extract_fields, translate_cs_ru


def test_octavia_benzin_manual():
    title = "ŠKODA OCTAVIA 1.2 TSI benzin"
    desc = "najeto 150000 km, rok 2016, manuál"
    e = extract_fields(title, desc)
    assert e.year == 2016
    assert e.volume_cc == 1200
    assert e.fuel == "petrol"
    assert e.mileage_km == 150000
    assert e.gearbox == "manual"


def test_tdi_dsg_101tkm():
    title = "2.0 TDI DSG"
    desc = "101tkm, 2020"
    e = extract_fields(title, desc)
    assert e.fuel == "diesel"
    assert e.gearbox == "auto"
    assert e.mileage_km == 101000
    assert e.volume_cc == 2000
    assert e.year == 2020


def test_accident_flags():
    assert extract_fields("", "nebouraný").accident is False
    assert extract_fields("", "havarované").accident is True


def test_translate_offline_glossary():
    text = "benzin najeto převodovka"
    out = translate_cs_ru(text, api_key=None)
    assert "бензин" in out
    assert "пробег" in out
    assert "коробка" in out