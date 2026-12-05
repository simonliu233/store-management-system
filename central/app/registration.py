"""Register a workforce account by redeeming a scoped invitation."""
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates
from pydantic import Field, StringConstraints

from .auth import digest, hash_password, rate_limit
from .db import run, transaction
from .errors import DomainError
from .schemas import Input

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))
Position = Literal["employee", "store_manager", "regional_manager", "headquarters"]
POSITIONS = {
    "employee": "店員",
    "store_manager": "店長",
    "regional_manager": "區域經理",
    "headquarters": "總部營運",
}


class Registration(Input):
    username: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{2,39}$")]
    password: Annotated[str, StringConstraints(min_length=12, max_length=128, strip_whitespace=False)]
    position: Position
    invitation: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]


@router.get("/register", include_in_schema=False)
def registration_page(request: Request):
    return templates.TemplateResponse(request, "register.html", {"positions": POSITIONS})


@router.post("/api/v1/auth/register", status_code=201)
def register(body: Registration, request: Request):
    address = request.client.host if request.client else "unknown"
    username = body.username.lower()
    rate_limit(request.app, f"register:{address}", 20)
    rate_limit(request.app, f"register-account:{address}:{username}", 6)
    encoded = hash_password(body.password)
    with transaction(request.app, "ft_register") as db:
        result = run(db, """SELECT public.ft_register_staff(:id, :invitation, :username, :password, :position)""",
                     id=uuid4(), invitation=digest(body.invitation), username=username,
                     password=encoded, position=body.position).scalar_one()
    if result != "created":
        status = {"registration_invitation_invalid": 403, "registration_username_taken": 409}
        raise DomainError(result, status.get(result, 422))
    return {"username": username, "position": body.position}
