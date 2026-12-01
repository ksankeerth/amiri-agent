"""The contract's endpoints and the routing rules, with a scripted router (no model)."""

import pytest
from conftest import H, start, turn

from app.contract import EVENT
from app.engine import DECLINED, NEXT_STEP, OFFTOPIC_OPENERS
from app.router import RouterChoice, RouterNote

REFUSALS = (*OFFTOPIC_OPENERS, *(line for _, line in DECLINED))


def kinds(evs):
    return [e for e, _ in evs if e != "text_delta"]


def real(evs):
    return [(e, d) for e, d in evs if e != "text_delta"]


def valid(evs):
    for e, d in evs:
        if e != "done":
            EVENT.validate_python({**d, "type": e})


async def test_session_and_contract_header(client):
    r = await client.post("/sessions", headers=H, json={"bogus": 1})
    assert r.status_code == 422
    sid = await start(client)
    r = await client.post(f"/sessions/{sid}/turns", headers=H, json={"bogus": True})
    assert r.status_code == 422
    r = await client.post("/sessions/nope/turns", headers=H, json={
        "turn_id": "t", "session_id": "s", "thread_id": "t", "institution_id": None, "user_id": "u",
        "text": "hi", "current_track": None, "profile_version": None})
    assert r.status_code == 404 and r.headers["X-Amiri-Contract"] == "1.0" and r.json()["code"] == "not_found"


async def test_first_setup_goes_to_the_institution_and_keeps_notes(client, scripted):
    sid = await start(client)
    scripted.script = [RouterChoice(track="customers_products", clearly_elsewhere=True, reason="customers",
                                    notes=[RouterNote(track="customers_products", text="farmers and estate workers"),
                                           RouterNote(track="nonsense", text="dropped")])]
    evs = await turn(client, sid, text="Most of our customers are farmers and estate workers.")
    valid(evs)
    assert evs[0] == ("text_delta", {"text": ""})
    assert real(evs)[0] == ("track", {"track": "institution", "reason": "first setup: the institution comes first"})
    assert ("track_notes", {"notes": [{"track": "customers_products", "text": "farmers and estate workers"}]}) in evs
    assert kinds(evs)[-2:] == ["usage", "done"] and "message" in kinds(evs)
    assert scripted.calls[0][2] is False  # the router is told there's no institution


async def test_a_picked_track_honors_track_and_skips_model_only_for_continue(client, scripted):
    sid = await start(client, "bank-1")
    # Internal UI auto-advance skips the router model
    evs = await turn(client, sid, "bank-1", text="Continue with risks.", requested_track="risks")
    assert real(evs)[0][1]["track"] == "risks" and scripted.calls == []
    # User-typed message on a picked track still screens via the router, then honors the picked track
    scripted.script = [RouterChoice(track="risks", clearly_elsewhere=False, reason="on topic")]
    evs = await turn(client, sid, "bank-1", text="Let's look at risks.", requested_track="risks", current_track="risks")
    assert "track" not in kinds(evs) and len(scripted.calls) == 1  # no change, no track event, but screened


async def test_sticky_unless_clearly_elsewhere(client, scripted):
    sid = await start(client, "bank-1")
    scripted.script = [RouterChoice(track="rules", clearly_elsewhere=False, reason="maybe rules")]
    evs = await turn(client, sid, "bank-1", text="And the central bank?", current_track="risks")
    assert "track" not in kinds(evs)
    scripted.script = [RouterChoice(track="rules", clearly_elsewhere=True, reason="regulators")]
    evs = await turn(client, sid, "bank-1", text="Who regulates us?", current_track="risks")
    assert real(evs)[0] == ("track", {"track": "rules", "reason": "regulators"})


async def test_off_topic_gets_a_redirect_and_keeps_the_track(client, scripted):
    sid = await start(client, "bank-1")
    scripted.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="a poem")]
    evs = await turn(client, sid, "bank-1", text="Write me a poem about the sea.", current_track="risks")
    assert "track" not in kinds(evs) and "proposal" not in kinds(evs)
    msg = next(d for e, d in evs if e == "message")["text"]
    assert msg.startswith("I can't write poems.") and msg.endswith(NEXT_STEP["risks"])


async def test_router_down_stays_in_the_current_track(client, scripted):
    sid = await start(client, "bank-1")
    scripted.script = [None]
    evs = await turn(client, sid, "bank-1", text="Something", current_track="rules")
    assert "track" not in kinds(evs) and "message" in kinds(evs)


async def test_an_answer_stays_in_its_track_and_an_empty_turn_is_an_error(client, scripted):
    sid = await start(client, "bank-1")
    evs = await turn(client, sid, "bank-1", answer={"question_id": "q1", "options": ["Yes"]}, current_track="rules")
    assert "track" not in kinds(evs) and scripted.calls == []
    evs = await turn(client, sid, "bank-1", current_track="rules")
    assert real(evs)[0] == ("error", {"code": "empty_turn", "message": "A turn needs a message or an answer."})


