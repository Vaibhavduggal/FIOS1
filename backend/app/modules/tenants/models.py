"""Tenant models for multi-tenancy support."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Boolean, DateTime, Integer, JSON
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from app.core.database import Base


class Tenant(Base):
    """Tenant model for multi-tenancy."""
    __tablename__ = "tenants"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    slug = Column(String(100), unique=True, nullable=False, index=True)
    is_active = Column(Boolean, default=True, nullable=False)
    max_users = Column(Integer, default=10, nullable=False)
    max_storage_gb = Column(Integer, default=100, nullable=False)
    settings = Column(JSON, default=dict, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationships
    users = relationship("User", back_populates="tenant")
    sources = relationship("Source", back_populates="tenant")
    portfolios = relationship("Portfolio", back_populates="tenant")
    events = relationship("Event", back_populates="tenant")
    documents = relationship("Document", back_populates="tenant")
    alerts = relationship("Alert", back_populates="tenant")
