"""Day 09 HTTP entry points; include before /tickets/{ticket_id}."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.api.schemas import TicketItem
from app.core.security import SecurityContext, get_security_context
from app.services import sla_service

router = APIRouter()
SLAState = Literal["overdue", "warning", "normal", "invalid_deadline"]
AlertType = Literal["warning", "overdue"]


class SLAOverview(BaseModel):
    as_of: str
    warning_minutes: int
    active: int
    overdue: int
    warning: int
    normal: int
    invalid_deadline: int


class QueueTicket(TicketItem):
    sla_due_at: str | None
    sla_state: SLAState
    remaining_seconds: int | None
    deadline_utc: str | None


class QueuePage(BaseModel):
    as_of: str
    total: int
    limit: int
    offset: int
    items: list[QueueTicket]


class SLAAlert(BaseModel):
    id: int
    tenant_id: str
    ticket_id: str
    deadline_utc: str
    alert_type: AlertType
    priority: str
    remaining_seconds: int
    created_at: str


class AlertPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[SLAAlert]


class ScanResult(BaseModel):
    as_of: str
    scanned: int
    created: int
    duplicates: int
    invalid_deadline: int


def _call(operation, ctx, **kwargs):
    try:
        return operation(ctx, **kwargs)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


@router.get("/sla/overview", response_model=SLAOverview)
def sla_overview(ctx: SecurityContext = Depends(get_security_context)):
    return _call(sla_service.overview, ctx)


@router.get("/sla/alerts", response_model=AlertPage)
def sla_alerts(
    alert_type: AlertType | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    ctx: SecurityContext = Depends(get_security_context),
):
    return _call(sla_service.list_alerts, ctx, alert_type=alert_type, limit=limit, offset=offset)


@router.post("/sla/scan", response_model=ScanResult)
def sla_scan(ctx: SecurityContext = Depends(get_security_context)):
    return _call(sla_service.scan_tenant, ctx)


@router.get("/tickets/priority-queue", response_model=QueuePage)
def sla_priority_queue(
    state: SLAState | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    ctx: SecurityContext = Depends(get_security_context),
):
    return _call(sla_service.priority_queue, ctx, state=state, limit=limit, offset=offset)
