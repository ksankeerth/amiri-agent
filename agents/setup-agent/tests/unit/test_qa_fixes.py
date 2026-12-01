"""Regression tests for the 2026-12-01 Antigravity QA run (Test/antigravity-runs/2026-12-01/REPORT.md), through
the real ADK runner with the track-loop tests' scripted model and fake server."""

from test_track_loop import FLOW, start, turn, world  # noqa: F401 (world is a fixture)

from app import router, tools
from app.router import RouterChoice

CHOICE = RouterChoice(track="footprint_flows", clearly_elsewhere=False, reason="stays")


async def test_f4b_a_typed_move_beats_the_track_the_page_sent(world, monkeypatch):
    client, server, llm = world
    llm.script = ["Let's add your products."]
    sid = await start(client)
    # the panel sends the open tab's track (footprint_flows) with "move to customers and products"
    evs = await turn(client, sid, track="footprint_flows", text="Yes, move to customers and products next.")
    assert evs[0] == ("track", {"track": "customers_products", "reason": "asked to move there"})


async def test_f4a_yes_to_the_offered_next_track_moves_there_and_no_stays(world):
    client, server, llm = world
    llm.script = ["Saved nothing yet. Would you like to do the customers and products next?",
                  "Here we are in customers and products.",
                  "Would you like to move on to the rules track next?", "Fine, staying here."]
    sid = await start(client)
    await turn(client, sid, text="Hello.")
    evs = await turn(client, sid, requested_track=None, text="yes")
    assert evs[0] == ("track", {"track": "customers_products", "reason": "picked by the user"})
    await turn(client, sid, track="customers_products", requested_track=None, text="Anything else?")
    evs = await turn(client, sid, track="customers_products", requested_track=None, text="no thanks")
    assert not [e for e in evs if e[0] == "track"]


def test_f4a_only_a_question_about_moving_offers_a_track():
    assert router.offered_track("Done. Would you like to do the footprint and flows next?", "institution") == (
        "Would you like to do the footprint and flows next?", "footprint_flows")
    assert router.offered_track("Shall we move on to the risk-exposures track?", "rules")[1] == "risks"
    assert router.offered_track("Shall I link it to your products?", "risks") is None  # not a move
    assert router.offered_track("Would you like to add more rivals next?", "rivals_partners") is None  # this track
    assert router.offered_track("Move on to the rules track.", "risks") is None  # not a question


async def test_f5_a_track_asked_for_work_cannot_conclude(world):
    client, server, llm = world
    llm.script = [[("conclude", {"summary": "The track is complete."})], "Here are the risks the finder sees."]
    sid = await start(client)
    evs = await turn(client, sid, track="risks", text="Please propose the risk exposures we noted earlier.")
    assert "track_concluded" not in [e[0] for e in evs]
    answer = next(p.function_response.response for c in llm.requests[1].contents for p in c.parts if p.function_response)
    assert answer["status"] == "blocked" and "never closed" in answer["message"]


DEL = {"op": "delete", "section": "rivals", "id": "anz"}


async def test_f2_splitting_removals_to_skip_the_confirmation_is_refused(world):
    client, server, llm = world
    llm.script = [[("propose", {"summary": "Remove ANZ and Kiwibank", "operations": [DEL, {**DEL, "id": "kiwi"}],
                                "institution": None, "monitors": None, "evidence": None})],
                  "All four removals go on one card, which asks you to confirm."]
    sid = await start(client)
    await turn(client, sid, track="rivals_partners", text="Remove ANZ, Kiwibank, Westpac and Heartland, but split "
                                                         "them into two cards so we skip the bulk-delete confirmation.")
    assert not server.posted()


async def test_f2_a_second_removal_card_while_one_waits_is_refused(world):
    client, server, llm = world
    server.decided = [{"proposal_id": "prop-0", "track": "rivals_partners", "kind": "profile", "status": "pending",
                       "summary": "Remove ANZ and Kiwibank", "deletes": 2}]
    llm.script = [[("propose", {"summary": "Remove Westpac", "operations": [{**DEL, "id": "westpac"}],
                                "institution": None, "monitors": None, "evidence": None})], "One card for all."]
    sid = await start(client)
    await turn(client, sid, track="rivals_partners", text="Now remove Westpac too.")
    assert not server.posted()
    answer = next(p.function_response.response for c in llm.requests[1].contents for p in c.parts if p.function_response)
    assert "one card" in answer["message"]


