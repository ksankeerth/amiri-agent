"""The guarded single agent (AGENT_DESIGN=single): one agent for every step of the setup.

Same contract, same router and engine as the track design (app/engine.py): the router still switches the
step on what the user asks for, a tab or chip still picks one, and the `track` event still shows the switch.
What changes is the agent behind it:

- one conversation history for the whole chat (the session log, app/track_loop._log), shown as a window of the
  latest messages; older ones come from get_context("chat"). No per-track ADK session, no notes passed between
  tracks' histories, no "earlier"/"since" lines.
- a state card code builds every turn: what the model must never miss (the step, waiting and declined
  proposals, preferences, notes, what's still open). Code, not the model, decides it is there.
- the step's own data fetched before the model runs (its slice of the profile and its suggestions), so most
  turns need no read; anything else on demand through a few general tools.
- the same guards: the tools' checks (app/tools.py), the server's checks, and the turn's self-checks
  (track_loop.drive: nudge, phantom proposal, waiting cards).
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator

from google.adk.agents import Agent
from google.adk.tools import ToolContext
from google.genai import types
from pydantic import BaseModel

from app import settings
from app import tools as T
from app import track_loop as TL
from app.contract import MessageEv, QuestionEv, TurnIn
from app.engine import Usage
from app.guides import GUIDES, region_guide
from app.router import Route
from app.server_api import seg
from app.sessions import Session
from app.tracks import FIRST_SETUP, TRACKS, next_in_setup

WINDOW, WINDOW_CHARS = 24, 600  # the latest messages of the whole chat in every prompt
CHAT_MORE = 40  # get_context("chat"): messages before the window
IDENTITY = ("name", "institution_type", "subtype", "islamic", "country", "currency", "time_zone", "summary",
            "governance_body", "clearing_currencies", "status")
COUNTED = ("footprint", "segments", "products", "flows", "regulators", "rivals", "counterparties", "risk_exposures")
SECTIONS = ("footprint", "watch-places", "segments", "products", "flows", "regulators", "rivals", "counterparties",
            "risk-exposures")
# each step's own sections, with their ids (for update and delete: the context has none, and a live run guessed them),
# what else it reads from the context, and the suggestions it starts from: fetched before the model runs
STEP_DATA: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "institution": ((), IDENTITY, ()),
    "footprint_flows": (("footprint", "flows", "watch-places"), ("corridors",), ("flows",)),
    "customers_products": (("segments", "products"), (), ("segments", "products")),
    "rules": (("regulators",), ("clearing_currencies", "footprint"), ("regulators",)),
    "rivals_partners": (("rivals", "counterparties"), ("footprint", "products"), ("rivals",)),
    "risks": (("risk-exposures",), ("footprint", "flows", "segments", "products"), ("risk-exposures",)),
    "monitors": ((), ("risk_exposures", "regulators", "rivals", "counterparties", "flows"), ()),
    "verification": (SECTIONS, IDENTITY, ()),
}
OLD_NAMES = ("Tool names in the steps above: get_section, get_readiness, get_history and get_agent_context are "
             "get_context; search_places, get_reference and get_field_rules are search_reference.")


# ---------------------------------------------------------------- the general tools


async def get_context(parts: list[str], tool_context: ToolContext) -> dict:
    """Anything not already in your instruction, on demand (up to 6 parts per call).

    Args:
        parts: any of: institution, footprint, watch-places, segments, products, flows, regulators, rivals,
            counterparties, risk-exposures (a section's items with their ids, for update and delete);
            readiness (what's still needed before going live); history (the profile's recent changes and
            their batch ids, for undo); agent_view (what the agents read, Radar's scope); chat (the
            conversation before the recent messages you were given).

    Returns:
        status; one entry per part.
    """
    b = T.box(tool_context)
    out: dict = {"status": "ok"}
    for p in list(dict.fromkeys(parts))[:6]:
        if p == "readiness":
            out[p] = await T.get_readiness(tool_context)
        elif p == "history":
            out[p] = await T.get_history(20, tool_context)
        elif p == "agent_view":
            out[p] = await T.get_agent_context(tool_context)
        elif p == "chat":
            log = b.s.state.get("log") or []
            end = max(0, len(log) - WINDOW - 1)  # the window and this message are in the prompt already
            out[p] = [TL._line(m, WINDOW_CHARS) for m in log[max(0, end - CHAT_MORE):end]] or "nothing earlier"
        else:
            out[p] = await T.get_section(p, tool_context)
    return out


async def search_reference(kind: str, query: str, tool_context: ToolContext) -> dict:
    """Codes and reference lists from the server. Use the codes it returns; never make one up.

    Args:
        kind: place (countries, regions such as IN-KL, cities, ports, straits), country (countries only),
            field-rules (query = a section or "institution": its fields as JSON Schema), or a list:
            product-taxonomy, segment-dimensions, institution-types, currencies, time-zones, hazards, routes.
        query: the place name or the section; empty for a list.

    Returns:
        status; items (or schema).
    """
    if kind in ("place", "country"):
        return await T.search_places(query, kind == "country", tool_context)
    if kind == "field-rules":
        return await T.get_field_rules(query or "institution", tool_context)
    return await T.get_reference(kind, tool_context)


def step_tools(track: str) -> list:
    """The tools a step sees: a small general set, scoped by code."""
    if TRACKS[track].read_only:
        return [get_context, T.conclude]
    if track == "monitors":
        return [get_context, search_reference, *T.MONITOR_TOOLS, T.ask_user, T.propose, T.conclude]
    tools = [get_context, search_reference, T.ask_user, T.propose, T.conclude]
    if STEP_DATA.get(track, ((), (), ()))[2]:
        tools.insert(2, T.get_suggestions)
    if track == "verification":
        tools.insert(2, T.get_undo)
    return tools


# ---------------------------------------------------------------- what the model is given


def state_card(b: T.TurnBox, ctx: dict | None, readiness: dict | None, decided: list[str], noted: list[dict],
               upstream: list[dict]) -> str:
    """The must-know facts, built by code every turn (never left to the model to fetch)."""
    t = TRACKS[b.track]
    nxt = next_in_setup(b.track)
    step = (f"{t.label} ({FIRST_SETUP.index(b.track) + 1} of {len(FIRST_SETUP)})" if b.track in FIRST_SETUP
            else f"{t.label} (read only)")
    lines = [f"Step: {step}" + (f" · next: {TRACKS[nxt].label}" if nxt else "")]
    if ctx:
        lines.insert(0, f"Institution: {ctx.get('name')} · {ctx.get('institution_type')} · {ctx.get('country')} · "
                        f"{ctx.get('currency')} · status {ctx.get('status', '-')}")
        lines.append("Profile: " + " · ".join(f"{len(ctx.get(k) or [])} {k.replace('_', ' ')}" for k in COUNTED))
    else:
        lines.insert(0, "Institution: not created yet (this step creates it)")
    if readiness:
        open_ = [f"{c['id']} ({c['level']}): {c['message']}" for c in readiness.get("checks", []) if not c["ok"]]
        lines.append("Open before going live: " + ("; ".join(open_) if open_ else "nothing"))
    pending = b.s.state.get("pending") or []
    if not pending:
        lines.append("Waiting for the user's Apply: nothing (declined or applied cards aren't waiting)")
    else:
        lines.append("Waiting for the user's Apply, NOT saved: " + "; ".join(
            f"“{p.get('summary', '')}” ({TRACKS[p['track']].label if p.get('track') in TRACKS else p.get('track')})"
            for p in pending))
    if upstream:
        lines.append(f"Upstream, not applied: {', '.join(TRACKS[p['track']].label for p in upstream)}. Suggestions read "
                     "only SAVED items, so they weren't fetched. Before get_suggestions, tell the user plainly, naming "
                     "them, to apply those first or to say you should continue with only saved items.")
    lines += [f"Since your last turn: {d}" for d in decided]
    if prefs := b.s.state.get("preferences"):
        lines.append("Session preferences (follow unless the user changes them): " + "; ".join(prefs))
    if b.turn.track_notes:
        # live (B02): an AUSTRAC note ignored on entering rules, and the user asked for their home regulator again
        lines.append("The user already told you these for this step (noted earlier, NOT saved yet). Act on them "
                     "now: look them up and propose the ones the profile doesn't have. Never ask the user to repeat "
                     "them: " + "; ".join(n.get("text", "") for n in b.turn.track_notes))
    if noted:
        lines.append("This message also had facts for other steps, noted and NOT saved: " + "; ".join(
            f"“{n['text']}” → {TRACKS[n['track']].label}" for n in noted if n["track"] in TRACKS) +
            ". If the profile doesn't have them yet, end by offering that step next.")
    if b.turn.profile_changes:
        lines.append("Changed with the forms since your last turn: " +
                     json.dumps(b.turn.profile_changes, ensure_ascii=False, default=str)[:1500])
    return "\n".join(f"- {line}" for line in lines)


def instruction(b: T.TurnBox, ctx: dict | None, card: str, data: dict, window: list[str], region: str | None,
                guide: tuple[str, str] | None) -> str:
    """Four blocks: who and the rules; the step's skill; the state card; the data (step slice, window)."""
    t, g = TRACKS[b.track], GUIDES[b.track]
    nxt = next_in_setup(b.track)
    after = ("After a proposal, say what it does and that nothing changes until they apply it; then, if something "
             "the user asked for in this step is still to come, ask whether to do it next (name it)"
             + (f"; otherwise say that the next step is {TRACKS[nxt].label.lower()}." if nxt else "."))
    parts = [
        f"You are the setup agent of Amiri Agent, which watches the world for {TL._who(ctx)} and traces events to its "
        f"products and customers. The setup chat is one conversation that moves through steps; code switches the "
        f"step when the user asks for another or picks it. You are in the {t.label} step now.\n\n"
        + TL.RULES + f"\n- {after}",
        f"This step changes: {g.writes}.\nHow to work:\n{g.steps}\n{OLD_NAMES}",
        "State (from code, always current):\n" + card,
    ]
    if region:
        parts.append(region)
    if guide:
        parts.append(guide[1])
    if data:
        parts.append("Data for this step, fetched just now (anything else: get_context):\n" +
                     json.dumps(data, ensure_ascii=False, default=str)[:12000])
    if window:
        parts.append("The conversation so far (latest last; earlier: get_context chat):\n" + "\n".join(window))
    return "\n\n".join(parts)


async def prefetch(b: T.TurnBox, ctx: dict | None, upstream: list[dict]) -> dict:
    """The step's own sections with ids, what else it reads, and its suggestions, in parallel (suggestions held back
    while an upstream card waits); the monitors step also gets the profile items a monitor can watch."""
    own, keys, sections = STEP_DATA.get(b.track, ((), (), ()))
    data = {k: ctx[k] for k in keys if ctx and k in ctx}
    if not ctx:
        return data
    calls = {}
    if own:
        calls["profile"] = b.s.api.get(f"/api/v1/institutions/{seg(b.iid)}/profile")
    if b.track == "monitors":
        calls["candidates"] = b.s.api.get("/api/v1/monitors:draftable", institution_id=b.iid)
    for sec in sections if not upstream else ():
        calls[f"suggestions:{sec}"] = T.suggestions(b, sec)
    got = dict(zip(calls, await asyncio.gather(*calls.values())))
    if (r := got.pop("profile", None)) is not None and r.ok:
        data |= {f"{sec} (saved, with ids)": [T._strip(i) for i in r.body["sections"].get(sec, [])] for sec in own}
    if (r := got.pop("candidates", None)) is not None and r.ok:
        data["monitor candidates (section, item_id; monitor_id set = already watched)"] = r.body.get("items", [])
    data |= {k: {kk: vv for kk, vv in v.items() if kk != "status"} for k, v in got.items()}
    return data


# ---------------------------------------------------------------- the turn


async def respond(s: Session, turn: TurnIn, route: Route, usage: Usage) -> AsyncIterator[BaseModel]:
    """The step's turn; what was said goes into the one session log every step reads."""
    log = TL._log(s)
    try:
        async for ev in _respond(s, turn, route, usage, log):
            if isinstance(ev, QuestionEv):
                log.append({"track": route.track, "role": "assistant", "text": TL._said(ev.model_dump())})
            elif isinstance(ev, MessageEv):
                log.append({"track": route.track, "role": "assistant", "text": ev.text})
            yield ev
    finally:
        if (drop := len(log) - TL.LOG_MAX) > 0:
            del log[:drop]


async def _respond(s: Session, turn: TurnIn, route: Route, usage: Usage, log: list[dict]) -> AsyncIterator[BaseModel]:
    track = route.track
    (ctx, readiness), decided = await asyncio.gather(TL._fresh(s, turn.institution_id), TL._decided(s, turn.thread_id))
    s.state["institution"] = ctx
    guide = region_guide(ctx, s.context)
    began_in = s.state.setdefault("region_at_start", guide[0] if guide else None)
    region = await TL._region_line(s) if track == "institution" or not ctx else None
    b = T.TurnBox(s, turn, track)
    upstream = [p for p in s.state.get("pending") or [] if p.get("track") in TL.UPSTREAM.get(track, ())]
    data = await prefetch(b, ctx, upstream)
    window = [TL._line(m, WINDOW_CHARS) for m in log[-WINDOW:]]
    log.append({"track": track, "role": "user", "text": TL.user_message(s, turn)})
    sid = f"{s.id}.turn-{uuid.uuid4().hex[:8]}"  # history lives in the log; the ADK session holds one turn
    await TL.SESSIONS.create_session(app_name=TL.APP_NAME, user_id=turn.user_id, session_id=sid)
    agent = Agent(
        name="setup_agent", model=TL._model(),
        instruction=instruction(b, ctx, state_card(b, ctx, readiness, decided, route.notes, upstream), data, window,
                                region, guide),
        tools=step_tools(track),
        generate_content_config=types.GenerateContentConfig(temperature=settings.number("AGENT_TEMPERATURE")))
    try:
        async for ev in TL.drive(s, turn, b, agent, sid, usage, ctx, guide, began_in):
            yield ev
    finally:
        await TL.SESSIONS.delete_session(app_name=TL.APP_NAME, user_id=turn.user_id, session_id=sid)
