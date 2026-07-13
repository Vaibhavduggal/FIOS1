"""Alert models for notifications."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Boolean, DateTime, Integer, Float, Text, JSON, ForeignKey, Enum, Index
from sqlalchemy.dialects.postgresql import UUID, ARRAY
from sqlalchemy.orm import relationship
from app.core.database import Base
import enum


class AlertType(str, enum.Enum):
    """Types of alerts."""
    EVENT_DETECTED = "event_detected"
    PORTFOLIO_IMPACT = "portfolio_impact"
    SOURCE_ERROR = "source_error"
    PROCESSING_ERROR = "processing_error"
    SCHEDULED_REPORT = "scheduled_report"


class AlertPriority(str, enum.Enum):
    """Alert priority levels."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AlertStatus(str, enum.Enum):
    """Alert status."""
    NEW = "new"
    READ = "read"
    ACKNOWLEDGED = "acknowledged"
    DISMISSED = "dismissed"


class Alert(Base):
    """Alert model."""
    __tablename__ = "alerts"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.id"), nullable=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    
    # Alert identification
    alert_type = Column(Enum(AlertType), nullable=False)
    priority = Column(Enum(AlertPriority), default=AlertPriority.MEDIUM, nullable=False)
    status = Column(Enum(AlertStatus), default=AlertStatus.NEW, nullable=False)
    
    # Content
    title = Column(String(500), nullable=False)
    message = Column(Text, nullable=True)
    
    # Related entities
    event_id = Column(UUID(as_uuid=True), ForeignKey("events.id"), nullable=True)
    portfolio_id = Column(UUID(as_uuid=True), ForeignKey("portfolios.id"), nullable=True)
    
    # Configuration
    criteria = Column(JSON, default=dict)  # Alert criteria that triggered
    notification_channels = Column(ARRAY(String), default=list)  # email, slack, webhook
    
    # Metadata
    metadata = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    read_at = Column(DateTime, nullable=True)
    
    # Relationships
    tenant = relationship("Tenant", back_populates="alerts")
    
    __table_args__ = (
        Index("ix_alerts_tenant_status", "tenant_id", "status"),
        Index("ix_alerts_user_status", "user_id", "status"),
    )


class AlertRule(Base):
    """Alert rule model for configurable alerts."""
    __tablename__ = "alert_rules"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.id"), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    
    # Rule configuration
    rule_type = Column(String(50), nullable=False)  # event, sector, severity, custom
    conditions = Column(JSON, default=dict)  # Rule conditions
    actions = Column(JSON, default=dict)  # Actions to take
    
    # Filters
    event_types = Column(ARRAY(String), default=list)
    severity_levels = Column(ARRAY(String), default=list)
    affected_sectors = Column(ARRAY(String), default=list)
    affected_countries = Column(ARRAY(String), default=list)
    
    # Notification
    notification_channels = Column(ARRAY(String), default=list)
    notify_on_create = Column(Boolean, default=True)
    notify_on_update = Column(Boolean, default=False)
    
    # Status
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
