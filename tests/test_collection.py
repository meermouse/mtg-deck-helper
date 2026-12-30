from unittest.mock import MagicMock, patch

import pytest

from collection import (
    CollectionQuery, load_collection, parse_collection_text, search, support_count,
)
from models import OwnedCard


def _card(name, type_line, text="", identity=(), cmc=2.0, power="", commander=False):
    return OwnedCard(
        name=name, quantity=1, type_line=type_line, mana_cost="", cmc=cmc,
        colors=list(identity), is_commander=False, oracle_text=text,
        color_identity=list(identity), power=power, can_be_commander=commander,
    )


CARDS = [
    _card("Miirym, Sentinel Wyrm", "Legendary Creature — Dragon Spirit", "Flying, ward {2}",
          "URG", 6, "6", commander=True),
    _card("Shivan Dragon", "Creature — Dragon", "Flying\n{R}: This creature gets +1/+0.",
          "R", 6, "5"),
    _card("Divination", "Sorcery", "Draw two cards.", "U", 3),
    _card("Opt", "Instant", "Scry 1.\nDraw a card.", "U", 1),
    _card("Murder", "Instant", "Destroy target creature.", "B", 3),
    _card("Sol Ring", "Artifact", "{T}: Add {C}{C}.", "", 1),
    _card("Tarmogoyf", "Creature — Lhurgoyf", "", "G", 2, "*"),
    _card("Forest", "Basic Land — Forest", "({T}: Add {G}.)", "G", 0),
]


def _names(**filters):
    return [c.name for c in search(CARDS, CollectionQuery(**filters))]


# --- Parsing ---

@pytest.mark.parametrize("text", [
    '"Count","Tradelist Count","Name","Edition"\n"2","0","Atraxa, Praetors\' Voice","one"',
    "\ufeffName,Set code,Quantity\n\"Atraxa, Praetors' Voice\",ONE,2",
    'sep=,\nFolder Name,Quantity,Trade Quantity,Card Name\nMain,2,0,"Atraxa, Praetors\' Voice"',
    "Quantity;Name\n2;Atraxa, Praetors' Voice",
    "2 Atraxa, Praetors' Voice (ONE) 196 *F*",
    "Deck\n1 Atraxa, Praetors' Voice\n1x Atraxa, Praetors' Voice (CM2) 10",
])
def test_parse_formats(text):
    assert parse_collection_text(text) == ({"Atraxa, Praetors' Voice": 2}, [])


def test_parse_reports_unreadable_lines_and_ignores_zero_quantity():
    counts, skipped = parse_collection_text("Count,Name\n1,Opt\n0,Murder\nlots,Shock")
    assert counts == {"Opt": 1}
    assert skipped == ["lots,Shock"]


@pytest.mark.parametrize("text", ["", "  \n ", "hello world"])
def test_parse_without_cards_raises(text):
    with pytest.raises(ValueError):
        parse_collection_text(text)


# --- Scryfall ---

def _scryfall(name, type_line="Instant", **extra):
    return {"name": name, "type_line": type_line, "cmc": 1.0, "colors": [], "color_identity": [],
            "oracle_text": "", "legalities": {"commander": "legal"}, **extra}


def _load(text, data):
    response = MagicMock()
    response.json.return_value = {"data": data}
    with patch("collection.requests.post", return_value=response) as post, \
            patch("collection.time.sleep"):
        return load_collection(text), post


def test_load_batches_requests():
    text = "\n".join(f"1 Card{i}" for i in range(80))
    result, post = _load(text, [_scryfall(f"Card{i}") for i in range(80)])
    assert [len(c.kwargs["json"]["identifiers"]) for c in post.call_args_list] == [75, 5]
    assert len(result.cards) == 80


