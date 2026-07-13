"""Source models for data ingestion."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Boolean, DateTime, Integer, JSON, Enum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from app.core.database import Base
import enum


class SourceType(str, enum.Enum):
    """Types of data sources."""
    GDELT = "gdelt"
    SEBI = "sebi"
    RBI = "rbi"
    NSE = "nse"
    BSE = "bse"
    EXCHANGE_FILINGS = "exchange_filings"
    CORPORATE_ANNOUNCEMENTS = "corporate_announcements"
    CENTRAL_BANK = "central_bank"
    GOVERNMENT = "government"
    NEWS_API = "news_api"
    CUSTOM = "custom"


class SourceStatus(str, enum.Enum):
    """Source status."""
    ACTIVE = "active"
    INACTIVE = "inactive"
    ERROR = "error"


class Source(Base):
    """Data source model."""
    __tablename__ = "sources"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.id"), nullable=True)
    
    name = Column(String(255), nullable=False)
    source_type = Column(Enum(SourceType), nullable=False)
    base_url = Column(String(500), nullable=True)
    api_key_encrypted = Column(String(500), nullable=True)
    status = Column(Enum(SourceStatus), default=SourceStatus.ACTIVE, nullable=False)
    
    # Configuration
    config = Column(JSON, default=dict)
    headers = Column(JSON, default=dict)
    
    # Metrics
    last_fetch_at = Column(DateTime, nullable=True)
    last_success_at = Column(DateTime, nullable=True)
    last_error_at = Column(DateTime, nullable=True)
    last_error_message = Column(String(1000), nullable=True)
    total_ingested = Column(Integer, default=0)
    consecutive_errors = Column(Integer, default=0)
    
    # Schedule
    fetch_interval_minutes = Column(Integer, default=60)
    is_enabled = Column(Boolean, default=True)
    
    # Metadata
    metadata = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationships
    tenant = relationship("Tenant", back_populates="sources")
    events = relationship("Event", back_populates="source")
    documents = relationship("Document", back_populates="source")
