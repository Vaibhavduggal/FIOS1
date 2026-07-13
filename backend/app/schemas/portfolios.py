"""Portfolio schemas."""
from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel
from uuid import UUID


class PortfolioBase(BaseModel):
    """Base portfolio schema."""
    name: str
    description: Optional[str] = None
    base_currency: str = "USD"
    benchmark: Optional[str] = None


class PortfolioCreate(PortfolioBase):
    """Portfolio creation schema."""
    pass


class PortfolioUpdate(BaseModel):
    """Portfolio update schema."""
    name: Optional[str] = None
    description: Optional[str] = None
    base_currency: Optional[str] = None
    benchmark: Optional[str] = None
    status: Optional[str] = None


class PortfolioResponse(PortfolioBase):
    """Portfolio response schema."""
    id: UUID
    tenant_id: Optional[UUID] = None
    created_by: Optional[UUID] = None
    status: str
    holdings_count: int = 0
    total_value: Optional[float] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class HoldingBase(BaseModel):
    """Base holding schema."""
    ticker: str
    name: str
    quantity: Optional[float] = None
    average_cost: Optional[float] = None
    current_price: Optional[float] = None
    sector: Optional[str] = None
    industry: Optional[str] = None
    country: Optional[str] = None


class HoldingCreate(HoldingBase):
    """Holding creation schema."""
    entity_id: Optional[UUID] = None


class HoldingUpdate(BaseModel):
    """Holding update schema."""
    quantity: Optional[float] = None
    average_cost: Optional[float] = None
    current_price: Optional[float] = None


class HoldingResponse(HoldingBase):
    """Holding response schema."""
    id: UUID
    portfolio_id: UUID
    entity_id: Optional[UUID] = None
    market_value: Optional[float] = None
    unrealized_pnl: Optional[float] = None
    unrealized_pnl_pct: Optional[float] = None
    weight: Optional[float] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class PortfolioImpactRequest(BaseModel):
    """Request to analyze portfolio impact from events."""
    event_ids: List[UUID]


class PortfolioImpactResponse(BaseModel):
    """Portfolio impact analysis response."""
    portfolio_id: UUID
    event_id: UUID
    holding_id: Optional[UUID] = None
    impact_type: str
    impact_level: str
    impact_score: float
    exposure_type: Optional[str] = None
    exposure_pct: Optional[float] = None
    reasoning: Optional[str] = None
    confidence: float