def test_load_reports_not_found_and_matches_accents():
    result, _ = _load("1 Lim-Dul's Vault\n1 Nonsense", [_scryfall("Lim-Dûl's Vault")])
    assert [c.name for c in result.cards] == ["Lim-Dûl's Vault"]
    assert result.not_found == ["Nonsense"]


def test_load_double_faced_card():
    data = _scryfall("Esika, God of the Tree // The Prismatic Bridge",
                     "Legendary Creature — God // Legendary Enchantment")
    del data["colors"], data["oracle_text"]
    data["card_faces"] = [
        {"type_line": "Legendary Creature — God", "oracle_text": "Vigilance", "colors": ["G"],
         "mana_cost": "{1}{G}{G}", "power": "1", "toughness": "4"},
        {"type_line": "Legendary Enchantment", "oracle_text": "At the beginning of your upkeep",
         "colors": ["W", "U"], "mana_cost": "{W}{U}{B}{R}{G}"},
    ]
    result, post = _load("1 Esika, God of the Tree // The Prismatic Bridge", [data])
    card = result.cards[0]
    assert post.call_args.kwargs["json"] == {"identifiers": [{"name": "Esika, God of the Tree"}]}
    assert "Vigilance" in card.oracle_text and "upkeep" in card.oracle_text
    assert (card.mana_cost, card.colors, card.power) == ("{1}{G}{G}", ["W", "U", "G"], "1")
    assert card.can_be_commander


@pytest.mark.parametrize("type_line,extra,expected", [
    ("Legendary Creature — Elf", {}, True),
    ("Creature — Elf", {}, False),
    ("Legendary Artifact", {}, False),
    ("Legendary Artifact — Vehicle", {"power": "3"}, True),
    ("Legendary Planeswalker — Teferi", {"oracle_text": "Teferi can be your commander."}, True),
    ("Legendary Creature — Elf", {"legalities": {"commander": "banned"}}, False),
])
def test_commander_eligibility(type_line, extra, expected):
    result, _ = _load("1 X", [_scryfall("X", type_line, **extra)])
    assert result.cards[0].can_be_commander is expected


# --- Search ---

@pytest.mark.parametrize("filters,expected", [
    ({"types_all": ["dragon"]}, ["Miirym, Sentinel Wyrm", "Shivan Dragon"]),
    ({"types_all": ["Legendary", "Dragon"]}, ["Miirym, Sentinel Wyrm"]),
    ({"types_all": ["Drag"]}, []),
    ({"types_any": ["Instant", "Sorcery"]}, ["Divination", "Opt", "Murder"]),
    ({"text_all": ["draw * card"]}, ["Divination", "Opt"]),
    ({"text_all": ["scry * card"]}, []),  # '*' stays within one sentence
    ({"text_any": ["ward", "destroy target"]}, ["Miirym, Sentinel Wyrm", "Murder"]),
    ({"text_all": ["{T}: Add"], "exclude_types": ["Land"]}, ["Sol Ring"]),
    ({"identity_within": ["U"]}, ["Divination", "Opt", "Sol Ring"]),
    ({"identity_within": []}, ["Sol Ring"]),
    ({"has_colors": ["R"]}, ["Miirym, Sentinel Wyrm", "Shivan Dragon"]),
    ({"min_power": 5, "max_power": 5}, ["Shivan Dragon"]),
    ({"max_power": 9, "types_all": ["Lhurgoyf"]}, []),
    ({"max_cmc": 1, "exclude_types": ["Land"]}, ["Opt", "Sol Ring"]),
    ({"roles": ["ramp"]}, ["Sol Ring"]),
    ({"roles": ["interaction"]}, ["Murder"]),
    ({"commanders_only": True}, ["Miirym, Sentinel Wyrm"]),
    ({"name": "sentinel"}, ["Miirym, Sentinel Wyrm"]),
])
def test_search(filters, expected):
    assert _names(**filters) == expected


def test_support_count_excludes_itself_lands_and_other_colours():
    assert support_count(CARDS[0], CARDS) == 5