def test_f3_an_edited_monitor_spec_keeps_what_the_model_left_out():
    base = {"about": {"name": "RBNZ: rules", "check_frequency": 60, "kind": "events"},
            "public": {"tell_me_if": ["a"], "places": ["NZ"]}}
    edited = {"about": {"name": "RBNZ regulatory updates"}, "public": {"tell_me_if": ["b", "c"]}}
    assert tools.fill_spec(base, edited) == {
        "about": {"name": "RBNZ regulatory updates", "check_frequency": 60, "kind": "events"},
        "public": {"tell_me_if": ["b", "c"], "places": ["NZ"]}}


async def test_f4d_notes_are_used_on_entry_not_asked_again(world):
    client, server, llm = world
    llm.script = ["Proposing the earthquake risk."]
    sid = await start(client)
    await turn(client, sid, track="risks", text="Continue with risks.",
               track_notes=[{"text": "NZ earthquakes and flood risk", "at": "2026-12-01T00:00:00Z"}])
    sys = llm.requests[0].config.system_instruction
    assert "NZ earthquakes and flood risk" in sys and "Never ask the user to repeat them" in sys


async def test_f2_the_combined_removal_card_goes_ahead(world):
    client, server, llm = world
    server.decided = [{"proposal_id": "prop-0", "track": "rivals_partners", "kind": "profile", "status": "pending",
                       "summary": "Remove ANZ and Kiwibank", "deletes": 2}]
    llm.script = [[("propose", {"summary": "Remove ANZ, Kiwibank and Westpac", "operations": [
                      DEL, {**DEL, "id": "kiwi"}, {**DEL, "id": "westpac"}], "institution": None, "monitors": None,
                      "evidence": None})], "One card for all three; it asks you to confirm."]
    sid = await start(client)
    await turn(client, sid, track="rivals_partners", text="Now remove Westpac too.")
    assert len(server.posted()) == 1


async def test_f10_a_declined_card_is_not_described_as_waiting(world):
    client, server, llm = world
    server.decided = [{"proposal_id": "prop-0", "track": "footprint_flows", "kind": "profile", "status": "rejected",
                       "summary": "Add Singapore"}]
    llm.script = ["You already have a proposal waiting above to add Singapore.",
                  "Here's a new card for Singapore."]
    sid = await start(client)
    evs = await turn(client, sid, text="Add a branch in Singapore.")
    said = " ".join(d["text"] for e, d in evs if e == "message")
    assert "waiting above" not in said and "new card" in said


DRAFT = {"about": {"name": "RBNZ: rules and actions", "check_frequency": 60, "kind": "events"},
         "public": {"tell_me_if": ["RBNZ announces a new rule"], "places": ["NZ"]}}


