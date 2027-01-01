"""Fail-closed S3 mutex for Paper scan and guardian critical sections."""
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

LOCK_KEY = "zdi/locks/paper-execution.json"


class ExecutionLockError(RuntimeError):
    """Raised when exclusive Paper execution ownership cannot be established."""


@contextmanager
def paper_execution_lock(s3: Any, bucket: str) -> Iterator[str]:
    """Acquire a non-expiring S3 mutex; crashes leave a manual-review lock behind."""
    if not bucket or not bucket.strip():
        raise ExecutionLockError("ZDI_STATE_BUCKET is required for the Paper execution lock.")
    owner = str(uuid.uuid4())
    body = json.dumps({
        "owner": owner,
        "created_at": datetime.now(UTC).isoformat(),
        "purpose": "serialize ZDI Paper scan and guardian",
    }, separators=(",", ":")).encode("utf-8")
    try:
        response = s3.put_object(
            Bucket=bucket.strip(),
            Key=LOCK_KEY,
            Body=body,
            ContentType="application/json",
            ServerSideEncryption="AES256",
            IfNoneMatch="*",
        )
        etag = response.get("ETag")
        if not etag:
            raise ExecutionLockError("S3 did not return a lock ETag; exclusive ownership is unverified.")
    except ExecutionLockError:
        raise
    except Exception as exc:
        raise ExecutionLockError("Paper execution lock is already held or S3 state is unavailable.") from exc
    try:
        yield owner
    finally:
        try:
            current = s3.get_object(Bucket=bucket.strip(), Key=LOCK_KEY)
            state = json.loads(current["Body"].read().decode("utf-8"))
            current_etag = current.get("ETag")
            if state.get("owner") != owner or current_etag != etag:
                raise ExecutionLockError("Paper execution lock ownership changed; refusing to release another owner's lock.")
            s3.delete_object(Bucket=bucket.strip(), Key=LOCK_KEY, IfMatch=etag)
        except ExecutionLockError:
            raise
        except Exception as exc:
            raise ExecutionLockError("Paper execution lock could not be safely released; operator review is required.") from exc
