import pytest

from account_store import PLATFORMS
from myUtils.platform_registry import supports_timer
from p0p1_ops import (
    PLATFORM_KEY_BY_TYPE,
    PLATFORM_TYPE_BY_KEY,
    _scheduled_at_for_platform,
    normalize_platform_key,
    platform_type_for_key,
)


def test_content_platform_keys_cover_every_registered_platform():
    assert PLATFORM_KEY_BY_TYPE == {key: meta["key"] for key, meta in PLATFORMS.items()}
    assert {PLATFORM_TYPE_BY_KEY[value] for value in PLATFORM_KEY_BY_TYPE.values()} == set(PLATFORMS)
    assert normalize_platform_key("channels") == "tencent"
    assert PLATFORM_TYPE_BY_KEY["channels"] == 2
    assert platform_type_for_key("channels") == 2


def test_unknown_content_platform_is_rejected_instead_of_defaulting_to_douyin():
    with pytest.raises(ValueError, match="未知平台"):
        platform_type_for_key("not-a-platform")


def test_content_submit_drops_timer_for_unsupported_platforms():
    for platform_type in PLATFORMS:
        scheduled = _scheduled_at_for_platform(
            platform_type,
            {"scheduledAt": "2026-12-05 10:00"},
            "",
        )
        assert bool(scheduled) is supports_timer(platform_type)


def test_content_submit_keeps_global_timer_for_supported_platforms():
    platform_type = next(key for key in PLATFORMS if supports_timer(key))
    assert _scheduled_at_for_platform(
        platform_type,
        {},
        "2026-12-05 10:00",
    ) == "2026-12-05 10:00"
