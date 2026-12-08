from __future__ import annotations

import schedule_suggest
from myUtils.platform_registry import PLATFORM_NAMES


def test_every_registered_platform_has_a_default_schedule(monkeypatch):
    class Connection:
        def execute(self, _sql):
            return self

        def fetchall(self):
            return []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(schedule_suggest.publish_jobs, "get_conn", Connection)

    payload = schedule_suggest.suggestions()
    platforms = {item["platform"]: item for item in payload["platforms"]}

    assert set(platforms) == set(PLATFORM_NAMES)
    for platform, name in PLATFORM_NAMES.items():
        assert platforms[platform]["name"] == name
        assert platforms[platform]["times"]
        assert platforms[platform]["source"] == "default"
