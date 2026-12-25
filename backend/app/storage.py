import hashlib
import shutil
from pathlib import Path
from urllib.parse import urlparse
import boto3
from botocore.config import Config as BotoConfig
from .config import Settings, get_settings


class StorageService:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._s3 = None
        if self.settings.storage_backend == "s3":
            self._s3 = boto3.client(
                "s3",
                endpoint_url=self.settings.s3_endpoint_url,
                region_name=self.settings.s3_region,
                aws_access_key_id=self.settings.s3_access_key_id,
                aws_secret_access_key=self.settings.s3_secret_access_key,
                config=BotoConfig(signature_version="s3v4"),
            )
        else:
            Path(self.settings.local_storage_dir).mkdir(parents=True, exist_ok=True)

    def presign_upload(self, key: str, content_type: str, expires_in: int = 900) -> tuple[str, dict[str, str]]:
        headers = {"Content-Type": content_type}
        if self._s3 is not None:
            url = self._s3.generate_presigned_url(
                "put_object",
                Params={"Bucket": self.settings.s3_bucket, "Key": key, "ContentType": content_type},
                ExpiresIn=expires_in,
            )
            return url, headers
        return f"/api/v1/uploads/local/{key}", headers

    def public_url(self, key: str) -> str:
        if self._s3 is not None:
            base = (self.settings.s3_public_base_url or "").rstrip("/")
            return f"{base}/{key}"
        return f"/media/{key}"

    def save_local_upload(self, key: str, data: bytes) -> None:
        path = self.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def local_path(self, key: str) -> Path:
        safe = Path(key)
        if safe.is_absolute() or ".." in safe.parts:
            raise ValueError("Invalid object key")
        return Path(self.settings.local_storage_dir) / safe

    def materialize(self, uri: str, dest: Path) -> Path:
        """Download an s3:// or local media URI to a local file for FFmpeg/worker processing."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        if uri.startswith("s3://"):
            parsed = urlparse(uri)
            bucket = parsed.netloc
            key = parsed.path.lstrip("/")
            if self._s3 is None:
                raise RuntimeError("S3 storage backend is not configured")
            self._s3.download_file(bucket, key, str(dest))
            return dest
        if uri.startswith("/media/"):
            src = self.local_path(uri[len("/media/"):])
        elif uri.startswith("local://"):
            src = self.local_path(uri[len("local://"):])
        else:
            src = Path(uri)
        if not src.exists():
            raise FileNotFoundError("Media object not found in storage")
        if src.resolve() != dest.resolve():
            shutil.copyfile(src, dest)
        return dest

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        if self._s3 is not None:
            self._s3.put_object(
                Bucket=self.settings.s3_bucket, Key=key, Body=data, ContentType=content_type
            )
            return f"s3://{self.settings.s3_bucket}/{key}"
        self.save_local_upload(key, data)
        return f"local://{key}"

    def delete_prefix(self, prefix: str) -> int:
        if self._s3 is not None:
            resp = self._s3.list_objects_v2(Bucket=self.settings.s3_bucket, Prefix=prefix)
            objects = [{"Key": o["Key"]} for o in resp.get("Contents", [])]
            if objects:
                self._s3.delete_objects(Bucket=self.settings.s3_bucket, Delete={"Objects": objects})
            return len(objects)
        root = self.local_path(prefix)
        if not root.exists():
            return 0
        count = sum(1 for p in root.rglob("*") if p.is_file())
        shutil.rmtree(root)
        return count

    @staticmethod
    def checksum(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()
