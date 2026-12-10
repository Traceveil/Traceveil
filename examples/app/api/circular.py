from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()

router = APIRouter(prefix="/circular")


# ---------------------------------------------------------------------------
# Pydantic
# ---------------------------------------------------------------------------


# Team model referencing User
class Team(BaseModel):
    name: str
    members: list[User] = []


# User model referencing Team
class User(BaseModel):
    name: str
    team: Team | None = None


@router.get("/pydantic")
def circular_pydantic():
    """
    This endpoint deliberately creates a circular reference between
    a User and a Team to demonstrate Traceveil's tracing capabilities.
    """

    team = Team(name="Engineering")
    user = User(name="Alice", team=team)

    # THE TRAP: Link them together in both directions
    team.members.append(user)

    # FastAPI will attempt to serialize this to JSON and crash.
    # Traceveil will catch the exact line where this happens.
    return user


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------
@dataclass
class DataclassNode:
    name: str
    password: str = "super_secret"
    child: DataclassNode | None = None


@router.get("/dataclass")
async def circular_dataclass():
    node = DataclassNode(name="root")

    node.child = node

    return {"node": node}
