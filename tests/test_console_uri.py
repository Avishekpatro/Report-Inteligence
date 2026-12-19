"""Console-friendly Crashlytics issue URL helpers."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fill_stability_report as fill  # noqa: E402


def test_fill_console_friendly_issue_uri_matches_dashboard_shape():
    uri = fill.console_friendly_issue_uri(
        project_id="at-onetv-android",
        platform="android",
        package="com.telekom.onetv.at.prodDebug",
        issue_id="9a6c0bca53515b6a351637ab5fc67857",
        time_slug="90d",
        version_display="2.0.1450 (15528)",
        error_type="FATAL",
    )
    assert uri.startswith(
        "https://console.firebase.google.com/project/at-onetv-android/"
        "crashlytics/app/android:com.telekom.onetv.at.prodDebug/issues/"
        "9a6c0bca53515b6a351637ab5fc67857?"
    )
    assert "types=crash" in uri
    assert "time=90d" in uri
    assert "versions=2.0.1450%20(15528)" in uri
    assert "1:815458974522" not in uri
    assert ";" not in uri


def test_fill_rewrite_bundle_issue_uris(minimal_internal_bundle: dict):
    cell = minimal_internal_bundle["cells"][0]
    cell["package"] = "com.telekom.onetv.at.prodDebug"
    cell["project_id"] = "at-onetv-android"
    cell["platform"] = "android"
    issue = cell["top_issues_fatal"][0]
    issue["id"] = "9a6c0bca53515b6a351637ab5fc67857"
    issue["uri"] = (
        "https://console.firebase.google.com/v1/appid/project/at-onetv-android/"
        "crashlytics/app/1:815458974522:android:deadbeef/issues/"
        "9a6c0bca53515b6a351637ab5fc67857?&time=1:2&versions=a;b;c"
    )
    issue["builds"] = [{"display": "2.0.1450 (15528)", "build": "15528", "events": 14}]

    fill.rewrite_bundle_issue_uris(minimal_internal_bundle)
    uri = issue["uri"]
    assert "android:com.telekom.onetv.at.prodDebug" in uri
    assert "types=crash" in uri
    assert "time=90d" in uri
    assert "versions=2.0.1450%20(15528)" in uri
    assert ";b;c" not in uri
