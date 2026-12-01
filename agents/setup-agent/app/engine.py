"""One turn: route the message, then let the track answer.

Events, in order: an empty `text_delta` at once (the turn has started), `track` when the track changes, `track_notes` for facts meant for other
tracks, then the track's own events (message, question, proposal, track_concluded), and
`usage` last. Nothing here raises into the stream: a failure ends the turn with an
`error` event the server shows, and the forms still work.
"""

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Callable

from google.auth.exceptions import DefaultCredentialsError
from google.genai import errors
from pydantic import BaseModel

from app import router, settings
from app.contract import (
    ErrorEv,
    MessageEv,
    Note,
    TextDeltaEv,
    TrackEv,
    TrackNotesEv,
    TurnIn,
    UsageEv,
)
from app.router import Route
from app.server_api import ServerError
from app.sessions import Session
from app.tracks import TRACKS

logger = logging.getLogger(__name__)


class Usage:
    def __init__(self) -> None:
        self.model_calls = self.input_tokens = self.output_tokens = 0


Responder = Callable[[Session, TurnIn, Route, Usage], AsyncIterator[BaseModel]]


async def not_built(s: Session, turn: TurnIn, r: Route, usage: Usage) -> AsyncIterator[BaseModel]:
    """Until the track loop exists (app/track_loop.py, next): says so instead of pretending."""
    yield MessageEv(text=f"I'm in the {TRACKS[r.track].label} track, but its conversation isn't built yet. "
                         "The forms on this page do everything in the meantime.")


_responder: Responder = not_built


def set_responder(fn: Responder) -> None:
    global _responder
    _responder = fn


# A short reply is made only of these words ("ok sure", "yes move", "sure, let's do it", "no thanks"), with at least one
# answering word; any other word ("yes tell me a joke", "sure, add Kerala") makes it a message for the router.
ANSWER_WORDS = frozenset("yes yeah yep yup y no nope n ok okay sure please go move proceed continue switch correct right "
                         "agreed fine good great perfect all both none neither later skip lets let's".split())
FILLER_WORDS = frozenset("thanks thank you ahead do it that there sounds of them not now let us to then".split())
DECLINE_WORDS = frozenset("no nope n not later skip neither none".split())  # a short reply that turns an offer down
SHORT_REPLY = re.compile(r"[a-z' ,.!?]+", re.I)


def is_short_reply(text: str | None) -> bool:
    """A pure short yes/no/ok/both/none reply (never a longer sentence starting with 'please ...' or 'sure ...')."""
    text = (text or "").replace("’", "'").strip()
    if not text or len(text) > 60 or not SHORT_REPLY.fullmatch(text):
        return False
    words = re.findall(r"[a-z']+", text.lower())
    return bool(words) and set(words) <= ANSWER_WORDS | FILLER_WORDS and bool(set(words) & ANSWER_WORDS)


# The off-topic reply is code's, never a model's (the off-topic text reaches no model). It names what it won't do when
# code recognises the request (a fixed list, never the user's or a model's words), rotates its wording so two in a row
# don't read the same, and ends with one real next step a plain "yes" can accept: moving to the track the user also
# asked for, or the current track's next job (_turn passes the offer to the track as what was answered).
OFFTOPIC_OPENERS = (
    "That's outside what I can help with here.",
    "I can't help with that one; I'm only here to set up Amiri Agent for your institution.",
    "That's not something I can do. I only work on your institution's setup.",
    "I'll leave that one, since it isn't part of your setup.",
)
DECLINED = (  # (what the message asks for, what to say): the first match wins
    (re.compile(r"\bjokes?\b|\bfunny\b", re.I), "I can't tell jokes."),
    (re.compile(r"\bpoems?\b|\bpoetry\b|\bhaiku\b|\blimerick\b", re.I), "I can't write poems."),
    (re.compile(r"\bstor(?:y|ies)\b|\bfairy ?tale\b", re.I), "I can't write stories."),
    (re.compile(r"\bsongs?\b|\blyrics\b|\brap\b", re.I), "I can't write songs."),
    (re.compile(r"\bcode\b|\bpython\b|\bjavascript\b|\bsql\b|\bscript\b|\bprogram\b", re.I), "I can't help with code."),
    (re.compile(r"\brecipes?\b|\bcook(?:ing)?\b", re.I), "I can't help with recipes."),
    (re.compile(r"\bweather\b", re.I), "I can't check the weather."),
)
ONLY_SETUP = (
    "I only work on your institution's setup.",
    "I'm only here to set up Amiri Agent for your institution.",
    "I can only help with your institution's setup.",
)
NEXT_STEP = {
    "institution": "Want to check your name, home country, currency or type?",
    "footprint_flows": "Want to add where you operate, or the money you send and receive abroad?",
    "customers_products": "Want me to suggest products or customer groups for an institution like yours?",
    "rules": "Want me to list the regulators and sanctions that apply to you?",
    "rivals_partners": "Want me to suggest competitors from your products and footprint?",
    "risks": "Want me to run the risk finder on your profile?",
    "monitors": "Want me to draft monitors from your profile?",
    "verification": "Want me to check whether your profile is ready to go live?",
}
FIRST_STEP = "Tell me your institution's name, whether it's a bank or an insurer, and its home country to start."
ANY_STEP = "What would you like to set up next?"


