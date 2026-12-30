"""Answer plain-English questions about a collection.

Claude turns the question into search filters, which run locally over the whole
collection. Only questions needing judgement ("would be a good commander") send
the matching cards back to Claude to be ranked.
"""
from collections import Counter
from dataclasses import dataclass

import anthropic
from pydantic import BaseModel, Field

from ai import MODEL
from analyzer import get_roles
from collection import CollectionQuery, search, support_count
from models import CardPick, OwnedCard

MAX_CANDIDATES = 250  # cards sent for ranking; keeps cost and latency bounded

_PLAN_SYSTEM = """You translate questions about a Magic: The Gathering collection into search filters.

Text rules: phrases are matched case-insensitively against Oracle text. '*' matches any words
within one sentence, so "draw * card" covers "draw a card" and "draw two cards". Use current
Oracle wording ("enters", not "enters the battlefield"; "create * token"; "dies"). When an effect
is worded several ways, list the variants in text_any. Keywords such as "flying" are plain phrases.

Only set filters the question calls for. Prefer text phrases for a specific effect, and roles for
broad requests such as "ramp" or "removal" (interaction covers removal and counterspells).

Set needs_judgement when filters alone cannot answer, such as "good", "best", "synergy" or
"works with". Then keep the filters broad enough not to exclude good answers.
For commander questions set commanders_only."""

_RANK_SYSTEM = """You are an expert Magic: The Gathering Commander deckbuilder helping someone use
the cards they own. Answer their question by choosing from the candidate cards only, best first,
using names exactly as given. Pick at most 10, and fewer if fewer are good answers. Give each a
one or two sentence reason. For commanders, weigh how well the rest of the collection supports
them: 'support' is the number of owned nonland cards that fit their colour identity."""


class QueryPlan(BaseModel):
    filters: CollectionQuery
    needs_judgement: bool
    interpretation: str = Field(description="One short sentence saying what is being searched for")


class _Pick(BaseModel):
    card_name: str
    reason: str


class _Ranking(BaseModel):
    answer: str = Field(description="Two or three sentences answering the question")
    picks: list[_Pick]


@dataclass
class CollectionAnswer:
    question: str
    plan: QueryPlan
    matches: list[OwnedCard]
    answer: str = ""
    picks: list[CardPick] | None = None  # None when no ranking was needed
    considered: int = 0                  # how many matches Claude ranked


def _ask(client: anthropic.Anthropic, system: str, prompt: str, output_format, **kwargs):
    response = client.messages.parse(
        model=MODEL,
        max_tokens=16000,
        system=system,
        messages=[{"role": "user", "content": prompt}],
        output_format=output_format,
        **kwargs,
    )
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise ValueError(f"Claude did not return a usable answer ({response.stop_reason}).")
    return response.parsed_output


def summarise_collection(cards: list[OwnedCard]) -> str:
    """Counts that show which strategies a collection can support."""
    subtypes: Counter[str] = Counter()
    roles: Counter[str] = Counter()
    colors: Counter[str] = Counter()
    for card in cards:
        front = card.type_line.split("//")[0]
        if "Creature" in front and "—" in front:
            subtypes.update(front.split("—")[1].split())
        roles.update(get_roles(card))
        colors.update(card.colors)

    def fmt(counter: Counter[str], limit: int | None = None) -> str:
        return ", ".join(f"{k} {n}" for k, n in counter.most_common(limit)) or "none"

    return (
        f"{len(cards)} different cards\n"
        f"Colours: {fmt(colors)}\n"
        f"Roles: {fmt(roles)}\n"
        f"Most common creature types: {fmt(subtypes, 30)}"
    )


def _describe(card: OwnedCard, cards: list[OwnedCard]) -> str:
    stats = f" {card.power}/{card.toughness}" if card.power else ""
    identity = "".join(card.color_identity) or "colourless"
    support = f" | support {support_count(card, cards)}" if card.can_be_commander else ""
    text = card.oracle_text.replace("\n", " ")
    return f"- {card.name} | {card.mana_cost} | {card.type_line}{stats} | {identity}{support} | {text}"


def ask_collection(question: str, cards: list[OwnedCard], api_key: str) -> CollectionAnswer:
    client = anthropic.Anthropic(api_key=api_key)
    plan = _ask(client, _PLAN_SYSTEM, question, QueryPlan)
    found = search(cards, plan.filters)
    result = CollectionAnswer(question=question, plan=plan, matches=found)
    if not plan.needs_judgement or not found:
        return result

    candidates = found
    if len(found) > MAX_CANDIDATES:
        if plan.filters.commanders_only:
            candidates = sorted(found, key=lambda c: -support_count(c, cards))
        candidates = candidates[:MAX_CANDIDATES]

    listing = "\n".join(_describe(c, cards) for c in candidates)
    ranking = _ask(
        client,
        _RANK_SYSTEM,
        f"COLLECTION SUMMARY:\n{summarise_collection(cards)}\n\n"
        f"CANDIDATES:\n{listing}\n\nQUESTION: {question}",
        _Ranking,
        thinking={"type": "adaptive"},
    )
    by_name = {c.name.lower(): c for c in candidates}
    result.answer = ranking.answer
    result.considered = len(candidates)
    # Drop anything that is not actually an owned candidate.
    result.picks = [
        CardPick(card=by_name[p.card_name.lower()], reason=p.reason)
        for p in ranking.picks if p.card_name.lower() in by_name
    ]
    return result