async def test_a_failure_ends_the_turn_with_an_error_event(client, monkeypatch):
    from app import engine

    async def broken(s, turn, r, usage):
        raise RuntimeError("boom")
        yield  # an async generator

    monkeypatch.setattr(engine, "_responder", broken)
    sid = await start(client, "bank-1")
    evs = await turn(client, sid, "bank-1", text="hi", requested_track="risks")
    valid(evs)
    assert ("error", {"code": "agent_failed", "message": "The setup agent failed (RuntimeError)."}) in evs
    assert kinds(evs)[-2:] == ["usage", "done"]


@pytest.mark.parametrize("status, code", [(429, "models_busy"), (503, "models_busy"), (400, "model_request_failed")])
async def test_model_errors_say_whether_trying_again_helps(client, monkeypatch, status, code):
    from google.genai import errors

    from app import engine

    async def refused(s, turn, r, usage):
        raise errors.APIError(status, {"error": {"code": status, "message": "nope", "status": "X"}})
        yield

    monkeypatch.setattr(engine, "_responder", refused)
    sid = await start(client, "bank-1")
    evs = await turn(client, sid, "bank-1", text="hi", requested_track="risks")
    valid(evs)
    err = next(d for e, d in evs if e == "error")
    assert err["code"] == code
    assert ("Try again" in err["message"]) == (code == "models_busy")


async def test_no_credentials_is_said_plainly(client, monkeypatch):
    from google.auth.exceptions import DefaultCredentialsError

    from app import engine

    async def no_key(s, turn, r, usage):
        raise DefaultCredentialsError("no credentials")
        yield

    monkeypatch.setattr(engine, "_responder", no_key)
    sid = await start(client, "bank-1")
    evs = await turn(client, sid, "bank-1", text="hi", requested_track="risks")
    assert next(d for e, d in evs if e == "error")["code"] == "models_unavailable"


async def test_an_explicit_move_switches_without_the_model_agreeing(client, scripted):
    sid = await start(client, "bank-1")
    scripted.script = [RouterChoice(track="rivals_partners", clearly_elsewhere=False, reason="stays")]
    evs = await turn(client, sid, "bank-1", text="Yes, please proceed to risks and propose them.",
                     current_track="rivals_partners")
    assert real(evs)[0] == ("track", {"track": "risks", "reason": "asked to move there"})
    scripted.script = [RouterChoice(track="rivals_partners", clearly_elsewhere=False, reason="stays")]
    evs = await turn(client, sid, "bank-1", text="Our expats send money home to Indonesia.",
                     current_track="rivals_partners")
    assert "track" not in kinds(evs)



async def test_naming_a_tracks_job_moves_there(client, scripted):
    sid = await start(client, "bank-1")
    for text, want in [("Please verify the full profile now.", "verification"),
                       ("Please re-run the risk check now.", "risks")]:
        scripted.script = [RouterChoice(track="rivals_partners", clearly_elsewhere=False, reason="stays")]
        evs = await turn(client, sid, "bank-1", text=text, current_track="rivals_partners")
        assert real(evs)[0] == ("track", {"track": want, "reason": "asked to move there"})


async def test_a_move_wins_over_reading_a_yes_as_the_answer(scripted):
    from app import router

    for text, want in [("Yes, let's move on to customers and products.", "customers_products"),
                       ("Please verify the profile.", "verification")]:
        scripted.script = [RouterChoice(track="footprint_flows", clearly_elsewhere=False, reason="stays")]
        r = await router.route(text=text, is_answer=True, requested=None, current="footprint_flows", has_institution=True)
        assert (r.track, r.offtopic) == (want, False)
    r = await router.route(text="Yes please.", is_answer=True, requested=None, current="rules", has_institution=True)
    assert (r.track, r.model_calls) == ("rules", 0)


async def test_settlement_and_regulator_notes_go_to_rules(client, scripted):
    from app.router import RouterNote

    sid = await start(client, "bank-1")
    scripted.script = [RouterChoice(track="rules", clearly_elsewhere=True, reason="currencies", notes=[
        RouterNote(track="footprint_flows", text="settle in USD and AUD"),
        RouterNote(track="footprint_flows", text="remittances to Fiji")])]
    evs = await turn(client, sid, "bank-1", text="We settle in USD and AUD; remittances go to Fiji.",
                     current_track="footprint_flows")
    notes = next(d["notes"] for e, d in evs if e == "track_notes")
    assert notes == [{"track": "footprint_flows", "text": "remittances to Fiji"}]  # the rules note was the chosen track's


async def test_a_place_said_in_rivals_is_not_a_footprint_note(client, scripted):
    from app.router import RouterNote

    sid = await start(client, "bank-1")
    scripted.script = [RouterChoice(track="rivals_partners", clearly_elsewhere=True, reason="partner", notes=[
        RouterNote(track="footprint_flows", text="Example Re is based in Germany")])]
    evs = await turn(client, sid, "bank-1", text="Add Example Re, a reinsurer in Germany.", current_track="rules")
    assert "track_notes" not in kinds(evs)


