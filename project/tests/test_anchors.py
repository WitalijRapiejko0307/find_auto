import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app.jobs import merge_anchors, parse_anchor_ids


def test_merge_anchors_prefers_new_then_fills_from_old():
    assert merge_anchors([10, 11], [1, 2, 3]) == [10, 11, 1]
    assert merge_anchors([10, 11, 12, 13], [1, 2, 3]) == [10, 11, 12]
    assert merge_anchors([], [1, 2, 3]) == [1, 2, 3]


def test_parse_anchor_ids():
    assert parse_anchor_ids("10,11,12,13") == [10, 11, 12]
    assert parse_anchor_ids(None) == []
