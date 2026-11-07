"""Photo-content coordination, independent of byte-store and database providers."""
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
from typing import Protocol
from uuid import UUID

from .images import ImageStore, ImageNotFound, InvalidImage, prepare_image


@dataclass(frozen=True)
class ContentBinding:
    inspection_id: UUID
    photo_id: UUID
    original_sha256: str = field(repr=False)
    byte_length: int
    verified_media_type: str
    bound_at: datetime


class ContentBindings(Protocol):
    """Detached metadata only; each operation closes its transaction on return."""

    def get_content_binding(self, photo_id: UUID) -> ContentBinding | None: ...

    def bind_content_identity(
        self, inspection_id: UUID, photo_id: UUID, *, original_sha256: str,
        byte_length: int, verified_media_type: str,
    ) -> None: ...


class PhotoContent:
    """Shared verified ImageSource for analysis, HTTP display, and reports."""

    def __init__(self, store: ImageStore, bindings: ContentBindings | None = None):
        self._store = store
        self._bindings = bindings

    def read(self, photo_id: UUID) -> bytes:
        # Resolve metadata first; no DB connection is held during byte access.
        binding = (
            self._bindings.get_content_binding(photo_id)
            if self._bindings is not None else None
        )
        if self._bindings is not None and binding is None:
            raise ImageNotFound("No content identity bound to photo")
        raw = self._store.read(photo_id)
        if binding is not None and (
            len(raw) != binding.byte_length
            or hashlib.sha256(raw).hexdigest() != binding.original_sha256
        ):
            raise InvalidImage("Stored bytes do not match photo content identity")
        return raw

    def upload(self, inspection_id: UUID, photo_id: UUID, raw: bytes) -> None:
        # Decode before DB work. Commit identity before attempting byte insertion.
        prepared = prepare_image(raw)
        if self._bindings is not None:
            self._bindings.bind_content_identity(
                inspection_id, photo_id,
                original_sha256=prepared.original_sha256,
                byte_length=len(raw),
                verified_media_type=(
                    "image/png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
                ),
            )
        self._store.bind(photo_id, raw)
