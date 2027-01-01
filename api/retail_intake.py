"""Optional first turn for the English retail lab. Not account authentication."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import uuid4
import re

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True)


class Mailbox(StrictInput):
    kind: Literal["email"]
    email: str = Field(min_length=3,max_length=254,repr=False)

    @field_validator("email")
    @classmethod
    def validate_literal(cls,value):
        from agents.retail_provenance import _ADDRESS
        if not _ADDRESS.fullmatch(value):
            raise ValueError("Supply a single email address.")
        return value

    def message(self):
        return f"My email is {self.email}."


class NameZip(StrictInput):
    kind: Literal["name_zip"]
    first_name: str = Field(min_length=1,max_length=60,repr=False)
    last_name: str = Field(min_length=1,max_length=60,repr=False)
    zip_code: str = Field(pattern=r"^[0-9]{5}$",repr=False)

    @field_validator("first_name","last_name")
    @classmethod
    def validate_name(cls,value):
        if not re.fullmatch(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*",value):
            raise ValueError("Supply one name per field.")
        return value

    def message(self):
        return f"My name is {self.first_name} {self.last_name} and my ZIP code is {self.zip_code}."


class StartSession(StrictInput):
    user_id: str = Field(min_length=1,max_length=128,pattern=r"^[A-Za-z0-9._:-]+$")
    identity: Annotated[Mailbox | NameZip,Field(discriminator="kind")]


class IntakeResult(BaseModel):
    conv_id: str
    matched: bool
    next_step: Literal["request","retry"]


async def start_session(runtime, request: StartSession) -> IntakeResult:
    from core.runtime_profile import controller_enabled

    if runtime is None or not controller_enabled(runtime.service):
        raise HTTPException(409,"English retail controller is not enabled.")
    # Never reinterpret a reply to a pending preview as account lookup. The
    # client cannot supply a session ID, operation ID or free-form action.
    session = request.user_id, str(uuid4())
    store = runtime.service.store
    result = await runtime.service.handle_turn(request.identity.message(), *session)
    owner = store.bound_user_id(*session)
    if (not result.success or result.escalated or store.active_pending(*session)
            or any(e["event_type"].endswith("_executed") or e["event_type"]=="return_requested"
                   for e in store.list_events(*session))):
        raise HTTPException(409,"This session could not be used for intake.")
    # No raw customer identifiers, conversation transcript or order data are
    # returned. The second turn must come from the customer via /chat.
    return IntakeResult(conv_id=session[1],matched=bool(owner),next_step="request" if owner else "retry")
