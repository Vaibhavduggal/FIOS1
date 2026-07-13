"""Qdrant vector database client."""
from typing import List, Optional, Dict, Any
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct, Filter
from qdrant_client.http.exceptions import UnexpectedResponse
from app.core.config import get_settings

settings = get_settings()

# Qdrant client instance
_qdrant_client: Optional[QdrantClient] = None


def get_qdrant_client() -> QdrantClient:
    """Get or create Qdrant client."""
    global _qdrant_client
    if _qdrant_client is None:
        _qdrant_client = QdrantClient(
            url=settings.QDRANT_URL,
            timeout=30,
        )
    return _qdrant_client


class VectorStore:
    """Vector store operations using Qdrant."""
    
    def __init__(
        self,
        client: QdrantClient,
        collection_name: str,
        vector_size: int = settings.EMBEDDING_DIM,
    ):
        self.client = client
        self.collection_name = collection_name
        self.vector_size = vector_size
    
    def create_collection(self, force: bool = False) -> bool:
        """Create collection if it doesn't exist."""
        try:
            self.client.get_collection(self.collection_name)
            if force:
                self.client.delete_collection(self.collection_name)
                self._create()
            return True
        except (UnexpectedResponse, Exception):
            self._create()
            return True
    
    def _create(self) -> None:
        """Internal method to create collection."""
        self.client.create_collection(
            collection_name=self.collection_name,
            vectors_config=VectorParams(
                size=self.vector_size,
                distance=Distance.COSINE,
            ),
        )
    
    def delete_collection(self) -> bool:
        """Delete collection."""
        try:
            self.client.delete_collection(self.collection_name)
            return True
        except Exception:
            return False
    
    def upsert_points(
        self,
        points: List[PointStruct],
        wait: bool = True,
    ) -> Dict[str, Any]:
        """Insert or update points in collection."""
        return self.client.upsert(
            collection_name=self.collection_name,
            points=points,
            wait=wait,
        )
    
    def search(
        self,
        vector: List[float],
        limit: int = 10,
        score_threshold: Optional[float] = None,
        query_filter: Optional[Filter] = None,
    ) -> List[Dict[str, Any]]:
        """Search for similar vectors."""
        results = self.client.search(
            collection_name=self.collection_name,
            query_vector=vector,
            limit=limit,
            score_threshold=score_threshold,
            query_filter=query_filter,
        )
        return [
            {
                "id": hit.id,
                "score": hit.score,
                "payload": hit.payload,
            }
            for hit in results
        ]
    
    def scroll(
        self,
        limit: int = 100,
        offset: Optional[str] = None,
        query_filter: Optional[Filter] = None,
    ) -> tuple[List[Dict[str, Any]], Optional[str]]:
        """Scroll through points in collection."""
        results, next_page_offset = self.client.scroll(
            collection_name=self.collection_name,
            limit=limit,
            offset=offset,
            scroll_filter=query_filter,
        )
        return (
            [
                {
                    "id": hit.id,
                    "payload": hit.payload,
                }
                for hit in results
            ],
            next_page_offset,
        )
    
    def delete_points(
        self,
        point_ids: List[str],
        wait: bool = True,
    ) -> Dict[str, Any]:
        """Delete points by ID."""
        return self.client.delete(
            collection_name=self.collection_name,
            points_selector=point_ids,
            wait=wait,
        )
    
    def count(self, query_filter: Optional[Filter] = None) -> int:
        """Count points in collection."""
        result = self.client.count(
            collection_name=self.collection_name,
            count_filter=query_filter,
        )
        return result.count
