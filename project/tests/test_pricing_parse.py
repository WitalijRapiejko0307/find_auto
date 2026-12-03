import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pricing.autogood import age_code, parse_usd_total


def test_parse_usd_total_nbsp():
    html = '<div class="total">13581&nbsp;$</div>'
    assert parse_usd_total(html) == 13581


def test_parse_usd_total_from_autogood_markup():
    html = (
        'href="../fpdf/invoice.php?total_usd=23379.58&total_eur=1"></a>'
        "<strong>23380</strong>&nbsp;<span class=\"calc-usa-currency\">$</span>"
    )
    assert parse_usd_total(html) == 23380


def test_age_code_2026():
    assert age_code(2024, now_year=2026) == 0
    assert age_code(2022, now_year=2026) == 1
    assert age_code(2016, now_year=2026) == 2