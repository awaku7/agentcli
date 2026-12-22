"""Unit tests for UCP protocol version selection and negotiation.

Pins the dual-version negotiation (2026-04-08 and 2026-08-25):

- version selection picks the most recent mutually supported
  version from the business's ``version`` and ``supported_versions``
  keys, following the leaf profile when an older version is selected;
- a leaf whose declared version differs from the selected key must
  not be used, and no mutual version is an error;
- capability negotiation is an exact-version intersection: the
  latest shared version wins, a capability with no shared version
  is excluded;
- ``dev.ucp.*`` entries whose version differs from their own
  profile's ``ucp.version`` are rejected before intersecting (the
  release-snapshot version-match rule), while third-party
  capabilities version independently;
- extensions whose ``extends`` parents are not negotiated are
  pruned, transitively;
- the per-version platform profiles are internally consistent
  snapshots (every ``dev.ucp.*`` entry at the profile's version).
"""

from __future__ import annotations

import copy
import json

import pytest

from uagent.tools import ucp_discover_tool, ucp_shared
from uagent.tools.ucp_shared import (
    UCPError,
    UCPRecoverableError,
    UCPUnrecoverableError,
)

APRIL = "2026-04-08"
AUG = "2026-08-25"

SHOPPING_CAPS = (
    "dev.ucp.shopping.checkout",
    "dev.ucp.shopping.cart",
    "dev.ucp.shopping.catalog.search",
    "dev.ucp.shopping.catalog.lookup",
    "dev.ucp.shopping.order",
)


def _business_profile(version, cap_versions=None, **extra_ucp):
    """Build a business profile whose caps sit at the given versions."""
    caps = {}
    for name in SHOPPING_CAPS:
        cap_version = (cap_versions or {}).get(name, version)
        caps[name] = [{"version": cap_version, "spec": "", "schema": ""}]
    ucp = {"version": version, "capabilities": caps, "payment_handlers": {}}
    ucp.update(extra_ucp)
    return {"ucp": ucp}


def test_negotiate_april_business_at_april():
    business = _business_profile(APRIL)
    negotiated = ucp_shared.negotiate_capabilities(business)
    assert set(negotiated) == set(SHOPPING_CAPS)
    for entries in negotiated.values():
        assert [entry["version"] for entry in entries] == [APRIL]


def test_negotiate_aug_business_at_aug():
    business = _business_profile(AUG)
    negotiated = ucp_shared.negotiate_capabilities(business)
    assert set(negotiated) == set(SHOPPING_CAPS)
    for entries in negotiated.values():
        assert [entry["version"] for entry in entries] == [AUG]


def test_negotiate_rejects_version_mismatched_dev_ucp_entries():
    # An Aug snapshot profile must declare Aug on every dev.ucp.*
    # entry; the April checkout entry is rejected as not present, so
    # checkout cannot be negotiated even though the name matches.
    business = _business_profile(AUG, cap_versions={"dev.ucp.shopping.checkout": APRIL})
    negotiated = ucp_shared.negotiate_capabilities(business)
    assert "dev.ucp.shopping.checkout" not in negotiated
    assert set(negotiated) == set(SHOPPING_CAPS) - {"dev.ucp.shopping.checkout"}


def test_negotiate_explicit_platform_profile_of_other_version_is_empty():
    # April business against the Aug platform profile: no dev.ucp.*
    # capability shares a version, so the intersection is empty.
    business = _business_profile(APRIL)
    platform = ucp_shared.build_platform_profile(version=AUG)
    assert ucp_shared.negotiate_capabilities(business, platform) == {}


def test_negotiate_third_party_versions_intersect_independently():
    # Third-party capabilities are not bound to ucp.version: their
    # versions intersect exactly, and the latest shared one wins.
    business = _business_profile(AUG)
    business["ucp"]["capabilities"]["com.example.loyalty"] = [
        {"version": "2026-06-15", "spec": "", "schema": ""},
        {"version": "2027-01-01", "spec": "", "schema": ""},
    ]
    platform = ucp_shared.build_platform_profile(version=AUG)
    platform["ucp"]["capabilities"]["com.example.loyalty"] = [
        {"version": "2026-06-15", "spec": "", "schema": ""},
        {"version": "2027-01-01", "spec": "", "schema": ""},
    ]
    negotiated = ucp_shared.negotiate_capabilities(business, platform)
    assert [e["version"] for e in negotiated["com.example.loyalty"]] == ["2027-01-01"]


def test_negotiate_third_party_without_shared_version_is_excluded():
    business = _business_profile(AUG)
    business["ucp"]["capabilities"]["com.example.loyalty"] = [
        {"version": "2027-01-01", "spec": "", "schema": ""}
    ]
    platform = ucp_shared.build_platform_profile(version=AUG)
    platform["ucp"]["capabilities"]["com.example.loyalty"] = [
        {"version": "2026-06-15", "spec": "", "schema": ""}
    ]
    negotiated = ucp_shared.negotiate_capabilities(business, platform)
    assert "com.example.loyalty" not in negotiated


