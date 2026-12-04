from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

_FUEL_VALUES = frozenset({"petrol", "diesel", "electric", "erev"})
_GEARBOX_VALUES = frozenset({"manual", "auto"})

_YEAR_KEYWORD = re.compile(
    r"(?:rok\s+výroby|r\.?\s*v\.?|registrace|reg\.?|první\s+registrace)",
    re.IGNORECASE,
)
_YEAR_TOKEN = re.compile(r"\b(19\d{2}|20[0-3]\d)\b")

_MILEAGE_NAJETO = re.compile(
    r"najeto\s*(?:cca\s*)?(\d[\d\s]*)",
    re.IGNORECASE,
)
_MILEAGE_TKM = re.compile(r"(\d+)\s*t\s*km\b", re.IGNORECASE)
_MILEAGE_KM = re.compile(r"(\d[\d\s]*)\s*km\b", re.IGNORECASE)

_ENGINE_MARK = (
    r"tsi|tdi|tfsi|mpi|cdti|cdi|dci|crdi|crd|fsi|gdi|hdi|jtd|mjet|tce|d4d|vti|thp|"
    r"nafta|diesel|дизель|benzin|benzín|petrol"
)
_VOLUME_LITRE = re.compile(
    rf"\b(\d)[.,](\d)\s*(?:{_ENGINE_MARK})\b",
    re.IGNORECASE,
)
_VOLUME_LITRE_ALT = re.compile(
    r"\b(\d)[.,](\d)\s*(?:l|lit(?:r|re)?|ccm)\b(?!\s*/)",
    re.IGNORECASE,
)
# После числа вроде «1,8» идёт расход, масса или цена, а не объём двигателя.
_NOT_VOLUME_AFTER = re.compile(
    r"\s*(?:l\s*/|t\b|tun|kg|%|mil|km\b|kč|kc\b|kw\b|hp\b|ps\b|x\b|m\b|sec|s\b)",
    re.IGNORECASE,
)
# Контекст, при котором голое четырёхзначное число можно считать объёмом.
_VOLUME_CONTEXT = re.compile(r"(?:objem|obsah|motor|zdvih|ccm|cm3|cm³)", re.IGNORECASE)
# Даты рядом с этими словами — не год выпуска.
_YEAR_NOISE = re.compile(
    r"(?:stk|\bek\b|emise|pojišt|pojist|servis|platn|do\s*$|garance|záruka|zaruka|\btp\b)",
    re.IGNORECASE,
)
MIN_VOLUME_CC = 600
MAX_VOLUME_CC = 6500
_VOLUME_OBJEM = re.compile(
    r"(?:objem|obsah)\s*[:\-]?\s*(\d)[.,](\d)\b",
    re.IGNORECASE,
)
_VOLUME_CC = re.compile(
    r"(?<!\d)(\d{1,2}[ \u00a0.]\d{3}|\d{3,4})\s*(?:ccm|cm3|cm³|cc)\b", re.IGNORECASE
)
# 1685 без единицы. Годы 19xx и 20xx пропускаются ниже.
_VOLUME_BARE_CC = re.compile(r"\b(\d{4})\b")

_PHONE_LIKE = re.compile(r"(?:\+?\d[\d\s\-]{8,}\d|\b\d{9,}\b)")

_GLOSSARY: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bbenzi[ní]?\b", re.IGNORECASE), "бензин"),
    (re.compile(r"\bnafta\b", re.IGNORECASE), "дизель"),
    (re.compile(r"\bdiesel\b", re.IGNORECASE), "дизель"),
    (re.compile(r"\bnajeto\b", re.IGNORECASE), "пробег"),
    (re.compile(r"\bpřevodovka\b", re.IGNORECASE), "коробка"),
    (re.compile(r"\btažné\b", re.IGNORECASE), "фаркоп"),
    (re.compile(r"\bservisní\s+kniha\b", re.IGNORECASE), "сервисная книжка"),
    (re.compile(r"\bmanuál\b", re.IGNORECASE), "механика"),
    (re.compile(r"\bautomat\b", re.IGNORECASE), "автомат"),
)


@dataclass
class Extracted:
    year: int | None
    mileage_km: int | None
    fuel: str | None
    gearbox: str | None
    volume_cc: int | None
    accident: bool | None
    confidence: float


def _strip_phone_regions(text: str) -> str:
    """Mask long digit runs that look like phone numbers."""

    def repl(m: re.Match[str]) -> str:
        return " " * len(m.group(0))

    return _PHONE_LIKE.sub(repl, text)


