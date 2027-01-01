"""Account challenge progress and literal email replies for semantic planning.

Progress influences clarification only. A lookup still needs independent
provenance validation and the normal retail store identity check.
"""
from types import SimpleNamespace
import re

from agents.core.identity import source
from agents.core.identity.lookup import EMAIL_CHALLENGE


_OWN_EMAIL = re.compile(r"\bmy (?:account )?e-?mail(?: address)?(?: is| at)?\s*[:=]?\s*$", re.I)


def _facts(text):
    """Use unique fields, never raw messages or generated identifiers, as retry credit."""
    prompt = SimpleNamespace(message=text, history=[], service_board=None)
    emails, names, codes = source._evidence(prompt, current_only=True)
    if len(emails) == 1:
        yield "email", next(iter(emails))
        if source._ADDRESS.fullmatch(text.strip()):
            yield "standalone", next(iter(emails))
    if len(codes) == 1:
        yield "zip", next(iter(codes))
    if len(names) == 1:
        first, last = next(iter(names))
        yield "first", first
        yield "last", last
    if not source._UNSAFE.search(text):
        for match in source._FIELD.finditer(source._ADDRESS.sub(" ", text)):
            if match[2].lower() not in source._NOT_NAMES:
                yield match[1].lower(), match[2].lower()


def identity_context(store, session, turn):
    """The store retains only two visible turns. Never recover credentials from metadata."""
    previous = store.last_response_guard(*session)
    state = previous.get("identity_progress")
    if previous.get("turn") == turn - 1 and isinstance(state, dict):
        return state
    return {}


def identity_stalled(history, message, limit, state, audit):
    """Track field coverage, never their values. No credit for rotating account candidates."""
    seen = set(state.get("fields", ()))
    unchanged = state.get("unchanged", 0)
    # Sessions created before the counter existed can still recover visible progress.
    if not state:
        for row in history:
            if row["role"] == "user":
                seen.update(key for key, _ in _facts(row["content"]))
    fields = {key for key, _ in _facts(message)}
    unchanged = 0 if not history or fields - seen else unchanged + 1
    audit["identity_progress"] = dict(fields=sorted(seen | fields), unchanged=unchanged,
                                      catalogue=audit.get("planner") == "catalogue")
    return unchanged >= max(1, limit)


def challenged_email(req, board, history, identify):
    """Recheck an explicitly requested standalone mailbox against the prior declaration.

    A refusal to give a ZIP doesn't authorize an alternative account. Only
    repeat the *same* self-declared mailbox, with no other email in history.
    Neither a failed lookup nor an unsolicited retry gets this challenge.
    """
    if getattr(req, "retail_user_id", None) or getattr(board, "owner", None) or len(history) < 2:
        return None
    prior, challenge = history[-2:]
    if (prior.get("role") != "user" or challenge.get("role") != "assistant"
            or challenge.get("content") != EMAIL_CHALLENGE):
        return None
    email = req.message.strip()
    if not source._ADDRESS.fullmatch(email):
        return None
    text = prior["content"]
    if text.count("@") != 1 or any("@" in row["content"] for row in history[:-2] if row["role"] == "user"):
        return None
    match = source._ADDRESS.search(text)
    if not match or match[0] != email or not _OWN_EMAIL.search(text[:match.start()]):
        return None
    expected = (source._EMAIL, {"email": email})
    for message, context in ((text, history[:-2]), (req.message, history)):
        view = SimpleNamespace(message=message, history=context, service_board=board)
        if source.lookup_from_input(view) != expected:
            return None
    # Exclude only the duplicate mailbox from name/ZIP projection. Keep the
    # rest of every customer turn, so refusals and conflicting identities still veto.
    masked = text[:match.start()] + " " * len(email) + text[match.end():]
    rows = [*history[:-2], dict(prior, content=masked), challenge]
    return expected if identify(req, board, rows) == expected else None