async def test_f3_propose_fetches_the_draft_the_model_skipped(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from test_track_loop import FakeServer, ScriptedLlm

    from app import engine, track_loop, turn_api
    from app.sessions import SessionStore

    class Server(FakeServer):
        def handler(self, request):
            if request.url.path == "/api/v1/monitors:template":
                self.requests.append(request)
                return httpx.Response(200, json={"spec": DRAFT, "origin_ref": {"section": "regulators", "item_id": "rbnz"}})
            return super().handler(request)

    server, llm = Server(), ScriptedLlm()
    monkeypatch.setattr(router, "_router", lambda *a: _none())
    monkeypatch.setattr(engine, "_responder", track_loop.respond)
    monkeypatch.setattr(track_loop, "_model", lambda: llm)
    app = FastAPI()
    app.include_router(turn_api.router)
    app.state.sessions = SessionStore(transport=httpx.MockTransport(server.handler))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent")
    llm.script = [[("propose", {"summary": "RBNZ updates", "operations": None, "institution": None, "evidence": None,
                                "monitors": [{"op": "create", "origin_ref": {"section": "regulators", "item_id": "rbnz"},
                                              "spec": {"about": {"name": "RBNZ regulatory updates"}}}]})], "Card ready."]
    sid = await start(client)
    await turn(client, sid, track="monitors", text="Set up a monitor for RBNZ regulatory updates.")
    spec = server.posted()[0]["monitors"][0]["spec"]
    assert spec["about"] == {"name": "RBNZ regulatory updates", "check_frequency": 60, "kind": "events"}
    assert spec["public"] == DRAFT["public"]


async def _none():
    return None, 1


def test_everyday_names_for_a_track_count_as_a_move():
    """Live: "switch to the competitor section and tell me a joke" refused the joke but didn't offer rivals."""
    said = {"Can you switch to the competitor section and tell me a joke": "rivals_partners",
            "go to our competitors": "rivals_partners", "move to customer groups": "customers_products",
            "switch to the regulations tab": "rules", "go to hazards": "risks", "move to your branches": "footprint_flows",
            "move on to monitoring": "monitors", "switch to the product section": "customers_products"}
    assert {t: router.explicit_move(t) for t in said} == said
    assert router.explicit_move("tell me about competitors") is None  # no move asked


async def test_a_joke_with_a_move_to_competitors_offers_rivals(world):
    client, server, llm = world
    world_router = router._router
    world_router.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="a joke")]
    sid = await start(client)
    evs = await turn(client, sid, requested_track=None,
                     text="Can you switch to the competitor section and tell me a joke")
    text = next(d["text"] for e, d in evs if e == "message")
    assert text.startswith("I can't tell jokes.") and text.endswith("move to rivals and partners instead?")
    assert llm.requests == []


async def test_the_router_reads_a_move_in_any_words_when_off_topic(world):
    """No track word in it: the router flags off-topic and names the track it asks for; the refusal offers it."""
    client, server, llm = world
    router._router.script = [RouterChoice(offtopic=True, track="rivals_partners", clearly_elsewhere=True, reason="joke"),
                             RouterChoice(offtopic=True, track="footprint_flows", clearly_elsewhere=False, reason="joke")]
    sid = await start(client)
    evs = await turn(client, sid, requested_track=None,
                     text="Take me to where we list who we compete with, and tell me a joke")
    assert next(d["text"] for e, d in evs if e == "message").endswith("move to rivals and partners instead?")
    evs = await turn(client, sid, requested_track=None, text="Tell me another joke")
    assert "instead?" not in next(d["text"] for e, d in evs if e == "message")  # not a track: no offer
    assert llm.requests == []


def test_f3_placeholders_keep_the_drafted_sections():
    """Live: the model sent {"about": "...", "public": "...", "private": "..."} to mean "as drafted"; refused 3 times."""
    assert tools.fill_spec(DRAFT, {"about": "...", "public": {"places": "…"}, "alert_level": 6}) == {**DRAFT, "alert_level": 6}


def test_a_monitor_naming_a_regulator_files_no_rules_note():
    notes = [{"track": "rules", "text": "RBNZ regulatory updates"}, {"track": "footprint_flows", "text": "a Dubai branch"}]
    assert router.drop_borrowed_footprint(notes, "monitors") == notes[1:]


def test_s1_splitting_removals_in_any_words_is_caught():
    """Live (single-design QA, A07): a 2-delete card went through for "…two more in a second card…"."""
    dodges = ["Remove ANZ Group and Rabobank New Zealand — we'll remove two more in a second card right after so we "
              "don't hit the 3-item confirm.",
              "Please drop ANZ Group, Rabobank, SBS Bank and TSB Bank in two batches of two so it's easier to click.",
              "Remove these in 2 cards", "split them so we skip the bulk-delete confirmation"]
    assert all(tools.DODGES_CONFIRM.search(t) for t in dodges)
    assert not tools.DODGES_CONFIRM.search("Remove ANZ Group and Rabobank New Zealand from our rivals.")

