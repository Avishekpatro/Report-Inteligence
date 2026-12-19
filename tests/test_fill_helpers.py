"""Offline unit tests for fill_stability_report helpers (no MCP / network)."""

from __future__ import annotations

import re

import pytest

import fill_stability_report as fill


def test_join_natural():
    assert fill.join_natural([]) == "—"
    assert fill.join_natural(["AT"]) == "AT"
    assert fill.join_natural(["AT", "HU"]) == "AT and HU"
    assert fill.join_natural(["AT", "HU", "PL"]) == "AT, HU and PL"


def test_join_slash_and_natco_label():
    assert fill.join_slash(["AT", "HU"]) == "AT / HU"
    assert fill.natco_label({"natcos": ["AT"]}) == "AT"
    assert fill.natco_label({"natcos": ["AT", "HU"]}) == "AT / HU"
    assert fill.is_multi_natco({"natcos": ["AT", "HU"]}) is True
    assert fill.is_multi_natco({"natcos": ["AT"]}) is False


def test_short_version():
    assert fill.short_version("2.0.1470", "1470") == "1470"
    assert fill.short_version("2.0.1470 (15740)", None) == "1470"
    assert fill.short_version(None, "1460") == "1460"


def test_issue_builds_cell_no_counts_no_summary():
    assert (
        fill.issue_builds_cell(
            {
                "builds": [
                    {"build": "15579", "events": 9},
                    {"build": "15572", "events": 1},
                ]
            },
            version_short="AT · 1460",
        )
        == "<td>AT · 1460 · 15579, 15572</td>"
    )
    # Legacy summary label with empty builds → em dash
    assert (
        fill.issue_builds_cell(
            {"builds": [], "builds_label": "1470 · 15 builds"},
            version_short="AT · 1470",
        )
        == "<td>—</td>"
    )
    # Legacy label with counts / +more stripped when builds missing
    assert (
        fill.issue_builds_cell(
            {
                "builds": [],
                "builds_label": "1470 · 15732 (5), 15563 (3) +10 more",
            },
            version_short="AT · 1470",
        )
        == "<td>AT · 1470 · 15732, 15563</td>"
    )


def test_unique_fatal_counts_by_natco_release():
    cells = [
        {
            "natco": "AT",
            "version_resolved": "2.0.1450",
            "top_issues_fatal": [
                {"id": "a", "events": 2},
                {"id": "a", "events": 1},  # duplicate id same cell → once
                {"id": "b", "events": 3},
            ],
        },
        {
            "natco": "HU",
            "version_resolved": "2.0.1450",
            "top_issues_fatal": [{"id": "a", "events": 9}],  # same id, other NatCo → count
        },
        {
            "natco": "AT",
            "version_resolved": "2.0.1460",
            "top_issues_fatal": [{"id": "a", "events": 1}],  # same id, other release → count
        },
        {
            "natco": "PL",
            "version_resolved": "2.0.1460",
            "top_issues_fatal": [],
        },
    ]
    releases, natcos, counts = fill.unique_fatal_counts_by_natco_release(cells)
    assert releases == ["1450", "1460"]
    assert natcos == ["AT", "HU", "PL"]
    assert counts[("1450", "AT")] == 2
    assert counts[("1450", "HU")] == 1
    assert counts[("1450", "PL")] == 0
    assert counts[("1460", "AT")] == 1
    assert counts[("1460", "PL")] == 0

    html = fill.render_fatal_natco_release_summary(cells)
    assert "Unique Fatal Crash Issues by NATCO &amp; Release" in html
    assert "<th class=\"num\">AT</th>" in html
    assert "<th class=\"num\">Total</th>" in html
    # 1450 row total = 2+1+0 = 3
    assert re.search(r"<td>1450</td>.*?<td class=\"num\">3</td>", html, re.S)
    # Grand total row: AT=3, HU=1, PL=0 → 4 (visually distinct via matrix-total)
    assert 'class="matrix-total"' in html
    assert re.search(
        r'<tr class="matrix-total"><td>Total</td>.*?'
        r'<td class="num">3</td><td class="num">1</td><td class="num">0</td>'
        r'<td class="num">4</td>',
        html,
        re.S,
    )


def test_sort_cells_by_natco_env_version():
    cells = [
        {"natco": "HU", "env_tier": "Prod", "version_resolved": "2.0.1450", "version_requested": "1450"},
        {"natco": "AT", "env_tier": "QA", "version_resolved": "2.0.1470", "version_requested": "1470"},
        {"natco": "AT", "env_tier": "Prod", "version_resolved": "2.0.1460", "version_requested": "1460"},
        {"natco": "AT", "env_tier": "Prod", "version_resolved": "2.0.1470", "version_requested": "1470"},
    ]
    ordered = fill.sort_cells(cells)
    keys = [
        (c["natco"], c["env_tier"], fill.short_version(c["version_resolved"], c["version_requested"]))
        for c in ordered
    ]
    assert keys == [
        ("AT", "QA", "1470"),
        ("AT", "Prod", "1460"),
        ("AT", "Prod", "1470"),
        ("HU", "Prod", "1450"),
    ]


def test_find_top_fatal():
    cells = [
        {
            "top_issues_fatal": [
                {"id": "a", "events": 3, "title": "low"},
                {"id": "b", "events": 9, "title": "high"},
            ]
        },
        {"top_issues_fatal": [{"id": "c", "events": 5, "title": "mid"}]},
    ]
    top = fill.find_top_fatal(cells)
    assert top is not None
    assert top["id"] == "b"
    assert fill.find_top_fatal([]) is None


def test_aggregate_cross_scope_shared_natcos():
    cells = [
        {
            "natco": "AT",
            "top_issues_fatal": [
                {"id": "shared", "title": "SameCrash", "events": 4, "uri": "u1"},
                {"id": "only-at", "title": "ATOnly", "events": 99, "uri": "u2"},
            ],
        },
        {
            "natco": "HU",
            "top_issues_fatal": [
                {"id": "shared", "title": "SameCrash", "events": 6, "uri": "u1"},
            ],
        },
    ]
    shared = fill.aggregate_cross_scope_issues(cells, scope_key="natco")
    assert len(shared) == 1
    assert shared[0]["id"] == "shared"
    assert shared[0]["total_events"] == 10
    assert shared[0]["scopes"] == {"AT", "HU"}


def test_cells_for_summary_matrix_skips_empty_top_fatal():
    cells = [
        {"natco": "AT", "top_issues_fatal": [{"id": "a", "title": "Foo"}]},
        {"natco": "HU", "top_issues_fatal": []},
        {"natco": "PL"},
        {"natco": "HR", "top_issues_fatal": [{"id": "b", "title": "Bar"}]},
    ]
    kept = fill.cells_for_summary_matrix(cells)
    assert [c["natco"] for c in kept] == ["AT", "HR"]


def test_assert_no_placeholders_ok_and_fail():
    fill.assert_no_placeholders("<html>ok</html>")
    with pytest.raises(SystemExit, match="Unfilled placeholders"):
        fill.assert_no_placeholders("left {{FOO_BAR}} here")
