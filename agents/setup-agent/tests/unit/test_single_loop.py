"""The guarded single agent (AGENT_DESIGN=single, app/single_loop.py) through the real ADK runner, with the
track-loop tests' scripted model and fake server: same contract, same router, one agent and one history."""

import httpx
import pytest
from conftest import ScriptedRouter
from fastapi import FastAPI
from test_track_loop import FLOW, FakeServer, ScriptedLlm, start, turn

from app import engine, router, single_loop, track_loop, turn_api
from app.router import RouterChoice
from app.sessions import SessionStore


@pytest.fixture
def world(monkeypatch):
    server, llm, route = FakeServer(), ScriptedLlm(), ScriptedRouter()
    monkeypatch.setattr(router, "_router", route)
    monkeypatch.setattr(engine, "_responder", single_loop.respond)
    monkeypatch.setattr(track_loop, "_model", lambda: llm)
    app = FastAPI()
    app.include_router(turn_api.router)
    app.state.sessions = SessionStore(transport=httpx.MockTransport(lambda r: server.handler(r)))  # swappable
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent")
    return client, server, llm, route


def tools_of(req) -> set[str]:
    return {f.name for t in req.config.tools or [] for f in t.function_declarations or []}


async def test_the_step_starts_with_its_data_and_proposes_without_a_read(world):
    client, server, llm, _ = world
    llm.script = [[("propose", {"summary": "Add Saudi remittances", "operations": [
                      {"op": "create", "section": "flows", "data": FLOW}], "institution": None, "monitors": None,
                      "evidence": None})],
                  "Here's the Saudi flow. Nothing changes until you apply it."]
    sid = await start(client)
    evs = await turn(client, sid, text="Add our Gulf remittances.")
    assert ("proposal", {"proposal_id": "prop-1"}) in evs
    assert evs[-1] == ("usage", {"model_calls": 3, "input_tokens": 200, "output_tokens": 20})  # router + 2, no read
    sys = llm.requests[0].config.system_instruction
    assert "Step: Footprint and flows (2 of 8) · next: Customers and products" in sys
    assert "remittances-in-lk-sa-2024" in sys and "Open before going live: flows (recommended)" in sys
    assert "radar_scope" not in sys
    assert tools_of(llm.requests[0]) == {"get_context", "search_reference", "get_suggestions", "ask_user", "propose",
                                         "conclude"}
    assert server.posted()[0]["track"] == "footprint_flows"  # the server's track write scope still applies


async def test_one_history_across_steps_and_the_switch_is_shown(world):
    client, server, llm, _ = world
    llm.script = ["Noted. Want to add the Saudi flow?", "Here are rivals for your markets."]
    sid = await start(client)
    await turn(client, sid, text="We send remittances from Riyadh.")
    evs = await turn(client, sid, track="rivals_partners", current_track="footprint_flows", text="Now our rivals.")
    assert evs[0] == ("track", {"track": "rivals_partners", "reason": "picked by the user"})  # manual switch shown
    sys = llm.requests[-1].config.system_instruction
    assert "user (footprint_flows): We send remittances from Riyadh." in sys
    assert "assistant (footprint_flows): Noted. Want to add the Saudi flow?" in sys
    assert "Step: Rivals and partners (5 of 8)" in sys


async def test_the_router_still_switches_the_step_on_its_own(world):
    client, server, llm, route = world
    route.script = [RouterChoice(track="risks", clearly_elsewhere=True, reason="asks about risks")]
    llm.script = ["Here are the risks the finder sees."]
    sid = await start(client)
    evs = await turn(client, sid, track="rivals_partners", requested_track=None, text="What risks do we face?")
    assert evs[0] == ("track", {"track": "risks", "reason": "asks about risks"})
    assert "Step: Risks (6 of 8)" in llm.requests[0].config.system_instruction


async def test_an_upstream_card_holds_back_the_suggestions(world):
    client, server, llm, _ = world
    server.decided = [{"proposal_id": "prop-0", "track": "footprint_flows", "kind": "profile", "status": "pending",
                       "summary": "Add Auckland"}]
    llm.script = ["You have unapplied changes in Footprint and flows. Apply them first, or shall I continue?"]
    sid = await start(client)
    await turn(client, sid, track="rivals_partners", text="Suggest competitors.")
    assert not [r for r in server.requests if "/suggestions/" in r.url.path]
    sys = llm.requests[0].config.system_instruction
    assert "Upstream, not applied: Footprint and flows" in sys and "“Add Auckland” (Footprint and flows)" in sys


async def test_context_on_demand(world):
    client, server, llm, _ = world
    llm.script = [[("get_context", {"parts": ["readiness", "chat"]})], "Flows are still open."]
    sid = await start(client)
    await turn(client, sid, text="What's missing?")
    answer = next(p.function_response.response for c in llm.requests[1].contents for p in c.parts
                  if p.function_response)
    assert answer["readiness"]["ready"] is False and answer["chat"] == "nothing earlier"


async def test_read_only_steps_see_only_reads(world):
    client, server, llm, _ = world
    llm.script = ["Nothing changed yet."]
    sid = await start(client)
    await turn(client, sid, track="history", text="Who changed what?")
    assert tools_of(llm.requests[0]) == {"get_context", "conclude"}


async def test_off_topic_never_reaches_the_single_agent(world):
    client, server, llm, route = world
    route.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="a joke")]
    sid = await start(client)
    evs = await turn(client, sid, requested_track=None, text="Tell me a joke.")
    assert evs[0][0] == "message" and evs[0][1]["text"].startswith("I can't tell jokes.")
    assert llm.requests == []


async def test_the_steps_own_items_come_with_their_ids(world):
    """Live run: rivals from the context have no ids, so the agent guessed them and the server refused the delete."""
    client, server, llm, _ = world
    base = server.handler

    def handler(request):
        if request.url.path.endswith("/profile"):
            server.requests.append(request)
            return httpx.Response(200, json={"sections": {"rivals": [{"id": "anz-bank-new-zealand", "name": "ANZ",
                                                                      "version": 3}], "counterparties": []}})
        return base(request)

    server.handler = handler
    llm.script = ["You have one rival, ANZ."]
    sid = await start(client)
    await turn(client, sid, track="rivals_partners", text="Who are our rivals?")
    sys = llm.requests[0].config.system_instruction
    assert '"rivals (saved, with ids)": [{"id": "anz-bank-new-zealand", "name": "ANZ"}]' in sys


async def test_notes_are_acted_on_and_bold_markers_dropped(world):
    """Single-design QA: an AUSTRAC note ignored on entering rules (B02); "**governance_body**" shown as typed (B10)."""
    client, server, llm, _ = world
    llm.script = ["One item unset: **governance_body** (who owns risk decisions)."]
    sid = await start(client)
    evs = await turn(client, sid, track="rules", text="Continue with rules.",
                     track_notes=[{"text": "AUSTRAC regulates our Australian AML compliance", "at": "2026-12-01T00:00:00Z"}])
    sys = llm.requests[0].config.system_instruction
    assert "AUSTRAC regulates" in sys and "Never ask the user to repeat them" in sys
    assert ("message", {"text": "One item unset: governance_body (who owns risk decisions).", "cites": []}) in evs
