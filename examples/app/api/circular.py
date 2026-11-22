from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/circular")


# ---------------------------------------------------------------------------
# Pydantic
# ---------------------------------------------------------------------------
class PydanticNode(BaseModel):
    name: str
    password: str = "super_secret"
    child: PydanticNode | None = None


@router.get("/pydantic")
async def circular_pydantic():
    node = PydanticNode(name="root")

    node.child = node

    return {"node": node}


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
