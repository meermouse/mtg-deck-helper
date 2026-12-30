from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from collection import CollectionQuery
from collection_ai import CollectionAnswer, QueryPlan
from models import CardPick, Collection
from tests.test_collection import CARDS


def _app(monkeypatch, key="test"):
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    app = AppTest.from_file("../app.py", default_timeout=30).run()
    assert not app.exception
    return app.sidebar.radio[0].set_value("Collection").run()


def _widget(widgets, label):
    return next(w for w in widgets if w.label == label)


def test_load_filter_and_ask(monkeypatch):
    app = _app(monkeypatch)
    app.sidebar.text_area[0].set_value("1 Opt")
    with patch("collection_page.load_collection",
               return_value=Collection(CARDS, ["Nonsense"], [])):
        _widget(app.button, "Load Collection").click().run()
    assert not app.exception
    assert len(app.dataframe[0].value) == len(CARDS)

    _widget(app.text_input, "Type line includes").set_value("Legendary Dragon").run()
    assert list(app.dataframe[0].value["Name"]) == ["Miirym, Sentinel Wyrm"]
    _widget(app.checkbox, "Can be a commander").check().run()
    assert list(app.dataframe[0].value["Cards you own in its colours"]) == [5]

    answer = CollectionAnswer(
        "Good commander?",
        QueryPlan(filters=CollectionQuery(commanders_only=True), needs_judgement=True,
                  interpretation="Commanders"),
        CARDS[:1], "Go dragons.", [CardPick(CARDS[0], "Copies dragons")], 1)
    _widget(app.text_input, "Ask about your collection").set_value("Good commander?")
    with patch("collection_page.ask_collection", return_value=answer):
        _widget(app.button, "Ask").click().run()
    assert not app.exception
    assert "Go dragons." in [m.value for m in app.markdown]


def test_load_error_is_shown(monkeypatch):
    app = _app(monkeypatch, key="")
    app.sidebar.text_area[0].set_value("hello")
    _widget(app.button, "Load Collection").click().run()
    assert not app.exception
    assert "No cards found" in app.error[0].value