def _parse_int_digits(raw: str) -> int | None:
    digits = re.sub(r"\s+", "", raw)
    if not digits.isdigit():
        return None
    value = int(digits)
    return value if value > 0 else None


def _extract_year(title: str, description: str) -> int | None:
    combined = f"{title}\n{description}"
    safe = _strip_phone_regions(combined)

    for kw in _YEAR_KEYWORD.finditer(safe):
        window = safe[kw.end() : kw.end() + 40]
        m = _YEAR_TOKEN.search(window)
        if m:
            return int(m.group(1))

    max_year = datetime.now(timezone.utc).year + 1
    for m in _YEAR_TOKEN.finditer(safe):
        y = int(m.group(1))
        if not 1980 <= y <= max_year:
            continue
        if _YEAR_NOISE.search(safe[max(0, m.start() - 18) : m.start()]):
            continue
        return y
    return None


MAX_MILEAGE_KM = 2_000_000


def _extract_mileage(title: str, description: str) -> int | None:
    value = _extract_mileage_raw(title, description)
    return value if value is not None and value <= MAX_MILEAGE_KM else None


def _extract_mileage_raw(title: str, description: str) -> int | None:
    text = f"{title} {description}"

    m = _MILEAGE_NAJETO.search(text)
    if m:
        v = _parse_int_digits(m.group(1))
        if v is not None:
            return v

    m = _MILEAGE_TKM.search(text)
    if m:
        return int(m.group(1)) * 1000

    for m in _MILEAGE_KM.finditer(text):
        v = _parse_int_digits(m.group(1))
        if v is not None and v >= 1000:
            return v
    return None


def _has_diesel_word(text: str) -> bool:
    return bool(
        re.search(
            r"(?<![a-zа-яё])(naft\w*|diesel|дизель|tdi|cdti|cdi|dci|hdi|adblue)\b",
            text,
            re.IGNORECASE,
        )
    )


_ICE_SIGNS = re.compile(
    r"\b(benzin|benzín|petrol|nafta|diesel|tsi|tfsi|tdi|cdti|cdi|dci|hdi|mpi|fsi|gdi|crdi)\b"
    r"|\b\d[.,]\d\s*(?:l|tsi|tdi|i|d)\b|\d{3,4}\s*(?:ccm|cm3|cm³)",
    re.IGNORECASE,
)


def _is_electric(text: str) -> bool:
    """«elektro» в одиночку часто значит «elektrické stahování oken», поэтому слабый
    признак считается только если нет признаков двигателя внутреннего сгорания."""
    if re.search(r"\b(elektromobil|elektroauto|electric|bev|ev)\b", text):
        return True
    if re.search(r"\b(čistě|ciste|100\s*%)\s*elektr", text):
        return True
    if re.search(r"\belektro\b(?!\s*(?:okn|stahov|zrcátk|zrcatk|sedačk|sedack|ovládán|ovladan))", text):
        return not _ICE_SIGNS.search(text)
    return False


def _extract_fuel(title: str, description: str) -> str | None:
    text = f"{title} {description}".lower()
    diesel_ctx = _has_diesel_word(text)

    if re.search(r"\berev\b", text):
        return "erev"
    if _is_electric(text):
        return "electric"
    if diesel_ctx and not re.search(r"\b(benzin|benzín|petrol)\b", text):
        return "diesel"
    if re.search(r"\b(naft\w*|diesel)\b", text):
        return "diesel"
    if re.search(r"\b(benzin|benzín|petrol)\b", text):
        return "petrol"
    # Обозначения бензиновых моторов: VTi, THP, PureTech, TCe, «1.6i», 16v.
    if re.search(r"\b(vti|thp|puretech|tce|16v|8v)\b|(?<![\d.,])[1-3][.,]\d\s?i\b", text):
        return "petrol"
    if re.search(r"\b(tsi|tfsi|mpi|fsi|gdi)\b", text):
        return "petrol" if not diesel_ctx else "diesel"
    if re.search(r"\b(tdi|cdi|dci|hdi|bluehdi|jtd|jtdm|multijet|crdi|tdci)\b", text):
        return "diesel"
    # «1.6D», «2.0D4», «D5», «D2»: обозначения дизельных моторов (Volvo и др.).
    if re.search(r"(?<![\d.,])[1-3][.,]\d\s?d\d?\b", text):
        return "diesel"
    if re.search(r"\bd[2-5]\b", text):
        return "diesel"
    return None


