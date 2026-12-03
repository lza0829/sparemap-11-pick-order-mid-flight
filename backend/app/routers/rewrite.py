from __future__ import annotations
from pydantic import BaseModel, Field
from fastapi import APIRouter
from app.db import db
from app.services.rewrite import (
    backfill_erase,
    list_audit,
    list_ledger,
    redline_status,
    rewrite_inflight,
    rollback_backfill,
    snapshot,
)

router = APIRouter()


class RewriteIn(BaseModel):
    lba: int = Field(ge=0)
    payload: str = "补11"
    target_phys: int | None = Field(default=None, ge=0)


class LedgerIn(BaseModel):
    ledger_id: int = Field(ge=1)


@router.get("/回填/快照")
def pool_snapshot():
    with db() as conn:
        from app.services.remap import media_one
        media = media_one(conn)
        return snapshot(conn, media["id"])


@router.get("/回填/台账")
def ledger():
    with db() as conn:
        return list_ledger(conn)


@router.post("/回填/擦除")
def do_backfill(body: LedgerIn):
    with db() as conn:
        return backfill_erase(conn, body.ledger_id)


@router.post("/回填/回退")
def do_rollback(body: LedgerIn):
    with db() as conn:
        return rollback_backfill(conn, body.ledger_id)


@router.post("/补写")
def do_rewrite(body: RewriteIn):
    with db() as conn:
        return rewrite_inflight(conn, body.lba, body.payload, body.target_phys)


@router.get("/补写/核验")
def audit_list():
    with db() as conn:
        return list_audit(conn)


@router.get("/补写/对拍")
def redline():
    with db() as conn:
        return redline_status(conn)
