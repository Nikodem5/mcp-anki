import random
from typing import Annotated, Any

from mcp.types import ToolAnnotations
from pydantic import Field

from ..anki import anki_request, logged_tool
from ..server import mcp


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@logged_tool
def anki_reschedule_cards(
    search_query: Annotated[
        str, Field(description="Anki search syntax selecting the cards to reschedule, e.g. 'deck:HSK4 is:due'.")
    ],
    days: Annotated[
        str,
        Field(description="Anki setDueDate syntax: '0' due today, '1!' due tomorrow and reset interval to 1 day, '3-7' a random day in that range."),
    ],
    dry_run: Annotated[
        bool,
        Field(description="Preview only when true (default). Set to false only after showing the user the query and count and getting their confirmation."),
    ] = True,
) -> dict[str, Any]:
    """Preview, or apply, a change to when every card matching an Anki search query is next due.

    This moves the cards, not the deck's limits — which is why it still works when a deck's
    daily limit can't be lowered. Typical use is spreading a backlog of due cards back out
    over the following days.

    `days` uses Anki's setDueDate syntax:
      "0"    due today
      "1!"   due tomorrow, AND reset the card's interval to 1 day
      "3-7"  a random day from 3 to 7 days out — a range is what spreads a pile out

    DESTRUCTIVE, AND NOT UNDOABLE THROUGH THIS API. It overwrites the due date of every
    matched card, turns new cards into review cards, and with a "!" suffix discards the
    interval the card had learned. The only undo is Ctrl+Z inside the Anki app, immediately,
    before anything else changes the collection. Previous due dates cannot be recovered
    afterwards.

    dry_run is True by default and writes nothing: it runs the search only and reports how
    many cards WOULD be rescheduled. Always call it that way first, show the user the query
    and the count, and call again with dry_run=False only after they confirm that exact
    query. Do not pass dry_run=False on your own initiative.

    The query is re-run when applying, so a time-sensitive query such as "is:due" can match a
    different set of cards than the preview reported if reviews happened in between.
    """
    card_ids = anki_request("findCards", query=search_query)
    if dry_run:
        return {
            "dry_run": True,
            "query": search_query,
            "days": days,
            "would_reschedule": len(card_ids),
            "note": "Nothing was changed. Call again with dry_run=false to apply.",
        }
    if not card_ids:
        return {"ok": True, "query": search_query, "rescheduled": 0}
    anki_request("setDueDate", cards=card_ids, days=days)
    return {
        "ok": True,
        "query": search_query,
        "days": days,
        "rescheduled": len(card_ids),
    }


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@logged_tool
def anki_shuffle_new_cards(
    search_query: Annotated[
        str, Field(description="Anki search syntax selecting the cards to shuffle, e.g. 'deck:Production'. Only new cards among the matches are touched.")
    ],
    dry_run: Annotated[
        bool,
        Field(description="Preview only when true (default). Set to false only after showing the user the query and count and getting their confirmation."),
    ] = True,
    limit: Annotated[
        int | None,
        Field(description="Safety cap: refuse (shuffle nothing) if more new cards than this match (default 500). Omit or pass null for the default.", ge=1, le=10000),
    ] = None,
) -> dict[str, Any]:
    """Preview, or apply, a random re-ordering of the NEW cards matching a query.

    Same effect as Anki's browser Reposition with "Randomize order": the new cards swap
    queue positions among themselves, so the order they are introduced in is shuffled. It
    uses the positions the matched cards already hold, so new cards outside the query and
    the overall length of the queue are unaffected. Cards that are not new (learning,
    review, ...) are left alone and counted in `skipped_not_new`. Suspended new cards are
    shuffled too and stay suspended.

    Typical use: a deck whose cards were added in clusters (several cards teaching the same
    chunk in a row) that should be interleaved. Cards of one note share a position and are
    split up by the shuffle. Cards added later go to the end of the queue, so re-run it after
    adding a batch. For a deck that should always be random, set "New card sort order" to
    random in the deck's Options instead.

    DESTRUCTIVE, AND NOT UNDOABLE THROUGH THIS API. The previous order is not kept.

    dry_run is True by default and writes nothing: it runs the search only and reports how
    many new cards WOULD be shuffled. Always call it that way first, show the user the query
    and the count, and call again with dry_run=False only after they confirm that exact
    query. Do not pass dry_run=False on your own initiative.
    """
    limit = 500 if limit is None else limit
    # The raw query goes to findCards so anki_request's blank / whole-collection guard applies.
    card_ids = anki_request("findCards", query=search_query)
    info = anki_request("cardsInfo", cards=card_ids) if card_ids else []
    new = sorted((c for c in info if c["type"] == 0), key=lambda c: (c["due"], c["cardId"]))
    skipped = len(card_ids) - len(new)
    if len(new) > limit:
        raise ValueError(f"{len(new)} new cards match, above limit={limit}; nothing shuffled. Narrow the query or raise limit.")
    if dry_run:
        return {
            "dry_run": True,
            "query": search_query,
            "would_shuffle": len(new),
            "skipped_not_new": skipped,
            "note": "Nothing was changed. Call again with dry_run=false to apply.",
        }
    if len(new) < 2:
        return {"ok": True, "query": search_query, "shuffled": 0, "skipped_not_new": skipped}
    positions = [c["due"] for c in new]
    order = [c["cardId"] for c in new]
    random.shuffle(order)
    new_due = dict(zip(order, positions))
    actions = [
        {"action": "setSpecificValueOfCard",
         "params": {"card": cid, "keys": ["due"], "newValues": [due], "warning_check": True}}
        for cid, due in new_due.items()
    ]
    results = anki_request("multi", actions=actions)
    failed = [r for r in results if not isinstance(r, dict) or r.get("error") or r.get("result") != [True]]
    if failed:
        raise Exception(f"{len(failed)} of {len(actions)} position writes failed; the order may be partly shuffled: {failed[0]}")
    after = {c["cardId"]: c["due"] for c in anki_request("cardsInfo", cards=list(new_due))}
    wrong = [cid for cid, due in new_due.items() if after.get(cid) != due]
    if wrong:
        raise Exception(f"{len(wrong)} cards did not take their new position (first: {wrong[0]}); the order may be partly shuffled")
    return {"ok": True, "query": search_query, "shuffled": len(new), "skipped_not_new": skipped}
