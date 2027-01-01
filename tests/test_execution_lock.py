from __future__ import annotations

import hashlib

import pytest

from zdi.execution_lock import LOCK_KEY, ExecutionLockError, paper_execution_lock


class Body:
    def __init__(self, value: bytes):
        self.value = value

    def read(self):
        return self.value


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def _etag(self, value: bytes) -> str:
        return '"' + hashlib.md5(value).hexdigest() + '"'

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        if kwargs.get("IfNoneMatch") == "*" and Key in self.objects:
            raise RuntimeError("PreconditionFailed")
        if kwargs.get("IfMatch") and self._etag(self.objects[Key]) != kwargs["IfMatch"]:
            raise RuntimeError("PreconditionFailed")
        self.objects[Key] = Body
        return {"ETag": self._etag(Body)}

    def get_object(self, *, Bucket, Key):
        value = self.objects[Key]
        return {"Body": Body(value), "ETag": self._etag(value)}

    def delete_object(self, *, Bucket, Key, IfMatch):
        if self._etag(self.objects[Key]) != IfMatch:
            raise RuntimeError("PreconditionFailed")
        del self.objects[Key]


def test_paper_mutex_is_exclusive_and_releases_on_success():
    s3 = FakeS3()

    def attempt_second_owner():
        with paper_execution_lock(s3, "zdi-state"):
            pass

    with paper_execution_lock(s3, "zdi-state"):
        assert LOCK_KEY in s3.objects
        with pytest.raises(ExecutionLockError, match="already held"):
            attempt_second_owner()
    assert LOCK_KEY not in s3.objects


def test_paper_mutex_releases_after_exception():
    s3 = FakeS3()

    def fail_inside_lock():
        with paper_execution_lock(s3, "zdi-state"):
            raise ValueError("stop")

    with pytest.raises(ValueError):
        fail_inside_lock()
    assert LOCK_KEY not in s3.objects


def test_paper_mutex_fails_closed_when_bucket_missing():
    def attempt_without_bucket():
        with paper_execution_lock(FakeS3(), ""):
            pass

    with pytest.raises(ExecutionLockError, match="ZDI_STATE_BUCKET"):
        attempt_without_bucket()


def test_paper_mutex_does_not_release_replaced_owner_lock():
    class ReplacedLockS3(FakeS3):
        def get_object(self, *, Bucket, Key):
            value = self.objects[Key]
            self.objects[Key] = b'{"owner":"other-process"}'
            return {"Body": Body(value), "ETag": self._etag(value)}

    s3 = ReplacedLockS3()
    def attempt_with_replaced_lock():
        with paper_execution_lock(s3, "zdi-state"):
            pass

    with pytest.raises(ExecutionLockError, match="safely released"):
        attempt_with_replaced_lock()
    assert LOCK_KEY in s3.objects
