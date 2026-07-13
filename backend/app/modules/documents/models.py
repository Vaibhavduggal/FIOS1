"""Document models for uploaded and ingested documents."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Boolean, DateTime, Integer, Float, Text, JSON, ForeignKey, Enum, Index
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from app.core.database import Base
import enum


class DocumentType(str, enum.Enum):
    """Types of documents."""
    PDF = "pdf"
    DOCX = "docx"
    XLSX = "xlsx"
    CSV = "csv"
    HTML = "html"
    TEXT = "text"
    IMAGE = "image"
    OTHER = "other"


class DocumentStatus(str, enum.Enum):
    """Document processing status."""
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


class Document(Base):
    """Document model."""
    __tablename__ = "documents"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.id"), nullable=True)
    source_id = Column(UUID(as_uuid=True), ForeignKey("sources.id"), nullable=True)
    uploaded_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    
    # Document identification
    filename = Column(String(500), nullable=False)
    original_filename = Column(String(500), nullable=True)
    document_type = Column(Enum(DocumentType), nullable=False)
    mime_type = Column(String(100), nullable=True)
    
    # Storage
    storage_key = Column(String(1000), nullable=True)  # MinIO object key
    size_bytes = Column(Integer, nullable=True)
    
    # Processing
    status = Column(Enum(DocumentStatus), default=DocumentStatus.UPLOADED, nullable=False)
    error_message = Column(Text, nullable=True)
    
    # Content extraction
    text_content = Column(Text, nullable=True)
    page_count = Column(Integer, nullable=True)
    language = Column(String(10), nullable=True)
    
    # Classification
    category = Column(String(100), nullable=True)
    tags = Column(JSON, default=list)
    
    # Metadata
    metadata = Column(JSON, default=dict)
    extracted_entities = Column(JSON, default=list)
    extracted_dates = Column(JSON, default=list)
    
    # Timestamps
    processed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationships
    tenant = relationship("Tenant", back_populates="documents")
    source = relationship("Source", back_populates="documents")
    evidence = relationship("Evidence", back_populates="document")
    
    __table_args__ = (
        Index("ix_documents_tenant_status", "tenant_id", "status"),
    )
