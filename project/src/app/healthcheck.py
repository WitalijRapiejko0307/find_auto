from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


async def self_check() -> dict[str, Any]:
    from app import config, db, models  # noqa: F401
    from app import bot, jobs, main  # noqa: F401
    from bazos.client import BazosClient  # noqa: F401
    from extract.parse import extract_fields, translate_cs_ru  # noqa: F401
    from pricing.autogood import quote_usd  # noqa: F401

    _ = config.settings.database_url
    return {"ok": True}


def _cli() -> None:
    result = asyncio.run(self_check())
    if result.get("ok"):
        print("OK")
        raise SystemExit(0)
    print("FAIL")
    raise SystemExit(1)


if __name__ == "__main__":
    _cli()