def test_negotiate_prunes_orphaned_extensions_transitively():
    fulfillment = {
        "version": AUG,
        "spec": "",
        "schema": "",
        "extends": "dev.ucp.shopping.checkout",
    }
    discount = {
        "version": AUG,
        "spec": "",
        "schema": "",
        "extends": "dev.ucp.shopping.fulfillment",
    }
    business = _business_profile(AUG)
    business["ucp"]["capabilities"]["dev.ucp.shopping.fulfillment"] = [fulfillment]
    business["ucp"]["capabilities"]["dev.ucp.shopping.discount"] = [discount]

    # Without checkout on the platform side, fulfillment is orphaned
    # and discount (which extends fulfillment) is pruned with it.
    platform = ucp_shared.build_platform_profile(
        capabilities=["dev.ucp.shopping.cart"], version=AUG
    )
    platform["ucp"]["capabilities"]["dev.ucp.shopping.fulfillment"] = [fulfillment]
    platform["ucp"]["capabilities"]["dev.ucp.shopping.discount"] = [discount]
    negotiated = ucp_shared.negotiate_capabilities(business, platform)
    assert "dev.ucp.shopping.fulfillment" not in negotiated
    assert "dev.ucp.shopping.discount" not in negotiated

    # With checkout negotiated, both extensions survive.
    platform = ucp_shared.build_platform_profile(version=AUG)
    platform["ucp"]["capabilities"]["dev.ucp.shopping.fulfillment"] = [fulfillment]
    platform["ucp"]["capabilities"]["dev.ucp.shopping.discount"] = [discount]
    negotiated = ucp_shared.negotiate_capabilities(business, platform)
    assert "dev.ucp.shopping.fulfillment" in negotiated
    assert "dev.ucp.shopping.discount" in negotiated


def test_select_protocol_version_prefers_most_recent_mutual():
    business = _business_profile(
        AUG, supported_versions={APRIL: "https://biz.example/.well-known/ucp/april"}
    )
    assert ucp_shared.select_protocol_version(business) == AUG

    business = _business_profile(APRIL)
    assert ucp_shared.select_protocol_version(business) == APRIL


def test_select_protocol_version_falls_back_to_supported_versions():
    business = _business_profile(
        "2027-01-01",
        supported_versions={
            APRIL: "https://biz.example/.well-known/ucp/april",
            AUG: "https://biz.example/.well-known/ucp/aug",
        },
    )
    assert ucp_shared.select_protocol_version(business) == AUG


def test_select_protocol_version_none_without_mutual_version():
    business = _business_profile("2026-01-23")
    assert ucp_shared.select_protocol_version(business) is None


def test_resolve_business_profile_uses_root_when_version_matches(monkeypatch):
    def fail_fetch(url):  # pragma: no cover - must not be called
        raise AssertionError(f"unexpected leaf fetch: {url}")

    monkeypatch.setattr(ucp_shared, "_fetch_profile_document", fail_fetch)
    business = _business_profile(APRIL)
    profile, version = ucp_shared.resolve_business_profile(
        "https://biz.example", business
    )
    assert profile is business
    assert version == APRIL


def test_resolve_business_profile_follows_supported_versions_leaf(monkeypatch):
    leaf = _business_profile(AUG)
    fetched = []

    def fake_fetch(url):
        fetched.append(url)
        return leaf

    monkeypatch.setattr(ucp_shared, "_fetch_profile_document", fake_fetch)
    root = _business_profile(
        "2027-01-01",
        supported_versions={AUG: "https://biz.example/.well-known/ucp/2026-08-25"},
    )
    profile, version = ucp_shared.resolve_business_profile("https://biz.example", root)
    assert profile is leaf
    assert version == AUG
    assert fetched == ["https://biz.example/.well-known/ucp/2026-08-25"]


def test_resolve_business_profile_rejects_mismatched_leaf(monkeypatch):
    monkeypatch.setattr(
        ucp_shared,
        "_fetch_profile_document",
        lambda url: _business_profile(APRIL),
    )
    root = _business_profile(
        "2027-01-01",
        supported_versions={AUG: "https://biz.example/.well-known/ucp/2026-08-25"},
    )
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared.resolve_business_profile("https://biz.example", root)


