"""Import a card collection and search it locally."""
import csv
import io
import re
import time
import unicodedata
from collections import Counter
from typing import Callable, Literal

import requests
from pydantic import BaseModel, Field

from analyzer import get_roles
from models import Collection, OwnedCard
from moxfield import clean_card_name

_SCRYFALL_COLLECTION_API = "https://api.scryfall.com/cards/collection"
_HEADERS = {"User-Agent": "MTG-Deck-Helper/1.0", "Accept": "application/json"}
_BATCH_SIZE = 75        # Scryfall's maximum per request
_BATCH_DELAY = 0.5      # seconds; this endpoint allows 2 requests per second

# Header names used by Moxfield, Archidekt, ManaBox, Deckbox, Dragon Shield and TCGplayer
_NAME_HEADERS = ("simple name", "card name", "name", "card")
_QUANTITY_HEADERS = ("quantity", "count", "qty", "amount")
_SECTION_HEADERS = {
    "commander", "commanders", "mainboard", "main", "deck", "sideboard", "side", "maybeboard",
}


# --- Import ---

def _name_key(name: str) -> str:
    """Comparison key: front face only, ignoring case and accents."""
    front = name.split("//")[0].strip().lower()
    decomposed = unicodedata.normalize("NFKD", front)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def parse_collection_text(text: str) -> tuple[dict[str, int], list[str]]:
    """Read a CSV export or a '1 Card Name' list into ({name: quantity}, skipped lines)."""
    lines = [ln for ln in text.lstrip("\ufeff").splitlines() if ln.strip()]
    if lines and lines[0].strip().strip('"').lower().startswith("sep="):  # Dragon Shield
        lines = lines[1:]
    if not lines:
        raise ValueError("The collection is empty.")

    rows = _read_csv(lines)
    if rows is None:
        rows = _read_plain_list(lines)

    names: dict[str, str] = {}
    counts: Counter[str] = Counter()
    skipped: list[str] = []
    for raw, name, quantity in rows:
        if not name or quantity is None:
            skipped.append(raw)
        elif quantity > 0:
            key = _name_key(name)
            names.setdefault(key, name)
            counts[key] += quantity

    if not counts:
        raise ValueError(
            "No cards found. Use a CSV with name and quantity columns, "
            "or one card per line such as '1 Sol Ring'."
        )
    return {names[key]: n for key, n in counts.items()}, skipped


def _read_csv(lines: list[str]) -> list[tuple[str, str, int | None]] | None:
    """Rows as (raw, name, quantity), or None if the text has no recognised CSV header."""
    for delimiter in (",", ";", "\t"):
        reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
        header = [h.strip().lower() for h in next(reader)]
        name_col = next((header.index(h) for h in _NAME_HEADERS if h in header), None)
        qty_col = next((header.index(h) for h in _QUANTITY_HEADERS if h in header), None)
        if name_col is None or (qty_col is None and len(header) > 1):
            continue
        rows = []
        for row in reader:
            name = row[name_col].strip() if name_col < len(row) else ""
            if qty_col is None:
                quantity = 1
            else:
                value = row[qty_col].strip() if qty_col < len(row) else ""
                quantity = int(value) if value.isdecimal() else None
            rows.append((delimiter.join(row), name, quantity))
        return rows
    return None


def _read_plain_list(lines: list[str]) -> list[tuple[str, str, int | None]]:
    rows = []
    for line in (ln.strip() for ln in lines):
        if line.startswith("#") or line.lower().rstrip(":") in _SECTION_HEADERS:
            continue
        m = re.match(r"^(\d+)x?\s+(.+)$", line)
        rows.append((line, clean_card_name(m.group(2)), int(m.group(1))) if m else (line, "", None))
    return rows


def load_collection(
    text: str, on_progress: Callable[[float], None] | None = None
) -> Collection:
    """Parse the user's list and fill in card details from Scryfall."""
    counts, skipped = parse_collection_text(text)
    names = list(counts)
    found: dict[str, dict] = {}

    for start in range(0, len(names), _BATCH_SIZE):
        if start:
            time.sleep(_BATCH_DELAY)
        batch = names[start:start + _BATCH_SIZE]
        response = requests.post(
            _SCRYFALL_COLLECTION_API,
            json={"identifiers": [{"name": n.split("//")[0].strip()} for n in batch]},
            headers=_HEADERS,
            timeout=30,
        )
        response.raise_for_status()
        for data in response.json().get("data", []):
            found[_name_key(data["name"])] = data
        if on_progress:
            on_progress(min(start + _BATCH_SIZE, len(names)) / len(names))

    cards: list[OwnedCard] = []
    not_found: list[str] = []
    for name, quantity in counts.items():
        data = found.get(_name_key(name))
        if data:
            cards.append(_card_from_scryfall(data, quantity))
        else:
            not_found.append(name)
    cards.sort(key=lambda c: c.name)
    return Collection(cards=cards, not_found=not_found, skipped_lines=skipped)


