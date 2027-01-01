from __future__ import annotations

import json

import pytest

from zdi.entry_guard import EntryGuardError, require_entry_permission


class Body:
    def __init__(self, value: bytes):
        self.value = value

    def read(self):
        return self.value


class FakeS3:
    def __init__(self, value: bytes | None):
        self.value = value

    def get_object(self, *, Bucket, Key):
        if self.value is None:
            raise RuntimeError("NoSuchKey")
        return {"Body": Body(self.value)}


def test_entry_allowed_only_when_lockout_object_explicitly_unlocked():
    require_entry_permission(FakeS3(json.dumps({"locked": False}).encode()), "zdi-state")


def test_active_lockout_blocks_entries():
    with pytest.raises(EntryGuardError, match="lockout is active"):
        require_entry_permission(FakeS3(json.dumps({"locked": True}).encode()), "zdi-state")


@pytest.mark.parametrize(
    "s3,bucket",
    [
        (FakeS3(None), "zdi-state"),
        (FakeS3(b"{}"), "zdi-state"),
        (FakeS3(b'{"locked":false}'), ""),
    ],
)
def test_missing_malformed_or_unconfigured_lockout_fails_closed(s3, bucket):
    with pytest.raises(EntryGuardError):
        require_entry_permission(s3, bucket)
