"""Application configuration using Pydantic Settings."""
from functools import lru_cache
from typing import List, Optional
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings with environment variable support."""
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )
    
    # Application
    APP_NAME: str = "Financial Intelligence OS"
    APP_VERSION: str = "1.0.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    
    # Database
    DATABASE_URL: str = "postgresql://fios_user:change-me@localhost:5432/fios"
    
    # Redis
    REDIS_URL: str = "redis://:change-me@localhost:6379/0"
    REDIS_PASSWORD: Optional[str] = None
    
    # Qdrant
    QDRANT_URL: str = "http://localhost:6333"
    QDRANT_COLLECTION_PREFIX: str = "fios_"
    
    # MinIO
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "change-me"
    MINIO_BUCKET: str = "documents"
    MINIO_SECURE: bool = False
    
    # Security
    SECRET_KEY: str = "change-me-to-a-secure-random-string-in-production"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    
    # CORS
    CORS_ORIGINS: List[str] = ["http://localhost:3000", "http://localhost:8000"]
    
    # AI/ML Models
    EMBEDDING_MODEL: str = "BAAI/bge-m3"
    EMBEDDING_DIM: int = 1024
    RERANKER_MODEL: str = "BAAI/bge-reranker-v2-m3"
    PRIMARY_MODEL: str = "qwen2.5:14b-instruct"
    FINANCIAL_MODEL: str = "nasdaq/finmag-7b"
    
    # Ollama
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    
    # Rate Limiting
    RATE_LIMIT_PER_MINUTE: int = 60
    
    # Multi-tenancy
    ENABLE_MULTITENANT: bool = False
    MAX_TENANTS: int = 1
    
    # Data Retention (days)
    DOCUMENT_RETENTION_DAYS: int = 365
    EVENT_RETENTION_DAYS: int = 730
    AUDIT_LOG_RETENTION_DAYS: int = 2555
    
    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v):
        if isinstance(v, str):
            return [origin.strip() for origin in v.split(",")]
        return v


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
