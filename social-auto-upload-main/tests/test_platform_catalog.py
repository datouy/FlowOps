# -*- coding: utf-8 -*-
"""Contract checks for the platform capabilities consumed by the web UI."""
from __future__ import annotations

from account_store import PLATFORMS
from myUtils.platform_registry import PLATFORM_META
from openapi_spec import build_spec
from platform_catalog import build_catalog


def test_catalog_covers_every_registered_publisher():
    catalog = build_catalog()
    assert {item["type"] for item in catalog} == set(PLATFORM_META)
    assert {item["type"] for item in catalog} == set(PLATFORMS)


def test_catalog_exposes_the_limits_and_capabilities_the_ui_needs():
    by_type = {item["type"]: item for item in build_catalog()}
    assert by_type[1]["supportsImageText"] is True
    assert by_type[1]["supportsArticle"] is False
    assert by_type[1]["titleMaxLength"] == 30
    assert by_type[2]["supportsDraft"] is True
    assert by_type[5]["supportsTimer"] is False
    assert by_type[5]["supportsArticle"] is False
    assert by_type[6]["supportsArticle"] is False
    assert by_type[8]["titleMaxLength"] == 100


def test_catalog_contains_no_credentials_or_account_scope_data():
    for item in build_catalog():
        assert not {"cookie", "accountIds", "secret", "token"} & set(item)


def test_openapi_documents_platform_and_webhook_contracts():
    paths = build_spec("http://localhost")["paths"]
    for path in (
        "/api/v2/platforms",
        "/api/v2/webhooks",
        "/api/v2/webhooks/subscribe",
        "/api/v2/webhooks/unsubscribe",
        "/api/v2/webhooks/emit",
    ):
        assert path in paths