def test_resolve_business_profile_rejects_cross_host_leaf(monkeypatch):
    # A leaf URI pointing at another host must not even be fetched:
    # the leaf's endpoints receive later (possibly credentialed)
    # calls, so adopting a cross-host leaf would move them.
    def fail_fetch(url):  # pragma: no cover - must not be called
        raise AssertionError(f"cross-host leaf must not be fetched: {url}")

    monkeypatch.setattr(ucp_shared, "_fetch_profile_document", fail_fetch)
    root = _business_profile(
        "2027-01-01",
        supported_versions={AUG: "https://other.example/.well-known/ucp/2026-08-25"},
    )
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared.resolve_business_profile("https://biz.example", root)


@pytest.mark.parametrize(
    "leaf_url",
    [
        "http://biz.example/leaf",
        "https://biz.example:8443/leaf",
        "http://biz.example:8080/leaf",
    ],
)
def test_resolve_business_profile_rejects_other_origin_leaf(monkeypatch, leaf_url):
    def fail_fetch(url):  # pragma: no cover - must not be called
        raise AssertionError(f"leaf must not be fetched: {url}")

    monkeypatch.setattr(ucp_shared, "_fetch_profile_document", fail_fetch)
    root = _business_profile("2027-01-01", supported_versions={AUG: leaf_url})
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared.resolve_business_profile("https://biz.example", root)


@pytest.mark.parametrize(
    ("business_url", "leaf_url"),
    [
        ("https://biz.example", "https://BIZ.example:443/leaf"),
        ("https://biz.example", "/leaf"),
        ("http://biz.example", "https://biz.example/leaf"),
    ],
)
def test_resolve_business_profile_accepts_same_origin_leaf(
    monkeypatch, business_url, leaf_url
):
    leaf = _business_profile(AUG)
    monkeypatch.setattr(ucp_shared, "_fetch_profile_document", lambda url: leaf)
    root = _business_profile("2027-01-01", supported_versions={AUG: leaf_url})
    assert ucp_shared.resolve_business_profile(business_url, root) == (leaf, AUG)


def test_resolve_business_profile_without_mutual_version_raises():
    root = _business_profile("2026-01-23")
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared.resolve_business_profile("https://biz.example", root)


def test_fetch_profile_document_normalizes_http_errors(monkeypatch):
    # _request raises typed API errors for HTTP failures (429 ->
    # UCPRecoverableError, other statuses -> UCPError); a profile
    # document fetch is discovery, so both must surface as the
    # resolver's documented UCPUnrecoverableError.
    def raise_recoverable(*args, **kwargs):
        raise UCPRecoverableError("Rate limited", status_code=429)

    monkeypatch.setattr(ucp_shared, "_request", raise_recoverable)
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared._fetch_profile_document(
            "https://biz.example/.well-known/ucp/leaf-429"
        )

    def raise_plain(*args, **kwargs):
        raise UCPError("HTTP 404", status_code=404)

    monkeypatch.setattr(ucp_shared, "_request", raise_plain)
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared._fetch_profile_document(
            "https://biz.example/.well-known/ucp/leaf-404"
        )


def test_resolve_business_profile_normalizes_leaf_fetch_errors(monkeypatch):
    def fail_fetch(url):
        raise UCPRecoverableError("Rate limited", status_code=429)

    monkeypatch.setattr(ucp_shared, "_fetch_profile_document", fail_fetch)
    root = _business_profile(
        "2027-01-01",
        supported_versions={AUG: "https://biz.example/.well-known/ucp/2026-08-25"},
    )
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared.resolve_business_profile("https://biz.example", root)


def test_platform_profiles_are_consistent_snapshots():
    for version in ucp_shared.SUPPORTED_PROTOCOL_VERSIONS:
        profile = ucp_shared.build_platform_profile(version=version)
        assert profile["ucp"]["version"] == version
        for name, entries in profile["ucp"]["capabilities"].items():
            assert name.startswith("dev.ucp.")
            assert [entry["version"] for entry in entries] == [version]
            for entry in entries:
                assert entry["spec"].startswith(f"https://ucp.dev/{version}/")
                assert entry["schema"].startswith(f"https://ucp.dev/{version}/")


def test_build_platform_profile_defaults_to_latest_and_filters():
    profile = ucp_shared.build_platform_profile()
    assert profile["ucp"]["version"] == ucp_shared.LATEST_PROTOCOL_VERSION

    subset = ucp_shared.build_platform_profile(
        capabilities=["dev.ucp.shopping.cart", "dev.ucp.shopping.unknown"],
        version=APRIL,
    )
    assert subset["ucp"]["version"] == APRIL
    assert list(subset["ucp"]["capabilities"]) == ["dev.ucp.shopping.cart"]
    # The April entries keep the pre-existing April spec/schema URLs.
    entry = subset["ucp"]["capabilities"]["dev.ucp.shopping.cart"][0]
    assert entry["spec"] == "https://ucp.dev/2026-04-08/specification/cart"
    assert entry["schema"] == "https://ucp.dev/2026-04-08/schemas/shopping/cart.json"


