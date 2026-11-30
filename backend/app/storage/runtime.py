"""Explicit storage composition; no dotenv loading or bucket provisioning."""
import logging
import os
import re
from urllib.parse import urlsplit

from ..image_storage import BoundImageStore, ContentBindings
from ..images import InMemoryImageSource


class StorageConfigurationError(RuntimeError):
    """Safe startup failure; never includes configuration values."""


def compose_image_store(bindings: ContentBindings | None):
    """Return store and owned client. Memory mode never imports/constructs SDK."""
    mode = os.environ.get("ROOMPROOF_IMAGE_STORAGE", "memory")
    if mode == "memory":
        return InMemoryImageSource(), None
    if mode != "s3" or bindings is None:
        raise StorageConfigurationError("S3 image storage requires PostgreSQL; storage mode must be memory or s3")
    bucket = os.environ.get("ROOMPROOF_S3_BUCKET", "").strip()
    region = os.environ.get("ROOMPROOF_S3_REGION", "").strip()
    endpoint = os.environ.get("ROOMPROOF_S3_ENDPOINT_URL", "").strip() or None
    try:
        if (not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
                or ".." in bucket or re.fullmatch(r"\d+\.\d+\.\d+\.\d+", bucket)
                or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", region)):
            raise ValueError()
        if endpoint:
            url = urlsplit(endpoint)
            if (not url.hostname or url.username is not None or url.password is not None
                    or url.query or url.fragment or url.path not in ("", "/")
                    or (url.scheme != "https" and not (
                        url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")))):
                raise ValueError()
            _ = url.port
    except ValueError:
        raise StorageConfigurationError("Invalid or incomplete S3 storage configuration") from None

    # SDK diagnostics can include signed requests; do not emit them.
    for name in set(logging.root.manager.loggerDict) | {"boto3", "botocore", "s3transfer"}:
        if any(name == root or name.startswith(root + ".") for root in ("boto3", "botocore", "s3transfer")):
            logging.getLogger(name).disabled = True
    import boto3
    from botocore.config import Config
    from .s3 import S3ObjectStore
    client = None
    try:
        client = boto3.client(
            "s3", region_name=region, endpoint_url=endpoint,
            config=Config(
                connect_timeout=5, read_timeout=15,
                retries={"mode": "standard", "total_max_attempts": 1},
                signature_version="s3v4", s3={"addressing_style": "path"},
                ignore_configured_endpoint_urls=True,
            ),
        )
        # Read-only readiness check, not proof of write permissions/compatibility.
        client.head_bucket(Bucket=bucket)
        return BoundImageStore(S3ObjectStore(client, bucket), bindings), client
    except Exception:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        raise StorageConfigurationError("S3 startup failed; check storage configuration and access") from None
