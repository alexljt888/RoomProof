"""Private, immutable objects using an injected caller-owned S3 client."""
from botocore.exceptions import BotoCoreError, ClientError

from ..images import (
    MAX_INPUT_BYTES, ImageAlreadyBound, ImageIntegrityError, ImageNotFound,
    ImageStorageUnavailable, ImageTooLarge, _raw_bytes,
)


class S3ObjectStore:
    def __init__(self, client, bucket: str, *, max_read_bytes: int = MAX_INPUT_BYTES):
        if not bucket or type(max_read_bytes) is not int or not 0 < max_read_bytes <= MAX_INPUT_BYTES:
            raise ValueError("Invalid object-store configuration")
        self._client = client
        self._bucket = bucket
        self._max_read_bytes = max_read_bytes

    def read(self, key: str) -> bytes:
        body = None
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            body = response["Body"]
            length = response["ContentLength"]
            if type(length) is not int or length < 0 or length > self._max_read_bytes:
                raise ImageIntegrityError("Stored content exceeds read policy")
            content = bytearray()
            while True:
                chunk = body.read(min(64 * 1024, self._max_read_bytes + 1 - len(content)))
                if not chunk:
                    break
                content.extend(chunk)
                if len(content) > self._max_read_bytes:
                    raise ImageIntegrityError("Stored content exceeds read policy")
            if len(content) != length:
                raise ImageIntegrityError("Stored content length mismatch")
            return bytes(content)
        except ClientError as exc:
            # NoSuchBucket / generic 404 / access denial are not missing photos.
            if (exc.response.get("Error", {}).get("Code") == "NoSuchKey"
                    and exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 404):
                raise ImageNotFound("Photo content unavailable") from None
            raise ImageStorageUnavailable("Image storage unavailable") from None
        except (BotoCoreError, OSError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ImageIntegrityError):
                raise
            raise ImageStorageUnavailable("Image storage unavailable") from None
        finally:
            if body is not None:
                try:
                    body.close()
                except Exception:
                    raise ImageStorageUnavailable("Image storage unavailable") from None

    def bind(self, key: str, content: bytes | bytearray) -> None:
        raw = _raw_bytes(content)
        if len(raw) > self._max_read_bytes:
            raise ImageTooLarge("Image exceeds storage bound")
        try:
            self._client.put_object(
                Bucket=self._bucket, Key=key, Body=raw,
                ContentType="application/octet-stream", IfNoneMatch="*",
            )
        except ClientError as exc:
            if (exc.response.get("Error", {}).get("Code") == "PreconditionFailed"
                    and exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 412):
                # A single bounded read distinguishes an identical duplicate from
                # corruption. Never overwrite and never retry the PUT.
                try:
                    existing = self.read(key)
                except ImageNotFound:
                    raise ImageStorageUnavailable("Image storage changed during upload") from None
                if existing != raw:
                    raise ImageIntegrityError("Stored content does not match immutable upload") from None
                raise ImageAlreadyBound("Photo content already exists") from None
            raise ImageStorageUnavailable("Image storage unavailable") from None
        except (BotoCoreError, OSError):
            raise ImageStorageUnavailable("Image storage unavailable") from None