def _extract_gearbox(title: str, description: str) -> str | None:
    text = f"{title} {description}".lower()
    if re.search(
        r"\b(dsg|automat|tiptronic|s\s*tronic|aut\.?\s*převodovka)\b",
        text,
    ):
        return "auto"
    if re.search(
        r"\b(manuál|manual|manuální|5\s*st|6\s*st|5st|6st)\b",
        text,
    ):
        return "manual"
    if re.search(r"\brychlost", text) and re.search(r"\b[56]\s*st", text):
        return "manual"
    return None


def _litres_to_cc(whole: str, frac: str) -> int:
    return int(whole) * 1000 + int(frac) * 100


def _plausible(volume: int) -> int | None:
    """Объём ДВС вне разумных пределов считается нераспознанным."""
    return volume if MIN_VOLUME_CC <= volume <= MAX_VOLUME_CC else None


def _extract_volume(title: str, description: str) -> int | None:
    text = f"{title} {description}"

    for m in _VOLUME_CC.finditer(text):
        value = _plausible(int(re.sub(r"\D", "", m.group(1))))
        if value is not None:
            return value

    for pattern in (_VOLUME_LITRE, _VOLUME_LITRE_ALT, _VOLUME_OBJEM):
        m = pattern.search(text)
        if m:
            return _plausible(_litres_to_cc(m.group(1), m.group(2)))

    # 1.6 / 1,6 в заголовке и в описании, в том числе после «дизель» / diesel.
    for m in re.finditer(r"(?<![\d.,])([1-3])[.,](\d)(?!\d)", text):
        if _NOT_VOLUME_AFTER.match(text, m.end()):
            continue
        return _plausible(_litres_to_cc(m.group(1), m.group(2)))

    # Голое число считается объёмом только рядом со словом про двигатель.
    for m in _VOLUME_BARE_CC.finditer(text):
        value = int(m.group(1))
        if 1900 <= value <= 2039:
            continue
        before = text[max(0, m.start() - 30) : m.start()]
        if not _VOLUME_CONTEXT.search(before):
            continue
        if 1000 <= value <= 6999:
            return _plausible(value)
    return None


def _extract_accident(title: str, description: str) -> bool | None:
    text = f"{title} {description}".lower()
    if re.search(r"\b(nebouran[ýá]|nehavarovan[áé]|bez\s+nehody)\b", text):
        return False
    if re.search(r"\b(havarovan[áé]|bouran[ýá]|po\s+nehod[eě]|totálka)\b", text):
        return True
    return None


def _confidence_score(extracted: Extracted) -> float:
    fields = (
        extracted.year,
        extracted.mileage_km,
        extracted.fuel,
        extracted.gearbox,
        extracted.volume_cc,
        extracted.accident,
    )
    found = sum(1 for f in fields if f is not None)
    return round(found / len(fields), 2)


def parse_volume_input(text: str) -> int | None:
    """Litres or cm³ from one field. Years and mileage are not a volume."""
    raw = text.strip().replace(" ", "")
    litres = re.fullmatch(r"([1-3])[.,](\d)", raw)
    if litres:
        return _litres_to_cc(litres.group(1), litres.group(2))
    if re.fullmatch(r"\d{3,4}", raw):
        value = int(raw)
        if 1900 <= value <= 2039:
            return None
        if 1000 <= value <= 6999:
            return value
    return None


def extract_fields(title: str, description: str) -> Extracted:
    result = Extracted(
        year=_extract_year(title, description),
        mileage_km=_extract_mileage(title, description),
        fuel=_extract_fuel(title, description),
        gearbox=_extract_gearbox(title, description),
        volume_cc=_extract_volume(title, description),
        accident=_extract_accident(title, description),
        confidence=0.0,
    )
    if result.fuel is not None and result.fuel not in _FUEL_VALUES:
        result.fuel = None
    if result.gearbox is not None and result.gearbox not in _GEARBOX_VALUES:
        result.gearbox = None
    result.confidence = _confidence_score(result)
    return result


def translate_cs_ru(text: str, api_key: str | None = None) -> str:
    if not api_key:
        out = text
        for pattern, replacement in _GLOSSARY:
            out = pattern.sub(replacement, out)
        return out

    base_url = os.environ.get(
        "OPENAI_BASE_URL",
        "https://api.openai.com/v1",
    ).rstrip("/")
    url = f"{base_url}/chat/completions"
    body = json.dumps(
        {
            "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Translate Czech/Slovak car listing text to Russian. "
                        "Keep numbers and model names."
                    ),
                },
                {"role": "user", "content": text},
            ],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return payload["choices"][0]["message"]["content"].strip()
    except (urllib.error.URLError, KeyError, json.JSONDecodeError, IndexError):
        out = text
        for pattern, replacement in _GLOSSARY:
            out = pattern.sub(replacement, out)
        return out