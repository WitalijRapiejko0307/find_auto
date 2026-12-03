import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from extract.parse import extract_fields, parse_volume_input, translate_cs_ru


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


def test_volume_written_as_litres_or_cc():
    assert extract_fields("Kia Sportage 1,7 CRDi", "rok 2014").volume_cc == 1700
    assert extract_fields("Kia Sportage 1.7 CRDi", "").volume_cc == 1700
    assert extract_fields("Kia", "Objem: 2.0ccm").volume_cc == 2000
    assert extract_fields("Kia Sportage 1,7", "rok 2014").volume_cc == 1700
    assert extract_fields("Kia Sportage", "objem motoru 1685").volume_cc == 1685
    assert extract_fields("Kia Sportage 2014", "najeto 164000 km").volume_cc is None
    assert extract_fields("Renault Trafic", "дизель 1.6").volume_cc == 1600
    assert extract_fields("Renault Trafic", "diesel 1.6").volume_cc == 1600
    assert extract_fields("Renault Trafic", "1,6").volume_cc == 1600
    assert extract_fields("Renault Trafic", "rok 2014, 2.0 v textu").volume_cc == 2000
    assert extract_fields("Renault Trafic 2014", "najeto 164000 km, rok 2014").volume_cc is None
    astra = extract_fields("Opel Astra", "1.6nafta 2018")
    assert astra.volume_cc == 1600
    assert astra.fuel == "diesel"
    assert astra.year == 2018
    assert extract_fields("Opel", "1,6diesel").volume_cc == 1600
    assert extract_fields("Opel", "1.6дизель").volume_cc == 1600
    assert extract_fields("Opel", "1.6benzin").volume_cc == 1600
    assert extract_fields("Opel", "1.6CDTI").volume_cc == 1600
    assert extract_fields("Opel", "1.6 CDTI").volume_cc == 1600


def test_volume_input_for_search_filter():
    assert parse_volume_input("1.6") == 1600
    assert parse_volume_input("1,6") == 1600
    assert parse_volume_input("1600") == 1600
    assert parse_volume_input("2014") is None
    assert parse_volume_input("164000") is None
    inside = [
        parse_volume_input("1.4"),
        parse_volume_input("1,4"),
        parse_volume_input("1.5"),
        parse_volume_input("1.7"),
        parse_volume_input("1400"),
        parse_volume_input("1700"),
    ]
    assert inside == [1400, 1400, 1500, 1700, 1400, 1700]
    assert all(1200 <= value <= 1800 for value in inside)
    assert extract_fields("Astra", "1.4").volume_cc == 1400
    assert extract_fields("Astra", "1,4").volume_cc == 1400
    assert extract_fields("Astra", "1.7").volume_cc == 1700


def test_accident_flags():
    assert extract_fields("", "nebouraný").accident is False
    assert extract_fields("", "havarované").accident is True


def test_translate_offline_glossary():
    text = "benzin najeto převodovka"
    out = translate_cs_ru(text, api_key=None)
    assert "бензин" in out
    assert "пробег" in out
    assert "коробка" in out