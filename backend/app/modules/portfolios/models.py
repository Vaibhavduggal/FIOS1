"""Portfolio models for user portfolio management."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Boolean, DateTime, Integer, Float, Text, JSON, ForeignKey, Enum, Index
from sqlalchemy.dialects.postgresql import UUID, ARRAY
from sqlalchemy.orm import relationship
from app.core.database import Base
import enum


class PortfolioStatus(str, enum.Enum):
    """Portfolio status."""
    ACTIVE = "active"
    ARCHIVED = "archived"


class Portfolio(Base):
    """Portfolio model."""
    __tablename__ = "portfolios"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.id"), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    status = Column(Enum(PortfolioStatus), default=PortfolioStatus.ACTIVE, nullable=False)
    
    # Configuration
    base_currency = Column(String(10), default="USD")
    benchmark = Column(String(100), nullable=True)
    
    # Metadata
    metadata = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationships
    tenant = relationship("Tenant", back_populates="portfolios")
    holdings = relationship("PortfolioHolding", back_populates="portfolio", cascade="all, delete-orphan")
    impacts = relationship("PortfolioImpact", back_populates="portfolio", cascade="all, delete-orphan")
    
    __table_args__ = (
        Index("ix_portfolios_tenant", "tenant_id"),
    )


class PortfolioHolding(Base):
    """Portfolio holding model."""
    __tablename__ = "portfolio_holdings"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    portfolio_id = Column(UUID(as_uuid=True), ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False)
    entity_id = Column(UUID(as_uuid=True), ForeignKey("entities.id"), nullable=True)
    
    # Holding identification
    ticker = Column(String(20), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    
    # Position data
    quantity = Column(Float, nullable=True)
    average_cost = Column(Float, nullable=True)
    current_price = Column(Float, nullable=True)
    market_value = Column(Float, nullable=True)
    unrealized_pnl = Column(Float, nullable=True)
    unrealized_pnl_pct = Column(Float, nullable=True)
    
    # Allocation
    weight = Column(Float, nullable=True)  # Portfolio weight %
    sector = Column(String(100), nullable=True)
    industry = Column(String(200), nullable=True)
    country = Column(String(100), nullable=True)
    
    # Metadata
    metadata = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationships
    portfolio = relationship("Portfolio", back_populates="holdings")
    entity = relationship("Entity", back_populates="holdings")
    
    __table_args__ = (
        Index("ix_holdings_portfolio_ticker", "portfolio_id", "ticker"),
    )


class PortfolioImpact(Base):
    """Portfolio impact analysis results."""
    __tablename__ = "portfolio_impacts"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    portfolio_id = Column(UUID(as_uuid=True), ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False)
    event_id = Column(UUID(as_uuid=True), ForeignKey("events.id"), nullable=False)
    holding_id = Column(UUID(as_uuid=True), ForeignKey("portfolio_holdings.id"), nullable=True)
    
    # Impact assessment
    impact_type = Column(String(50), nullable=False)  # positive, negative, neutral
    impact_level = Column(String(20), nullable=False)  # low, medium, high, critical
    impact_score = Column(Float, default=0.0)  # -1.0 to 1.0
    
    # Exposure
    exposure_type = Column(String(50), nullable=True)  # direct, indirect, sector, geographic
    exposure_pct = Column(Float, nullable=True)
    
    # Analysis
    reasoning = Column(Text, nullable=True)
    confidence = Column(Float, default=0.0)
    evidence_ids = Column(ARRAY(UUID), default=list)
    
    # Metadata
    metadata = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationships
    portfolio = relationship("Portfolio", back_populates="impacts")
    event = relationship("Event", back_populates="portfolio_impacts")
