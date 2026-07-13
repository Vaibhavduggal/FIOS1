"""Event schemas."""
from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel
from uuid import UUID


class EventBase(BaseModel):
    """Base event schema."""
    title: str
    summary: Optional[str] = None
    description: Optional[str] = None
    event_type: str
    severity: str = "medium"


class EventCreate(EventBase):
    """Event creation schema."""
    event_date: datetime
    external_id: Optional[str] = None
    affected_countries: Optional[List[str]] = None
    affected_sectors: Optional[List[str]] = None
    metadata: Optional[dict] = None


class EventUpdate(BaseModel):
    """Event update schema."""
    title: Optional[str] = None
    summary: Optional[str] = None
    description: Optional[str] = None
    severity: Optional[str] = None
    is_processed: Optional[bool] = None
    is_archived: Optional[bool] = None


class EventResponse(EventBase):
    """Event response schema."""
    id: UUID
    tenant_id: Optional[UUID] = None
    source_id: Optional[UUID] = None
    external_id: Optional[str] = None
    event_date: datetime
    published_date: Optional[datetime] = None
    ingested_at: datetime
    affected_countries: List[str] = []
    source_country: Optional[str] = None
    confidence_score: float
    impact_score: float
    affected_sectors: List[str] = []
    affected_industries: List[str] = []
    is_processed: bool
    is_archived: bool
    created_at: datetime

    class Config:
        from_attributes = True


class EventListResponse(BaseModel):
    """Event list response with pagination."""
    items: List[EventResponse]
    total: int
    page: int
    page_size: int
    pages: int
