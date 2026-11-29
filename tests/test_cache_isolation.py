#!/usr/bin/env python3
"""Offline checks that AI caches cannot leak answers across users."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Never make a real provider call from this test.
os.environ["GROQ_API_KEY"] = ""

from src.analyzer import MpesaAnalyzer  # noqa: E402
from src.groq_client import GroqClient, _ResponseCache  # noqa: E402


class FakeDB:
    def __init__(self, user_id: str, stamp: str):
        self.user_id = user_id
        self.stamp = stamp

    def get_user(self) -> str:
        return self.user_id

    def get_ingest_stamp(self) -> str:
        return self.stamp

    def set_user(self, user_id: str) -> None:
        self.user_id = user_id


def main() -> None:
    a1 = MpesaAnalyzer(db=FakeDB("user-a", "2026-01-01"))
    a2 = MpesaAnalyzer(db=FakeDB("user-b", "2026-01-01"))
    a3 = MpesaAnalyzer(db=FakeDB("user-a", "2026-01-02"))

    assert a1.groq._cache_ns == "user-a"
    assert a2.groq._cache_ns == "user-b"
    assert a1._cache_key("ask:x") != a2._cache_key("ask:x"), "users share analyzer cache"
    assert a1._cache_key("ask:x") != a3._cache_key("ask:x"), "stale cache survives a new import"

    cache = _ResponseCache()
    cache.set("system", "question", "answer-for-a", ttl=60, namespace="user-a")
    assert cache.get("system", "question", "user-a") == "answer-for-a"
    assert cache.get("system", "question", "user-b") is None, "response cache crossed users"
    assert cache.get("system", "question", "") is None

    print("PASS: per-user analyzer and Groq response cache isolation")


if __name__ == "__main__":
    main()
