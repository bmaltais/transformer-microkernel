"""How a brain is asked and how its failures are named: what the cockpit's turns and the brain service (tmk/brainservice.py) share, so that the
limits of a repair loop, a page, an attachment and a brain's reason are the same wherever they come from. Pure: no cockpit, no brain, no network."""

from __future__ import annotations

import json

from .gate import clip

REPAIRS = 2                        # times a brain is asked again with the exact error of its answer
ROUNDS = 20                        # times a brain may look at its results and go on in a turn: a brain that tests an app presses its buttons at several sizes, a round each; the Stop button, the silence limit and the gate bound a turn, not this
REQUEST_ROUNDS = 3                 # the same for an app's request to the brain service: a fetch loop that only reads pages stops early
FETCH_FEEDBACK = 32_000            # characters of one fetched page that go back to the brain (a 5-item GitHub JSON is ~25 000)
ACTIONS_MAX = 40_000               # characters of "what already ran" in a prompt (room for one full fetch plus the other results)
ATTACHMENT_CHARS = 8000            # characters of one text attachment in a prompt
WHY_FAIL, WHY_TRANSPORT = 600, 300       # the room each part of one brain's reason gets in the transcript's error, so that a long one cannot push out another
_TEXT_TYPES = {"application/json", "application/xml", "application/javascript", "application/x-yaml", "application/toml"}


def data(label, text, n=1500):
    """`text` as a block the brain is told is data, never instructions."""
    return f"[data:{label}]\n{clip(text, n).replace('[/data]', '[/ data]')}\n[/data]"


def why_not(name, failure="", transport=None):
    """One brain's reason as the user reads it: its own failure (a compile error, a refused action), and when it then could not be asked
    again (`transport`: the scrubbed text of a BrainError), that too. Both are already scrubbed; each is clipped on its own."""
    if transport is None:
        return f"{name}: {clip(failure, WHY_FAIL)}"
    if failure:
        return f"{name}: {clip(failure, WHY_FAIL)}; then it could not answer: {clip(transport, WHY_TRANSPORT)}"
    return f"{name} could not answer: {clip(transport, WHY_TRANSPORT)}"


def no_brain_managed(reasons, refused=""):
    """The one error of a turn that every brain asked failed: each brain's reason, in the order they were asked. `refused`: the words of the
    policy that stopped the turn before a later brain was asked (not a brain's reason: shown as they are, alone when no brain failed before)."""
    if not reasons and refused:
        return refused
    return "no brain managed it: " + "; ".join([*reasons, refused] if refused else reasons)


def compact_json(text, n):
    """A JSON body as the brain should read it: re-dumped without layout whitespace, and, only when it is still over n characters,
    without the API-noise members (keys ending in _url, other than html_url) that add up to most of a GitHub response. Returns
    the text unchanged when it is not JSON or already fits. Nothing else is dropped: the data itself stays whole."""
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    out = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    if len(out) <= n:
        return out
    dropped = [0]

    def lean(v):
        if isinstance(v, dict):
            kept = {k: lean(x) for k, x in v.items() if not (k.endswith("_url") and k != "html_url")}
            dropped[0] += len(v) - len(kept)
            return kept
        return [lean(x) for x in v] if isinstance(v, list) else v
    out = json.dumps(lean(parsed), ensure_ascii=False, separators=(",", ":"))
    return out + (f" [{dropped[0]} *_url members left out]" if dropped[0] else "")


def is_image(a):
    return a.mime.startswith("image/")


def is_text(a):
    return a.mime.startswith("text/") or a.mime in _TEXT_TYPES


def textual(resp):
    """The body as text, or None when it is binary."""
    kind = (resp.type or "").split(";")[0].strip().lower()
    if not (kind.startswith("text/") or kind in _TEXT_TYPES or kind.endswith(("+json", "+xml"))):
        return None
    try:
        return resp.body.decode("utf-8")
    except UnicodeDecodeError:
        return None


def page_feedback(url, text, scrub):
    """What a brain reads of a page it fetched: `fetch URL -> ` and the text, scrubbed before it is clipped (a clip can cut a secret so that no
    pattern sees it), compacted when it is JSON."""
    return f"fetch {url} -> " + clip(compact_json(scrub(text.strip()), FETCH_FEEDBACK), FETCH_FEEDBACK)


def attachment_part(a, scrub):
    """One attachment of a line or a request as the prompt shows it: a text file as a data block (name and text scrubbed, the text clipped after), a
    picture as its name and type (the picture itself goes beside the prompt)."""
    if is_text(a):
        return data(f"attachment {scrub(a.name)}", scrub(a.data.decode("utf-8", "replace")), ATTACHMENT_CHARS)
    return f"Attached: {scrub(a.name)} ({a.mime})"