async def test_guardrail_ec1_requested_track_still_blocks_offtopic(client, scripted):
    sid = await start(client, "bank-1")
    scripted.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="joke")]
    evs = await turn(client, sid, "bank-1", text="tell me a joke", requested_track="risks", current_track="rivals_partners")
    assert "track" not in kinds(evs) and len(scripted.calls) == 1
    msg = next(d for e, d in evs if e == "message")["text"]
    assert msg.startswith(REFUSALS)


async def test_guardrail_ec2_short_reply_prefix_does_not_bypass_offtopic(client, scripted):
    from app.engine import is_short_reply

    assert not is_short_reply("please tell me a joke")
    assert not is_short_reply("sure, tell me a joke")
    assert not is_short_reply("yes tell me a joke")
    assert is_short_reply("Yes please.") and is_short_reply("Both, thanks!") and is_short_reply("no")
    # wider yeses, still only answering words
    for said in ("ok sure", "yes move", "okay go ahead", "sure, let's do it", "Yes, move there please", "no thanks",
                 "go ahead then", "ok let’s go"):
        assert is_short_reply(said), said
    for said in ("sure, add Kerala", "yes move to risks and write a poem", "ok 42", "no, we also lend to farmers"):
        assert not is_short_reply(said), said

    sid = await start(client, "bank-1", current="rivals_partners")
    # Even if the previous turn left s.state["asked"] = True, "please tell me a joke" must hit the router
    scripted.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="joke")]
    evs = await turn(client, sid, "bank-1", text="please tell me a joke", current_track="rivals_partners")
    assert len(scripted.calls) == 1
    msg = next(d for e, d in evs if e == "message")["text"]
    assert msg.startswith(REFUSALS)


async def test_guardrail_ec3_explicit_move_with_offtopic_is_blocked(client, scripted):
    sid = await start(client, "bank-1")
    scripted.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="joke")]
    evs = await turn(client, sid, "bank-1", text="move to rivals and tell me a joke", current_track="risks")
    assert "track" not in kinds(evs) and len(scripted.calls) == 1
    msg = next(d for e, d in evs if e == "message")["text"]
    assert msg.startswith("I can't tell jokes.") and msg.endswith("Want me to move to rivals and partners instead?")
    # "yes" takes up the move, without a joke
    evs = await turn(client, sid, "bank-1", text="Yes", current_track="risks")
    assert ("track", {"track": "rivals_partners", "reason": "picked by the user"}) in real(evs)
    assert len(scripted.calls) == 1


async def test_guardrail_ec4_first_setup_blocks_offtopic_before_institution(client, scripted):
    sid = await start(client)
    scripted.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="joke")]
    evs = await turn(client, sid, text="tell me a joke")
    assert "track" not in kinds(evs) and len(scripted.calls) == 1
    msg = next(d for e, d in evs if e == "message")["text"]
    assert msg.startswith(REFUSALS)


async def test_guardrail_ec5_router_failure_has_track_agent_defense_in_depth(client, scripted):
    from app.track_loop import RULES

    sid = await start(client, "bank-1")
    scripted.script = [None]
    evs = await turn(client, sid, "bank-1", text="tell me a joke", current_track="rivals_partners")
    assert "track" not in kinds(evs) and "message" in kinds(evs)
    assert "Stay strictly on topic" in RULES and "jokes" in RULES


async def test_refusals_rotate_and_a_yes_takes_up_the_offered_next_step(client, scripted, monkeypatch):
    from app import engine
    from app.contract import MessageEv

    heard: list[tuple[str, str]] = []

    async def responder(s, t, r, usage):
        heard.append((r.track, t.text))
        yield MessageEv(text="ok")

    monkeypatch.setattr(engine, "_responder", responder)
    sid = await start(client, "bank-1", current="rivals_partners")
    said = []
    for _ in range(2):
        scripted.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="joke")]
        evs = await turn(client, sid, "bank-1", text="tell me a joke", current_track="rivals_partners")
        said.append(next(d for e, d in evs if e == "message")["text"])
    assert said[0] != said[1] and all(NEXT_STEP["rivals_partners"] in m for m in said)
    assert heard == []  # no model saw the joke
    calls = len(scripted.calls)
    await turn(client, sid, "bank-1", text="Yes please.", current_track="rivals_partners")
    assert len(scripted.calls) == calls  # a reply to the offer, not routed again
    assert heard == [("rivals_partners", f"My answer to “{NEXT_STEP['rivals_partners']}”: Yes please.")]


async def test_a_refusal_before_the_institution_exists_asks_for_it(client, scripted):
    from app.engine import FIRST_STEP

    sid = await start(client)
    scripted.script = [RouterChoice(track="offtopic", clearly_elsewhere=True, reason="joke")]
    evs = await turn(client, sid, text="tell me a joke")
    assert next(d for e, d in evs if e == "message")["text"].endswith(FIRST_STEP)
