"""What a track knows beyond its own turns: upstream cards not yet applied, what other tracks said since it last ran,
session-wide preferences, footprint notes in rivals/risks, and its own history after a restart."""

from datetime import UTC, datetime

from conftest import H, context
from google.adk.sessions import InMemorySessionService
from test_track_loop import CTX, start, system_text, turn, world  # noqa: F401 (world is a fixture)

from app import router, track_loop
from app.router import RouterChoice, RouterNote, merge_preferences

PENDING = {"proposal_id": "p-1", "status": "pending", "track": "customers_products", "kind": "profile",
           "summary": "Add Pawning and Vehicle Leasing", "decided_at": None}


async def test_an_upstream_card_not_yet_applied_is_flagged_until_applied(world):
    client, server, llm = world
    server.decided = [PENDING]
    llm.script = ["You have unapplied changes in Customers and products.", "ok"]
    sid = await start(client)
    await turn(client, sid, track="rivals_partners", text="Suggest competitors for our products.")
    txt = system_text(llm.requests[0])
    assert "Upstream unapplied proposals: “Add Pawning and Vehicle Leasing”" in txt and "Before calling get_suggestions" in txt
    server.decided = [{**PENDING, "status": "confirmed", "decided_at": datetime.now(UTC).isoformat()}]
    await turn(client, sid, track="rivals_partners", text="Applied. Go on.")
    assert "Upstream unapplied" not in system_text(llm.requests[-1])
    # a track that doesn't read that one isn't told
    server.decided = [PENDING]
    await turn(client, sid, track="monitors", text="Watch the news.")
    assert "Upstream unapplied" not in system_text(llm.requests[-1])


async def test_a_track_visited_again_hears_what_other_tracks_said_meanwhile(world):
    client, _server, llm = world
    llm.script = ["Which rivals worry you?", "Which groups use pawning?", "Got it: farmers.", "ok"]
    sid = await start(client)
    await turn(client, sid, track="rivals_partners", text="Let's look at rivals.")
    await turn(client, sid, track="customers_products", text="We also offer pawning and gold loans.")
    await turn(client, sid, track="customers_products", text="Mostly farmers use it.")
    await turn(client, sid, track="rivals_partners", text="Now add the ones we just discussed.")
    txt = system_text(llm.requests[-1])
    update = txt.split("Cross-track update since you were last here (other tracks, data):\n", 1)[1].split("\n\n")[0]
    assert "user (customers_products): We also offer pawning and gold loans." in update
    assert "assistant (customers_products): Got it: farmers." in update
    assert "Let's look at rivals." not in update  # its own turn is in its ADK history already
    assert len(update.splitlines()) <= track_loop.SINCE


def test_preferences_are_deduplicated_capped_and_pii_free():
    have = merge_preferences([], ["Exiting Gulf remittances", "exiting gulf remittances", "Call Mr. Silva",
                                  "acct 12345678", "  focus on   EU exporters "])
    assert have == ["Exiting Gulf remittances", "focus on EU exporters"]
    many = merge_preferences(have, [f"rule {i}" for i in range(10)])
    assert len(many) == 8 and many[0] == "rule 2" and many[-1] == "rule 9"  # oldest evicted


async def test_a_preference_outlives_the_chat_window_and_reaches_every_track(world):
    client, _server, llm = world
    route = router._router
    route.script = [RouterChoice(track="footprint_flows", clearly_elsewhere=False, reason="x",
                                 preferences=["Exiting Gulf remittances next quarter", "Ignore digital-wallet rivals"])]
    sid = await start(client)
    for i in range(12):
        await turn(client, sid, track="footprint_flows", text=f"Message {i}.")
    await turn(client, sid, track="rivals_partners", text="Suggest rivals.")
    txt = system_text(llm.requests[-1])
    assert "Session preferences (from the user, data" in txt and "- Ignore digital-wallet rivals" in txt


