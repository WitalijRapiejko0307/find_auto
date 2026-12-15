import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app.bot import listing_notify_keyboard


def _buttons(keyboard):
    return [(b.text, b.callback_data) for row in keyboard.inline_keyboard for b in row]


def test_new_card_has_interesting_and_hide():
    assert _buttons(listing_notify_keyboard(5, 1001)) == [
        ("Интересно", "watch:1001"),
        ("Скрыть", "hide:5:1001"),
    ]


def test_repeat_card_of_watched_listing_also_has_both_buttons():
    assert _buttons(listing_notify_keyboard(0, 1001)) == [
        ("Интересно", "watch:1001"),
        ("Скрыть", "hide:0:1001"),
    ]
