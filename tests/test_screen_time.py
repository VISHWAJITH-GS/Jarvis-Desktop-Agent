"""
tests/test_screen_time.py — Unit tests for local privacy-preserving Screen Time tracker.
"""

from __future__ import annotations

from datetime import date, timedelta

from services.screen_time import DEFAULT_DAILY_LIMIT_SEC, ScreenTimeTracker, format_duration


def test_format_duration_variants():
    assert format_duration(0) == "0m"
    assert format_duration(25) == "<1m"
    assert format_duration(36 * 60) == "36m"
    assert format_duration(4 * 3600 + 24 * 60) == "4h 24m"


def test_screen_time_local_accumulation_and_limit(tmp_path):
    db = tmp_path / "st.db"
    enabled = {"on": True}
    tracker = ScreenTimeTracker(db_path=db, enabled_checker=lambda: enabled["on"])

    today = date.today()
    yesterday = today - timedelta(days=1)

    tracker.record_app_usage("Visual Studio Code", 1800, day=today.isoformat(), exe_name="Code.exe")
    tracker.record_app_usage("Google Chrome", 600, day=today.isoformat(), exe_name="chrome.exe")
    tracker.record_app_usage("Visual Studio Code", 600, day=today.isoformat(), exe_name="Code.exe")
    tracker.record_app_usage("Spotify", 1200, day=yesterday.isoformat(), exe_name="Spotify.exe")

    assert tracker.get_daily_limit_sec() == DEFAULT_DAILY_LIMIT_SEC
    tracker.set_daily_limit_sec(4 * 3600)
    assert tracker.get_daily_limit_sec() == 4 * 3600

    # Sample only records when enabled
    sampled = tracker.sample_once(delta_sec=5.0, probe_fn=lambda: ("Figma", "figma.exe", ""))
    assert sampled == "Figma"
    enabled["on"] = False
    assert tracker.sample_once(delta_sec=5.0, probe_fn=lambda: ("Figma", "figma.exe", "")) is None

    summary = tracker.get_summary(target_day=today)
    assert summary["apps_count"] == 3
    assert summary["top_app"]["name"] == "Visual Studio Code"
    assert summary["total_sec"] == 3005.0
    assert summary["total_formatted"] == "50m"
    assert len(summary["week"]) == 7
    assert summary["week"][-1]["is_today"] is True
    assert summary["week"][-1]["seconds"] == 3005.0
    assert summary["week"][-2]["seconds"] == 1200.0