def test_build_platform_profile_rejects_unknown_version():
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared.build_platform_profile(version="2026-01-23")


def test_build_platform_profile_subset_does_not_share_snapshot():
    # The explicit-capabilities path must deep-copy like the full
    # profile path does: mutating a returned subset must not reach
    # the shared stored snapshot.
    subset = ucp_shared.build_platform_profile(
        capabilities=["dev.ucp.shopping.cart"], version=APRIL
    )
    subset["ucp"]["capabilities"]["dev.ucp.shopping.cart"][0]["version"] = "bogus"
    fresh_subset = ucp_shared.build_platform_profile(
        capabilities=["dev.ucp.shopping.cart"], version=APRIL
    )
    assert (
        fresh_subset["ucp"]["capabilities"]["dev.ucp.shopping.cart"][0]["version"]
        == APRIL
    )
    full = ucp_shared.build_platform_profile(version=APRIL)
    assert full["ucp"]["capabilities"]["dev.ucp.shopping.cart"][0]["version"] == APRIL


def test_raise_for_error_tolerates_non_dict_ucp_field():
    # A malformed error body whose ``ucp`` field is a string, list
    # or number must still raise the typed fallback error, not an
    # AttributeError from probing the field for messages.
    for bad_ucp in ("oops", ["x"], 42):
        with pytest.raises(UCPError):
            ucp_shared._raise_for_error(400, {"ucp": bad_ucp}, {})
    # A dict ``ucp`` field still classifies by message severity.
    body = {
        "ucp": {
            "messages": [{"severity": "unrecoverable", "code": "x", "content": "boom"}]
        }
    }
    with pytest.raises(UCPUnrecoverableError):
        ucp_shared._raise_for_error(400, body, {})


def test_get_payment_handlers_does_not_mutate_profile():
    # The business profile is a shared (cached) document: stamping
    # the handler id on the returned entries must not write it back
    # into the profile.
    profile = {
        "ucp": {
            "payment_handlers": {
                "card": [{"version": APRIL, "type": "card"}],
                "wallet": {"version": APRIL, "type": "wallet"},
            }
        }
    }
    before = copy.deepcopy(profile)
    handlers = ucp_shared.get_payment_handlers(profile)
    assert [h["id"] for h in handlers] == ["card", "wallet"]
    assert profile == before


def test_discover_tool_reports_selected_version_and_negotiation(monkeypatch):
    business = _business_profile(AUG)
    business["ucp"]["services"] = {
        "dev.ucp.shopping": [
            {"version": AUG, "transport": "rest", "endpoint": "https://biz.example/api"}
        ]
    }
    monkeypatch.setattr(ucp_discover_tool, "discover_business", lambda url: business)
    payload = json.loads(
        ucp_discover_tool.run_tool({"business_url": "https://biz.example"})
    )
    assert payload["ok"] is True, payload
    data = payload["d"]
    assert data["ucp_version"] == AUG
    assert data["supported_versions"] == [AUG]
    assert data["negotiated_count"] == len(SHOPPING_CAPS)
    assert set(data["negotiated_capabilities"]) == set(SHOPPING_CAPS)


def test_discover_tool_follows_leaf_for_older_mutual_version(monkeypatch):
    root = _business_profile(
        "2027-01-01",
        supported_versions={APRIL: "https://biz.example/.well-known/ucp/april"},
    )
    leaf = _business_profile(APRIL)
    monkeypatch.setattr(ucp_discover_tool, "discover_business", lambda url: root)
    monkeypatch.setattr(ucp_shared, "_fetch_profile_document", lambda url: leaf)
    payload = json.loads(
        ucp_discover_tool.run_tool({"business_url": "https://biz.example"})
    )
    assert payload["ok"] is True, payload
    data = payload["d"]
    assert data["ucp_version"] == APRIL
    assert data["supported_versions"] == [APRIL, "2027-01-01"]
    assert data["negotiated_count"] == len(SHOPPING_CAPS)


def test_discover_tool_reports_leaf_fetch_http_error(monkeypatch):
    # A leaf fetch that fails with an HTTP error (here a 429, which
    # _request surfaces as UCPRecoverableError) must come back as the
    # tool's structured version_unsupported error, not raise.
    root = _business_profile(
        "2027-01-01",
        supported_versions={APRIL: "https://biz.example/.well-known/ucp/april"},
    )

    def fail_fetch(url):
        raise UCPRecoverableError("Rate limited", status_code=429)

    monkeypatch.setattr(ucp_discover_tool, "discover_business", lambda url: root)
    monkeypatch.setattr(ucp_shared, "_fetch_profile_document", fail_fetch)
    payload = json.loads(
        ucp_discover_tool.run_tool({"business_url": "https://biz.example"})
    )
    assert payload["ok"] is False, payload
    assert payload["d"]["error"]["code"] == "version_unsupported"
