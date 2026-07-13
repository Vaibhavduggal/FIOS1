"""MinIO/S3-compatible object storage client."""
import io
from typing import Optional, List, Dict, Any
from datetime import timedelta
from minio import Minio
from minio.error import S3Error
from app.core.config import get_settings

settings = get_settings()

# MinIO client instance
_minio_client: Optional[Minio] = None


def get_minio_client() -> Minio:
    """Get or create MinIO client."""
    global _minio_client
    if _minio_client is None:
        _minio_client = Minio(
            endpoint=settings.MINIO_ENDPOINT,
            access_key=settings.MINIO_ACCESS_KEY,
            secret_key=settings.MINIO_SECRET_KEY,
            secure=settings.MINIO_SECURE,
        )
    return _minio_client


class StorageClient:
    """Object storage operations using MinIO."""
    
    def __init__(
        self,
        client: Minio,
        bucket: str = settings.MINIO_BUCKET,
    ):
        self.client = client
        self.bucket = bucket
        self._ensure_bucket()
    
    def _ensure_bucket(self) -> None:
        """Ensure bucket exists."""
        if not self.client.bucket_exists(self.bucket):
            self.client.make_bucket(self.bucket)
    
    def upload_file(
        self,
        object_name: str,
        file_data: bytes,
        content_type: str = "application/octet-stream",
        metadata: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Upload file to storage."""
        try:
            data = io.BytesIO(file_data)
            stat = self.client.put_object(
                bucket_name=self.bucket,
                object_name=object_name,
                data=data,
                length=len(file_data),
                content_type=content_type,
                metadata=metadata or {},
            )
            return {
                "etag": stat.etag,
                "version_id": stat.version_id,
                "object_name": object_name,
            }
        except S3Error as e:
            raise Exception(f"Failed to upload file: {e}")
    
    def download_file(self, object_name: str) -> bytes:
        """Download file from storage."""
        try:
            response = self.client.get_object(
                bucket_name=self.bucket,
                object_name=object_name,
            )
            data = response.read()
            response.close()
            response.release_conn()
            return data
        except S3Error as e:
            raise Exception(f"Failed to download file: {e}")
    
    def delete_file(self, object_name: str) -> bool:
        """Delete file from storage."""
        try:
            self.client.remove_object(
                bucket_name=self.bucket,
                object_name=object_name,
            )
            return True
        except S3Error:
            return False
    
    def list_files(
        self,
        prefix: str = "",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """List files with optional prefix."""
        try:
            objects = self.client.list_objects(
                bucket_name=self.bucket,
                prefix=prefix,
                recursive=True,
            )
            return [
                {
                    "name": obj.object_name,
                    "size": obj.size,
                    "last_modified": obj.last_modified,
                    "etag": obj.etag,
                }
                for obj in list(objects)[:limit]
            ]
        except S3Error:
            return []
    
    def get_presigned_url(
        self,
        object_name: str,
        expires: timedelta = timedelta(hours=1),
    ) -> str:
        """Generate presigned URL for download."""
        return self.client.presigned_get_object(
            bucket_name=self.bucket,
            object_name=object_name,
            expires=expires,
        )
    
    def get_presigned_put_url(
        self,
        object_name: str,
        expires: timedelta = timedelta(hours=1),
    ) -> str:
        """Generate presigned URL for upload."""
        return self.client.presigned_put_object(
            bucket_name=self.bucket,
            object_name=object_name,
            expires=expires,
        )
    
    def copy_file(
        self,
        source: str,
        destination: str,
    ) -> Dict[str, Any]:
        """Copy file within bucket."""
        try:
            result = self.client.copy_object(
                bucket_name=self.bucket,
                object_name=destination,
                source=source,
            )
            return {
                "etag": result.etag,
                "version_id": result.version_id,
            }
        except S3Error as e:
            raise Exception(f"Failed to copy file: {e}")
    
    def get_file_stat(self, object_name: str) -> Dict[str, Any]:
        """Get file metadata/statistics."""
        try:
            stat = self.client.stat_object(
                bucket_name=self.bucket,
                object_name=object_name,
            )
            return {
                "name": stat.object_name,
                "size": stat.size,
                "etag": stat.etag,
                "content_type": stat.content_type,
                "last_modified": stat.last_modified,
                "metadata": stat.metadata,
            }
        except S3Error as e:
            raise Exception(f"Failed to get file stat: {e}")
