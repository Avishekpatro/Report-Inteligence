"""End-to-end offline fill: synthetic bundle → HTML (no MCP)."""

from __future__ import annotations

import fill_stability_report as fill


def test_build_report_minimal_internal_bundle(minimal_internal_bundle):
    html_out, meta_out = fill.build_report(minimal_internal_bundle)

    assert "<!DOCTYPE html>" in html_out
    assert "{{" not in html_out
    assert "1470" in html_out
    assert "OTV-Prod" in html_out or "AT" in html_out
    assert "bar" in html_out  # console_issue_title → last segment

    top = meta_out.get("top_fatal")
    assert top is not None
    assert top["events"] == 10
    assert meta_out.get("report_title")


def test_build_report_rejects_non_internal(minimal_internal_bundle):
    bundle = dict(minimal_internal_bundle)
    bundle["meta"] = {**bundle["meta"], "catalog": "prod"}
    try:
        fill.build_report(bundle)
        raise AssertionError("expected SystemExit for non-internal catalog")
    except SystemExit as exc:
        assert "internal" in str(exc).lower()
