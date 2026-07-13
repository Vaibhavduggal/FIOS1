"""Event models for financial events tracking."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Boolean, DateTime, Integer, Float, Text, JSON, ForeignKey, Enum, Index
from sqlalchemy.dialects.postgresql import UUID, ARRAY
from sqlalchemy.orm import relationship
from app.core.database import Base
import enum


class EventType(str, enum.Enum):
    """Types of financial events."""
    GEOPOLITICAL = "geopolitical"
    ECONOMIC = "economic"
    REGULATORY = "regulatory"
    MARKET = "market"
    CORPORATE = "corporate"
    NATURAL_DISASTER = "natural_disaster"
    TECHNOLOGICAL = "technological"
    SOCIAL = "social"


class EventSeverity(str, enum.Enum):
    """Event severity levels."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Event(Base):
    """Financial event model."""
    __tablename__ = "events"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.id"), nullable=True)
    source_id = Column(UUID(as_uuid=True), ForeignKey("sources.id"), nullable=True)
    
    # Event identification
    external_id = Column(String(255), nullable=True, index=True)
    event_type = Column(Enum(EventType), nullable=False, index=True)
    severity = Column(Enum(EventSeverity), default=EventSeverity.MEDIUM, nullable=False)
    
    # Event content
    title = Column(String(500), nullable=False)
    summary = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    
    # Temporal data
    event_date = Column(DateTime, nullable=False, index=True)
    published_date = Column(DateTime, nullable=True)
    ingested_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Geographic data
    affected_countries = Column(ARRAY(String), default=list)
    source_country = Column(String(100), nullable=True)
    
    # Financial impact
    confidence_score = Column(Float, default=0.0)
    impact_score = Column(Float, default=0.0)
    affected_sectors = Column(ARRAY(String), default=list)
    affected_industries = Column(ARRAY(String), default=list)
    
    # Relationships and metadata
    raw_data = Column(JSON, default=dict)
    metadata = Column(JSON, default=dict)
    is_processed = Column(Boolean, default=False)
    is_archived = Column(Boolean, default=False)
    
    # Relationships
    tenant = relationship("Tenant", back_populates="events")
    source = relationship("Source", back_populates="events")
    evidence = relationship("Evidence", back_populates="event")
    impacted_entities = relationship("Entity", secondary="event_impacted_entities", back_populates="impacted_by_events")
    benefited_entities = relationship("Entity", secondary="event_benefited_entities", back_populates="benefited_by_events")
    causal_chains = relationship("CausalChain", back_populates="event")
    portfolio_impacts = relationship("PortfolioImpact", back_populates="event")
    
    __table_args__ = (
        Index("ix_events_tenant_date", "tenant_id", "event_date"),
        Index("ix_events_type_severity", "event_type", "severity"),
    )


class CausalChain(Base):
    """Causal chain for event relationships."""
    __tablename__ = "causal_chains"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = Column(UUID(as_uuid=True), ForeignKey("events.id"), nullable=False)
    chain_order = Column(Integer, nullable=False)
    cause_description = Column(Text, nullable=False)
    effect_description = Column(Text, nullable=True)
    probability = Column(Float, default=1.0)
    uncertainty = Column(Float, default=0.0)
    evidence_ids = Column(ARRAY(UUID), default=list)
    metadata = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationships
    event = relationship("Event", back_populates="causal_chains")


class EventImpactedEntities(Base):
    """Association table for events and impacted entities."""
    __tablename__ = "event_impacted_entities"
    
    event_id = Column(UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), primary_key=True)
    entity_id = Column(UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    impact_type = Column(String(50), nullable=True)  # direct, indirect, potential
    impact_level = Column(String(20), nullable=True)  # low, medium, high
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class EventBenefitedEntities(Base):
    """Association table for events and benefited entities."""
    __tablename__ = "event_benefited_entities"
    
    event_id = Column(UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), primary_key=True)
    entity_id = Column(UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    benefit_type = Column(String(50), nullable=True)
    benefit_level = Column(String(20), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
