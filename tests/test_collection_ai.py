from unittest.mock import MagicMock, patch

import pytest

import collection_ai
from collection import CollectionQuery
from collection_ai import QueryPlan, _Pick, _Ranking, ask_collection
from tests.test_collection import CARDS, _card


def _response(parsed, stop_reason="end_turn"):
    return MagicMock(parsed_output=parsed, stop_reason=stop_reason)


def _ask(cards, *responses):
    client = MagicMock()
    client.messages.parse.side_effect = responses
    with patch("collection_ai.anthropic.Anthropic", return_value=client):
        return ask_collection("question", cards, "key"), client.messages.parse


def _plan(judge, **filters):
    return _response(QueryPlan(
        filters=CollectionQuery(**filters), needs_judgement=judge, interpretation="x"))


def test_factual_question_uses_one_call():
    result, parse = _ask(CARDS, _plan(False, types_all=["Dragon"]))
    assert len(result.matches) == 2
    assert result.picks is None
    assert parse.call_count == 1


def test_judgement_question_ranks_and_drops_unowned_cards():
    ranking = _Ranking(answer="Dragons.", picks=[
        _Pick(card_name="Miirym, Sentinel Wyrm", reason="Dragons"),
        _Pick(card_name="The Ur-Dragon", reason="Not owned"),
    ])
    result, parse = _ask(CARDS, _plan(True, commanders_only=True), _response(ranking))
    assert [p.card.name for p in result.picks] == ["Miirym, Sentinel Wyrm"]
    prompt = parse.call_args.kwargs["messages"][0]["content"]
    assert "support 5" in prompt
    assert "Shivan Dragon" not in prompt  # not a candidate


def test_no_matches_skips_ranking():
    result, parse = _ask(CARDS, _plan(True, types_all=["Goblin"]))
    assert result.matches == [] and parse.call_count == 1


def test_candidate_cap_is_reported(monkeypatch):
    monkeypatch.setattr(collection_ai, "MAX_CANDIDATES", 2)
    cards = [_card(f"C{i}", "Creature — Elf") for i in range(5)]
    result, _ = _ask(cards, _plan(True), _response(_Ranking(answer="", picks=[])))
    assert (result.considered, len(result.matches)) == (2, 5)


def test_unusable_response_raises():
    with pytest.raises(ValueError, match="refusal"):
        _ask(CARDS, _response(None, "refusal"))