def offtopic_reply(track: str | None, n: int = 0, has_institution: bool = True, text: str = "",
                   moved: str | None = None) -> tuple[str, str]:
    """The n-th refusal of the session: (the reply, the next step it offers)."""
    said = next((line for p, line in DECLINED if p.search(text or "")), None)
    lead = f"{said} {ONLY_SETUP[n % len(ONLY_SETUP)]}" if said else OFFTOPIC_OPENERS[n % len(OFFTOPIC_OPENERS)]
    if not has_institution:
        step = FIRST_STEP
    elif moved in TRACKS:
        step = f"Want me to move to {TRACKS[moved].label.lower()} instead?"
    else:
        step = NEXT_STEP.get(track or "", ANY_STEP)
    return f"{lead} {step}", step


async def run_turn(s: Session, turn: TurnIn) -> AsyncIterator[BaseModel]:
    """One turn, and one log line when it ends: the track, what it ended with, its model calls (never the text)."""
    started = time.monotonic()
    kinds: list[str] = []
    error = None
    async for ev in _turn(s, turn):
        kinds.append(ev.type)  # type: ignore[attr-defined]
        if isinstance(ev, ErrorEv):
            error = ev.code
        elif isinstance(ev, UsageEv):
            outcome = ("error " + error if error else "proposal" if "proposal" in kinds else
                       "question" if "question" in kinds else "concluded" if "track_concluded" in kinds else "reply")
            (logger.warning if error else logger.info)(
                "turn %s in %s: %s in %.1f s, %d model calls, %d+%d tokens", turn.turn_id, s.current_track or "-",
                outcome, time.monotonic() - started, ev.model_calls, ev.input_tokens, ev.output_tokens)
        yield ev


async def _turn(s: Session, turn: TurnIn) -> AsyncIterator[BaseModel]:
    usage = Usage()
    yield TextDeltaEv(text="")  # the turn has started (the first event is due within 10 s; deltas aren't stored)
    try:
        async with asyncio.timeout(settings.number("TURN_TIMEOUT_SECONDS")):
            if not (turn.text and turn.text.strip()) and not turn.answer:
                yield ErrorEv(code="empty_turn", message="A turn needs a message or an answer.")
                return
            current = turn.current_track or s.current_track
            # A short yes/no typed straight after the agent asked something answers it, like a chip would: it stays
            # in the track that asked (seen: "Yes please." routed to another track and the accept was lost).
            replying = turn.answer is not None or (s.state.get("asked") and is_short_reply(turn.text))
            typed = turn.text  # routed on what the user typed, never on the quoted offer below ("…move to rules?": no)
            # a short reply to the step an off-topic reply or the agent's closing question offered: the track hears what it
            # is answering, and a yes (not a "no thanks") moves to the track that was offered
            if (offered := s.state.pop("offered", None)) and replying and turn.answer is None:
                yes = not set(re.findall(r"[a-z']+", (turn.text or "").lower())) & DECLINE_WORDS
                turn = turn.model_copy(update={"text": f"My answer to “{offered['step']}”: {turn.text}",
                                               "requested_track": (offered["track"] if yes else None)
                                               or turn.requested_track})
            r = await router.route(text=typed, is_answer=bool(replying), requested=turn.requested_track,
                                   current=current, has_institution=turn.institution_id is not None)
            usage.model_calls += r.model_calls
            if r.changed:
                yield TrackEv(track=r.track, reason=r.reason[:300] or None)
            if r.notes:
                yield TrackNotesEv(notes=[Note(**n) for n in r.notes])
            s.current_track = r.track
            if r.preferences:  # session-wide constraints, kept past the chat window (track_loop shows them every turn)
                s.state["preferences"] = router.merge_preferences(s.state.get("preferences", []), r.preferences)
            if r.offtopic:
                n = s.state.get("refusals", 0)
                s.state["refusals"] = n + 1
                has = turn.institution_id is not None
                text, step = offtopic_reply(current, n, has, typed or "", r.moved)
                if step != ANY_STEP:
                    s.state["offered"] = {"step": step, "track": r.moved if has else None}
                    s.state["asked"] = True
                yield MessageEv(text=text)
            else:
                async for ev in _responder(s, turn, r, usage):
                    yield ev
    except TimeoutError:
        yield ErrorEv(code="turn_timeout", message="This took too long and was stopped. Try again, or a shorter message.")
    except ServerError as e:
        yield ErrorEv(code="server_unavailable", message=str(e))
    except errors.APIError as e:
        # Busy, out of quota or timed out: every model was tried (app/models.py fails over) and waiting can help.
        # Anything else (a 400: the request itself is wrong) fails at once, the same on every model, every time:
        # say so, and log it, so it gets fixed rather than retried.
        if e.code in (408, 429) or (e.code or 0) >= 500:
            why = "out of quota" if e.code == 429 else "busy"
            yield ErrorEv(code="models_busy", message=f"The models are {why} right now. Try again in a minute; the forms still work.")
        else:
            logger.error("turn %s: the model refused the request (%s): %s", turn.turn_id, e.code, str(e)[:500])
            yield ErrorEv(code="model_request_failed",
                          message=f"Something went wrong on our side (model error {e.code}); trying again won't help. The forms still work.")
    except DefaultCredentialsError:
        yield ErrorEv(code="models_unavailable", message="The setup agent has no model credentials (GEMINI_API_KEY or "
                                                         "Vertex AI). The forms still work.")
    except Exception as e:  # never a broken stream
        logger.exception("turn %s failed", turn.turn_id)
        yield ErrorEv(code="agent_failed", message=f"The setup agent failed ({type(e).__name__}).")
    finally:
        s.turns += 1
    yield UsageEv(model_calls=usage.model_calls, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens)
