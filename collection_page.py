"""Streamlit page for importing and searching a collection."""
import streamlit as st

from collection import CollectionQuery, load_collection, search, support_count
from collection_ai import CollectionAnswer, ask_collection
from models import Collection, OwnedCard

_COLORS = {"White": "W", "Blue": "U", "Black": "B", "Red": "R", "Green": "G"}
_TYPES = ["Creature", "Planeswalker", "Instant", "Sorcery", "Artifact", "Enchantment", "Land"]


def _render_import() -> None:
    with st.sidebar:
        upload = st.file_uploader(
            "Collection export", type=["csv", "txt"],
            help="CSV exports with name and quantity columns, such as Moxfield, Archidekt, "
                 "ManaBox or Deckbox.",
        )
        pasted = st.text_area("— or paste a list —", placeholder="1 Sol Ring\n4 Llanowar Elves")
        if st.button("Load Collection", type="primary", use_container_width=True):
            if not upload and not pasted.strip():
                st.warning("Upload a file or paste a list first.")
                return
            bar = st.progress(0.0, "Looking up cards on Scryfall...")
            try:
                text = upload.getvalue().decode("utf-8-sig") if upload else pasted
                st.session_state.collection = load_collection(
                    text, lambda done: bar.progress(done, "Looking up cards on Scryfall...")
                )
                st.session_state.pop("collection_answer", None)
            except Exception as exc:
                st.error(f"Could not load the collection: {exc}")
            finally:
                bar.empty()


def _render_cards(cards: list[OwnedCard], owned: list[OwnedCard], show_support: bool) -> None:
    st.caption(f"{len(cards)} different cards, {sum(c.quantity for c in cards)} copies")
    if not cards:
        return
    rows = []
    for c in cards:
        row = {
            "Name": c.name, "Qty": c.quantity, "Type": c.type_line, "Cost": c.mana_cost,
            "MV": c.cmc, "Identity": "".join(c.color_identity) or "C",
        }
        if show_support:
            row["Cards you own in its colours"] = support_count(c, owned)
        row["Text"] = c.oracle_text
        rows.append(row)
    if show_support:
        rows.sort(key=lambda r: -r["Cards you own in its colours"])
    st.dataframe(rows, use_container_width=True, hide_index=True)


def _render_filters(cards: list[OwnedCard]) -> None:
    col1, col2, col3 = st.columns(3)
    name = col1.text_input("Name contains")
    subtype = col2.text_input("Type line includes", placeholder="Legendary Dragon")
    text = col3.text_input(
        "Rules text includes", placeholder="draw * card",
        help="Use * for any words in the same sentence: 'draw * card' finds 'draw two cards'.",
    )
    types = col1.multiselect("Card type (any of)", _TYPES)
    roles = col2.multiselect("Role", ["ramp", "draw", "interaction"])
    identity = col3.multiselect("Fits a deck in these colours", list(_COLORS))
    low, high = col1.slider("Mana value", 0, 16, (0, 16))
    commanders = col2.checkbox("Can be a commander")

    query = CollectionQuery(
        name=name.strip(),
        types_all=subtype.split(),
        types_any=types,
        text_all=[text.strip()] if text.strip() else [],
        roles=roles,
        identity_within=[_COLORS[c] for c in identity] if identity else None,
        min_cmc=low or None,
        max_cmc=high if high < 16 else None,
        commanders_only=commanders,
    )
    _render_cards(search(cards, query), cards, commanders)


def _render_ask(cards: list[OwnedCard], api_key: str) -> None:
    if not api_key:
        st.warning(
            "Asking questions needs an Anthropic API key. Set `ANTHROPIC_API_KEY` in your `.env` "
            "file or Streamlit secrets. The Filters tab works without one."
        )
        return

    with st.form("ask_collection"):
        question = st.text_input(
            "Ask about your collection",
            placeholder="Which of my cards would be a good commander?",
        )
        submitted = st.form_submit_button("Ask", type="primary")
    if submitted and question.strip():
        st.session_state.pop("collection_answer", None)
        with st.spinner("Searching your collection..."):
            try:
                st.session_state.collection_answer = ask_collection(
                    question.strip(), cards, api_key
                )
            except Exception as exc:
                st.error(f"Could not answer that: {exc}")

    result: CollectionAnswer | None = st.session_state.get("collection_answer")
    if not result:
        return

    st.markdown(f"**{result.question}**")
    st.caption(result.plan.interpretation)
    with st.expander("Filters used"):
        st.json(result.plan.filters.model_dump(exclude_defaults=True))

    if result.picks is not None:
        st.write(result.answer)
        if result.considered < len(result.matches):
            st.info(
                f"{len(result.matches)} cards matched, but only {result.considered} were ranked. "
                "Ask something narrower to cover the rest."
            )
        for pick in result.picks:
            with st.container(border=True):
                st.markdown(f"**{pick.card.name}** `{pick.card.mana_cost}`")
                st.caption(pick.card.type_line)
                st.write(pick.reason)
        st.subheader("All matches")
    _render_cards(result.matches, cards, result.plan.filters.commanders_only)


def render_collection_page(api_key: str) -> None:
    _render_import()
    collection: Collection | None = st.session_state.get("collection")
    if not collection:
        st.markdown("## Search your collection")
        st.markdown("Upload a collection export in the sidebar, or paste a list of cards.")
        return

    st.markdown("## Your collection")
    for label, items in (
        ("cards were not found on Scryfall", collection.not_found),
        ("lines could not be read", collection.skipped_lines),
    ):
        if items:
            with st.expander(f"⚠️ {len(items)} {label}"):
                st.text("\n".join(items))

    filters_tab, ask_tab = st.tabs(["🔎 Filters", "✨ Ask"])
    with filters_tab:
        _render_filters(collection.cards)
    with ask_tab:
        _render_ask(collection.cards, api_key)