def _card_from_scryfall(data: dict, quantity: int) -> OwnedCard:
    # Double-faced cards keep their text, cost and colours on the faces.
    faces = data.get("card_faces") or [data]
    front = faces[0]
    front_type = front.get("type_line") or data.get("type_line", "")
    oracle_text = data.get("oracle_text") or "\n//\n".join(f.get("oracle_text", "") for f in faces)
    colors = data.get("colors")
    if colors is None:
        colors = [c for c in "WUBRG" if any(c in f.get("colors", []) for f in faces)]
    power = data.get("power") or front.get("power", "")
    legal = data.get("legalities", {}).get("commander") == "legal"
    return OwnedCard(
        name=data["name"],
        quantity=quantity,
        type_line=data.get("type_line") or front_type,
        mana_cost=data.get("mana_cost") or front.get("mana_cost", ""),
        cmc=float(data.get("cmc", front.get("cmc", 0))),
        colors=colors,
        is_commander=False,
        oracle_text=oracle_text,
        color_identity=data.get("color_identity", []),
        power=power,
        toughness=data.get("toughness") or front.get("toughness", ""),
        can_be_commander=legal and _is_commander_card(front_type, oracle_text, power),
    )


def _is_commander_card(front_type: str, oracle_text: str, power: str) -> bool:
    if "can be your commander" in oracle_text.lower():
        return True
    if "Legendary" not in front_type:
        return False
    # Legendary Vehicles and Spacecraft with power/toughness are eligible too.
    return "Creature" in front_type or (
        bool(power) and ("Vehicle" in front_type or "Spacecraft" in front_type)
    )


# --- Search ---

Color = Literal["W", "U", "B", "R", "G"]
Role = Literal["ramp", "draw", "interaction"]


class CollectionQuery(BaseModel):
    """Search filters. A card must satisfy every filter that is set."""

    name: str = Field("", description="Text the card name contains")
    types_all: list[str] = Field(
        default_factory=list,
        description="Singular words that must ALL be on the type line, e.g. ['Legendary', 'Dragon']",
    )
    types_any: list[str] = Field(
        default_factory=list,
        description="At least one must be on the type line, e.g. ['Instant', 'Sorcery']",
    )
    exclude_types: list[str] = Field(
        default_factory=list, description="None of these may be on the type line"
    )
    text_all: list[str] = Field(
        default_factory=list, description="Rules-text phrases that must ALL appear. See text rules."
    )
    text_any: list[str] = Field(
        default_factory=list,
        description="At least one of these rules-text phrases must appear. See text rules.",
    )
    has_colors: list[Color] = Field(
        default_factory=list, description="The card itself must be all of these colours"
    )
    identity_within: list[Color] | None = Field(
        None,
        description="Colour identity must fit inside these colours, as when building for a "
                    "commander. Empty list means colourless only; null means no restriction.",
    )
    min_cmc: float | None = None
    max_cmc: float | None = None
    min_power: float | None = None
    max_power: float | None = None
    min_toughness: float | None = None
    max_toughness: float | None = None
    roles: list[Role] = Field(
        default_factory=list, description="Deck roles the card must ALL fill"
    )
    commanders_only: bool = Field(False, description="Only cards that can legally be a commander")


def _has_type(card: OwnedCard, type_name: str) -> bool:
    pattern = rf"(?<!\w){re.escape(type_name.strip())}(?!\w)"
    return re.search(pattern, card.type_line, re.IGNORECASE) is not None


def _has_text(card: OwnedCard, phrase: str) -> bool:
    """Case-insensitive phrase match; '*' stands for any words within one sentence."""
    pattern = r"[^.\n]*?".join(re.escape(part.strip()) for part in phrase.split("*"))
    return re.search(pattern, card.oracle_text, re.IGNORECASE) is not None


def _in_range(value: float | str, low: float | None, high: float | None) -> bool:
    if low is None and high is None:
        return True
    try:
        number = float(value)
    except ValueError:  # "*" or no power/toughness
        return False
    return (low is None or number >= low) and (high is None or number <= high)


def matches(card: OwnedCard, q: CollectionQuery) -> bool:
    return (
        _name_key(q.name) in _name_key(card.name.replace("//", " "))
        and all(_has_type(card, t) for t in q.types_all)
        and (not q.types_any or any(_has_type(card, t) for t in q.types_any))
        and not any(_has_type(card, t) for t in q.exclude_types)
        and all(_has_text(card, p) for p in q.text_all)
        and (not q.text_any or any(_has_text(card, p) for p in q.text_any))
        and set(q.has_colors) <= set(card.colors)
        and (q.identity_within is None or set(card.color_identity) <= set(q.identity_within))
        and _in_range(card.cmc, q.min_cmc, q.max_cmc)
        and _in_range(card.power, q.min_power, q.max_power)
        and _in_range(card.toughness, q.min_toughness, q.max_toughness)
        and set(q.roles) <= get_roles(card)
        and (not q.commanders_only or card.can_be_commander)
    )


def search(cards: list[OwnedCard], q: CollectionQuery) -> list[OwnedCard]:
    return [c for c in cards if matches(c, q)]


def support_count(commander: OwnedCard, cards: list[OwnedCard]) -> int:
    """How many other owned nonland cards could go in this commander's deck."""
    identity = set(commander.color_identity)
    return sum(
        1 for c in cards
        if c.name != commander.name
        and "Land" not in c.type_line
        and set(c.color_identity) <= identity
    )
