"""Entity models for companies, countries, sectors, and industries."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Boolean, DateTime, Text, Float, JSON, ForeignKey, Enum, Index
from sqlalchemy.dialects.postgresql import UUID, ARRAY
from sqlalchemy.orm import relationship
from app.core.database import Base
import enum


class EntityType(str, enum.Enum):
    """Types of entities."""
    COMPANY = "company"
    COUNTRY = "country"
    SECTOR = "sector"
    INDUSTRY = "industry"
    CURRENCY = "currency"
    COMMODITY = "commodity"
    INDEX = "index"
    EXCHANGE = "exchange"


class Entity(Base):
    """Entity model for financial entities."""
    __tablename__ = "entities"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    
    # Entity identification
    entity_type = Column(Enum(EntityType), nullable=False, index=True)
    name = Column(String(500), nullable=False, index=True)
    short_name = Column(String(100), nullable=True)
    legal_name = Column(String(500), nullable=True)
    
    # External identifiers
    ticker = Column(String(20), nullable=True, index=True)
    isin = Column(String(12), nullable=True)
    lei = Column(String(20), nullable=True)
    cik = Column(String(10), nullable=True)
    
    # Geographic
    country_code = Column(String(3), nullable=True)
    region = Column(String(100), nullable=True)
    
    # Classification
    sector = Column(String(100), nullable=True)
    industry = Column(String(200), nullable=True)
    gics_sector = Column(String(100), nullable=True)
    gics_industry_group = Column(String(100), nullable=True)
    gics_industry = Column(String(100), nullable=True)
    gics_sub_industry = Column(String(100), nullable=True)
    
    # Financial metrics
    market_cap = Column(Float, nullable=True)
    currency = Column(String(10), nullable=True)
    
    # Relationships
    impacted_by_events = relationship("Event", secondary="event_impacted_entities", back_populates="impacted_entities")
    benefited_by_events = relationship("Event", secondary="event_benefited_entities", back_populates="benefited_entities")
    holdings = relationship("PortfolioHolding", back_populates="entity")
    
    # Metadata
    metadata = Column(JSON, default=dict)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    __table_args__ = (
        Index("ix_entities_ticker_type", "ticker", "entity_type"),
        Index("ix_entities_country_type", "country_code", "entity_type"),
    )
