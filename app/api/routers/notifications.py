import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from app.core.deps import CurrentUser, DbSession
from app.core.errors import AppError
from app.db.base import utcnow
from app.db.models import Notification
from app.services.auth_service import audit
from app.services.notification_service import KINDS

router = APIRouter(tags=["notifications"])


class NotificationResponse(BaseModel):
    id: uuid.UUID
    type: str
    title: str
    body: str
    payload: dict
    email_status: str
    read: bool
    read_at: datetime | None
    created_at: datetime

    @classmethod
    def of(cls, n: Notification) -> "NotificationResponse":
        return cls(id=n.id, type=n.type, title=n.title, body=n.body, payload=n.payload or {},
                   email_status=n.email_status, read=n.read_at is not None, read_at=n.read_at,
                   created_at=n.created_at)


class NotificationPage(BaseModel):
    items: list[NotificationResponse]
    unread_count: int
    total: int
    page: int
    page_size: int


class PreferenceItem(BaseModel):
    type: str
    label: str
    mandatory: bool
    email: bool


class PreferencesResponse(BaseModel):
    preferences: list[PreferenceItem]


class PreferencesUpdate(BaseModel):
    email: dict[str, bool] = Field(description="Notification type -> send email. Mandatory types must stay true.",
                                   examples=[{"monthly_summary": False, "transfer_receipt": True}])


def _mine(user, notification_id: uuid.UUID, db) -> Notification:
    n = db.scalar(select(Notification).where(Notification.id == notification_id, Notification.user_id == user.id))
    if n is None:
        raise AppError(404, "NOTIFICATION_NOT_FOUND", "Notification not found.")
    return n


@router.get("/notifications", response_model=NotificationPage)
def list_notifications(user: CurrentUser, db: DbSession, unread: bool = False,
                       page: Annotated[int, Query(ge=1)] = 1,
                       page_size: Annotated[int, Query(ge=1, le=100)] = 20) -> NotificationPage:
    mine = Notification.user_id == user.id
    query = select(Notification).where(mine, *([Notification.read_at.is_(None)] if unread else []))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.scalars(query.order_by(Notification.created_at.desc(), Notification.id.desc())
                       .offset((page - 1) * page_size).limit(page_size))
    unread_count = db.scalar(select(func.count()).where(mine, Notification.read_at.is_(None)))
    return NotificationPage(items=[NotificationResponse.of(n) for n in items], unread_count=unread_count,
                            total=total, page=page, page_size=page_size)


@router.post("/notifications/{notification_id}/read", response_model=NotificationResponse)
def mark_read(notification_id: uuid.UUID, user: CurrentUser, db: DbSession) -> NotificationResponse:
    n = _mine(user, notification_id, db)
    n.read_at = n.read_at or utcnow()
    db.commit()
    return NotificationResponse.of(n)


@router.post("/notifications/read-all")
def mark_all_read(user: CurrentUser, db: DbSession) -> dict:
    result = db.execute(update(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None))
                        .values(read_at=utcnow()))
    db.commit()
    return {"marked_read": result.rowcount}


def _preferences(user) -> PreferencesResponse:
    saved = user.notification_preferences or {}
    return PreferencesResponse(preferences=[
        PreferenceItem(type=t, label=k.label, mandatory=k.mandatory, email=k.mandatory or bool(saved.get(t, True)))
        for t, k in KINDS.items()])


@router.get("/me/notification-preferences", response_model=PreferencesResponse)
def get_preferences(user: CurrentUser) -> PreferencesResponse:
    return _preferences(user)


@router.put("/me/notification-preferences", response_model=PreferencesResponse)
def update_preferences(body: PreferencesUpdate, user: CurrentUser, db: DbSession) -> PreferencesResponse:
    unknown = sorted(set(body.email) - set(KINDS))
    if unknown:
        raise AppError(422, "UNKNOWN_NOTIFICATION_TYPE", "Unknown notification type.", details={"types": unknown})
    locked = sorted(t for t, on in body.email.items() if KINDS[t].mandatory and not on)
    if locked:
        raise AppError(422, "NOTIFICATION_MANDATORY", "Security and money-safety emails can't be turned off.",
                       details={"types": locked})
    user.notification_preferences = {**(user.notification_preferences or {}),
                                     **{t: on for t, on in body.email.items() if not KINDS[t].mandatory}}
    audit(db, "me.notification_preferences", None, user.id, changes=body.email)
    db.commit()
    return _preferences(user)
