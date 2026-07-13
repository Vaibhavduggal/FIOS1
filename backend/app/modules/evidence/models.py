"""Evidence models for supporting event analysis."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Boolean, DateTime, Integer, Float, Text, JSON, ForeignKey, Index
from sqlalchemy.dialects.postgresql import UUID, ARRAY
from sqlalchemy.orm import relationship
from app.core.database import Base


class Evidence(Base):
    """Evidence model for supporting event analysis."""
    __tablename__ = "evidence"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.id"), nullable=True)
    document_id = Column(UUID(as_uuid=True), ForeignKey("documents.id"), nullable=True)
    event_id = Column(UUID(as_uuid=True), ForeignKey("events.id"), nullable=True)
    
    # Evidence identification
    source_type = Column(String(50), nullable=False)  # document, web, api, manual
    source_name = Column(String(255), nullable=True)
    source_url = Column(String(1000), nullable=True)
    
    # Content
    title = Column(String(500), nullable=True)
    content_snippet = Column(Text, nullable=True)
    full_content = Column(Text, nullable=True)
    
    # Relevance
    relevance_score = Column(Float, default=0.0)  # 0.0 to 1.0
    citation = Column(Text, nullable=True)
    page_number = Column(Integer, nullable=True)
    
    # Vector embedding
    vector_id = Column(String(255), nullable=True)  # Qdrant point ID
    
    # Metadata
    metadata = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationships
    tenant = relationship("Tenant")
    document = relationship("Document", back_populates="evidence")
    event = relationship("Event", back_populates="evidence")
    
    __table_args__ = (
        Index("ix_evidence_tenant_event", "tenant_id", "event_id"),
        Index("ix_evidence_document", "document_id"),
    )
