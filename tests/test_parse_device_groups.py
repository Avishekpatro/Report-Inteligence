"""Crashlytics device-group parsing (Android flat + Apple subgroups)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp"))

import crashlytics_server as cs  # noqa: E402


def test_parse_android_flat_device_groups():
    payload = {
        "groups": [
            {
                "metrics": {"eventsCount": 9},
                "device": {
                    "displayName": "samsung (SM-F741B)",
                    "marketingName": "SM-F741B",
                },
            },
            {
                "metrics": [{"eventsCount": "3"}],
                "device": {
                    "displayName": "Google (Pixel 7)",
                    "marketingName": "Pixel 7",
                },
            },
        ]
    }
    rows = cs._parse_device_groups(payload)
    assert [r["displayName"] for r in rows] == [
        "samsung (SM-F741B)",
        "Google (Pixel 7)",
    ]
    assert rows[0]["eventsCount"] == 9
    assert rows[1]["eventsCount"] == 3
    assert rows[0]["marketingName"] == "SM-F741B"


def test_parse_apple_subgroup_device_groups():
    payload = {
        "groups": [
            {
                "metrics": [{"eventsCount": "6"}],
                "subgroups": [
                    {
                        "metrics": [{"eventsCount": "6"}],
                        "device": {
                            "manufacturer": "Apple",
                            "model": "tvOS Simulator",
                            "displayName": "Apple (tvOS Simulator)",
                            "marketingName": "tvOS Simulator",
                        },
                    }
                ],
                "operatingSystem": {"deviceType": "CATEGORY_TV"},
            }
        ]
    }
    rows = cs._parse_device_groups(payload)
    assert len(rows) == 1
    assert rows[0]["displayName"] == "Apple (tvOS Simulator)"
    assert rows[0]["eventsCount"] == 6
    assert rows[0]["marketingName"] == "tvOS Simulator"


def test_parse_apple_multi_device_subgroups_dedupes():
    payload = {
        "groups": [
            {
                "metrics": [{"eventsCount": "2"}],
                "subgroups": [
                    {
                        "metrics": [{"eventsCount": "1"}],
                        "device": {
                            "displayName": "Apple (iPhone17,3)",
                            "marketingName": "iPhone 16",
                        },
                    },
                    {
                        "metrics": [{"eventsCount": "1"}],
                        "device": {
                            "displayName": "Apple (iPhone13,2)",
                            "marketingName": "iPhone 12",
                        },
                    },
                ],
            },
            {
                "metrics": [{"eventsCount": "1"}],
                "subgroups": [
                    {
                        "metrics": [{"eventsCount": "1"}],
                        "device": {
                            "displayName": "Apple (iPhone17,3)",
                            "marketingName": "iPhone 16",
                        },
                    }
                ],
            },
        ]
    }
    rows = cs._parse_device_groups(payload)
    assert [r["displayName"] for r in rows] == [
        "Apple (iPhone17,3)",
        "Apple (iPhone13,2)",
    ]
    assert rows[0]["eventsCount"] == 1
