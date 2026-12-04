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

def test_year_ignores_stk_and_future_dates():
    assert extract_fields("Škoda", "STK do 2027, rok výroby 2016, 2.0 TDI").year == 2016
    assert extract_fields("Škoda", "STK do 2027, 1.6 TDI").year is None
    assert extract_fields("Škoda", "pojištění do 2029").year is None


def test_consumption_and_weight_are_not_volume():
    assert extract_fields("Fabia", "spotřeba 5,2 l/100km").volume_cc is None
    assert extract_fields("Fabia", "spotřeba 1,8 l/100 km").volume_cc is None
    assert extract_fields("Auto", "tažné 2.5 t, motor 1.9 TDI").volume_cc == 1900
    assert extract_fields("Fabia", "spotřeba 5,2 l/100km, objem 1.2").volume_cc == 1200


def test_bare_number_needs_engine_context():
    assert extract_fields("Auto", "cena 3500 najeto 5000 km").volume_cc is None
    assert extract_fields("Auto", "objem 1998 ccm").volume_cc == 1998
    assert extract_fields("Auto", "objem motoru 1685").volume_cc == 1685


def test_volume_out_of_plausible_range_is_dropped():
    assert extract_fields("Auto", "500 ccm").volume_cc is None
    assert extract_fields("Auto", "9999 ccm").volume_cc is None


def test_elektro_in_comfort_features_is_not_electric():
    assert extract_fields("Auto", "elektrické stahování oken, 1.6 benzin").fuel == "petrol"
    assert extract_fields("Auto", "elektro stahování oken, 1.6 TDI").fuel == "diesel"
    assert extract_fields("Tesla Model 3", "čistě elektro").fuel == "electric"
    assert extract_fields("Tesla Model 3", "elektromobil").fuel == "electric"
    assert extract_fields("Nissan Leaf", "BEV 2021").fuel == "electric"


def test_volume_with_letter_right_after_litres():
    from extract.parse import extract_fields

    assert extract_fields("Volvo V40 1.6D2 84kW", "").volume_cc == 1600
    assert extract_fields("Volvo V40 1,6D 2014", "").volume_cc == 1600
    assert extract_fields("Volvo C30 2.0D4 130kw", "").volume_cc == 2000
    assert extract_fields("Peugeot 308 1.6HDi", "").volume_cc == 1600
    # расход и дробные числа по-прежнему не объём
    assert extract_fields("spotřeba 1.6 l/100km", "").volume_cc is None
    assert extract_fields("cena 1.65", "").volume_cc is None


def test_diesel_markers_hdi_and_volvo_d():
    from extract.parse import extract_fields

    assert extract_fields("Peugeot 308 1.6 BlueHDi", "").fuel == "diesel"
    assert extract_fields("Volvo V40 1.6D2", "").fuel == "diesel"
    assert extract_fields("Volvo XC60 D5 awd", "").fuel == "diesel"
    assert extract_fields("Škoda Octavia 1.4 TSI", "").fuel == "petrol"


def test_fuel_czech_adjective_and_petrol_markers():
    from extract.parse import extract_fields

    assert extract_fields("Peugeot 5008", "Naftový motor 1.6, 88 kW").fuel == "diesel"
    assert extract_fields("Peugeot 3008 1.6 Vti", "").fuel == "petrol"
    assert extract_fields("Peugeot 5008 1.6i", "").fuel == "petrol"
    assert extract_fields("Renault Megane", "Motor 1,6 16v 81kw").fuel == "petrol"
    assert extract_fields("Škoda 1.6 TDI", "").fuel == "diesel"


def test_volume_with_space_in_thousands():
    from extract.parse import extract_fields

    assert extract_fields("Volvo V40", "Objem: 1 560 ccm, výkon 84 kW").volume_cc == 1560
    assert extract_fields("Peugeot 5008", "Objem 1 997 cm³").volume_cc == 1997
    # «560 cm³» из «1 560 cm³» не должно перебивать 1.6 из заголовка
    assert extract_fields("Peugeot 208 1.6 BlueHDi", "motor 1 560 cm³").volume_cc == 1560
    assert extract_fields("Škoda", "motor 1598 ccm").volume_cc == 1598