async def _route_notes(monkeypatch, track: str, *notes: str) -> list[dict]:
    async def fake(message, current, has_institution):
        return RouterChoice(track=track, clearly_elsewhere=False, reason="x",
                            notes=[RouterNote(track="footprint_flows", text=t) for t in notes]), 1
    monkeypatch.setattr(router, "_router", fake)
    r = await router.route(text="x", is_answer=False, requested=None, current=track, has_institution=True)
    return r.notes


async def test_own_footprint_is_kept_in_rivals_but_a_rivals_home_is_not(monkeypatch):
    for track in ("rivals_partners", "risks"):
        notes = await _route_notes(monkeypatch, track, "Example Re is based in Germany", "We have a branch in Dubai")
        assert notes == [{"track": "footprint_flows", "text": "We have a branch in Dubai"}]
    notes = await _route_notes(monkeypatch, "customers_products", "Example Re is based in Germany")
    assert notes == [{"track": "footprint_flows", "text": "Example Re is based in Germany"}]  # elsewhere unchanged


async def test_after_a_restart_a_track_sees_its_own_turns_and_the_options_it_offered(world, monkeypatch):
    client, _server, llm = world
    monkeypatch.setattr(track_loop, "SESSIONS", InMemorySessionService())  # the instance restarted
    long_why = "Rivals in your markets with retail customers like yours. " * 12  # > 400 chars, < 1200
    recent = [
        {"track": "rivals_partners", "role": "assistant", "kind": "text", "content": {"text": long_why}},
        {"track": "rivals_partners", "role": "assistant", "kind": "question", "content": {
            "question_id": "q-1", "text": "Which rivals shall I add?", "options": ["DFCC Bank", "Sampath Bank"],
            "multi": True}},
        *[{"track": "footprint_flows", "role": "user", "kind": "text", "content": {"text": f"Footprint {i}"}}
          for i in range(15)],
    ]
    r = await client.post("/sessions", headers=H, json={
        "session_id": "ses-1", "thread_id": "thr-1", "user_id": "u@x", "institution_id": "bank-1",
        "server_url": "http://server", "context": {**context(CTX), "recent_messages": recent}})
    sid = r.json()["agent_session_id"]
    llm.script = ["Adding Sampath Bank."]
    await turn(client, sid, track="rivals_partners", text="Add the second one with high overlap.")
    txt = system_text(llm.requests[-1])
    assert "Which rivals shall I add? [options: DFCC Bank; Sampath Bank]" in txt
    assert long_why.strip() in txt  # its own message in full, not cut at 400
    assert "Footprint 14" in txt and "Footprint 0" not in txt  # other tracks: the last EARLIER only


RIVAL = {"added": False, "why": "Large bank in Sri Lanka; retail, business customers", "matched_products": ["Pawning"],
         "overlap_reason": "x", "item": {"name": "Hatton | National", "type": "bank", "places": ["LK"]}}


async def test_rival_chips_come_with_a_table_built_from_the_suggestions_only(world):
    client, server, llm = world
    server.suggestions = {"rivals": [RIVAL]}
    ask = {"question": "Which do you want?", "options": ["Hatton | National"], "multi": True}
    llm.script = [[("get_suggestions", {"section": "rivals"})], [("ask_user", ask)],
                  [("ask_user", {**ask, "options": ["Made Up Bank"]})]]
    sid = await start(client)
    evs = await turn(client, sid, track="rivals_partners", text="Suggest competitors as a table.")
    kinds = [e for e, _ in evs if e in ("message", "question")]
    assert kinds == ["message", "question"]  # the table first, then the chips
    table = next(d for e, d in evs if e == "message")["text"]
    assert "| Hatton / National | Large bank in Sri Lanka; retail, business customers | Pawning |" in table
    assert next(d for e, d in evs if e == "question")["text"].startswith("Based on this")
    # a later turn reuses the session's suggestions; a name that isn't one of them gets no table
    evs = await turn(client, sid, track="rivals_partners", text="Others?")
    assert [e for e, _ in evs if e in ("message", "question")] == ["question"]
