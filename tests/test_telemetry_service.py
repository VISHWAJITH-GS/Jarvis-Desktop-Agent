"""
tests/test_telemetry_service.py - Comprehensive Unit & Integration Tests for Telemetry Suite
"""

import collections
import datetime
import os
import sys
import time
import pytest
from PyQt6.QtCore import QCoreApplication
from PyQt6.QtWidgets import QApplication

from core.telemetry_service import (
    TelemetryEventBus,
    TelemetryWorker,
    TelemetryService,
    get_telemetry_service,
    get_event_bus,
)


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_telemetry_event_bus_singleton():
    bus1 = get_event_bus()
    bus2 = TelemetryEventBus.get_instance()
    assert bus1 is bus2


def test_telemetry_event_bus_signals(qapp):
    bus = get_event_bus()
    received_events = []
    received_actions = []
    received_status = []
    received_perf = []
    received_errors = []

    bus.event_logged.connect(lambda e: received_events.append(e))
    bus.action_logged.connect(lambda a: received_actions.append(a))
    bus.status_pill_updated.connect(lambda s: received_status.append(s))
    bus.response_perf_updated.connect(lambda p: received_perf.append(p))
    bus.error_alert.connect(lambda err: received_errors.append(err))

    # Test event logging
    bus.emit_event("ROUTE", "route -> Google Gemini gemini-2.5-flash", level="info")
    assert len(received_events) > 0
    assert received_events[-1]["tag"] == "ROUTE"
    assert "gemini-2.5-flash" in received_events[-1]["message"]

    # Test action logging
    bus.emit_action("Play: https://open.spotify.com/track/123", category="TO", duration_ms=56, success=True)
    assert len(received_actions) > 0
    assert received_actions[-1]["checkmark"] == "✓"
    assert received_actions[-1]["category"] == "TO"
    assert received_actions[-1]["duration_ms"] == 56

    # Test status pill
    bus.emit_status_pill(connection="CORE ONLINE", agent_state="ACTING", brain_mode="HYBRID")
    assert len(received_status) > 0
    assert received_status[-1]["connection"] == "CORE ONLINE"
    assert received_status[-1]["agent_state"] == "ACTING"
    assert received_status[-1]["brain_mode"] == "HYBRID"

    # Test response perf
    bus.emit_response_perf(model="gemini-3.6-flash", latency_ms=592, requests_inc=1)
    assert len(received_perf) > 0
    assert received_perf[-1]["model"] == "gemini-3.6-flash"
    assert received_perf[-1]["latency_ms"] == 592

    # Test error alert
    bus.emit_error("Google Gemini rejected the request: Error code: 400")
    assert len(received_errors) > 0
    assert "400" in received_errors[-1]


def test_telemetry_worker_collectors(qapp):
    bus = get_event_bus()
    worker = TelemetryWorker(bus)

    # 1. System Vitals
    vitals = worker._collect_vitals()
    assert isinstance(vitals, dict)
    assert "cpu_pct" in vitals
    assert "mem_used_gb" in vitals
    assert "mem_total_gb" in vitals
    assert "mem_pct" in vitals
    assert "disks" in vitals
    assert isinstance(vitals["disks"], list)
    assert "battery_formatted" in vitals

    # 2. Net Link throughput
    net_info = worker._collect_net_throughput()
    assert isinstance(net_info, dict)
    assert "dl_rate_bps" in net_info
    assert "ul_rate_bps" in net_info
    assert "dl_formatted" in net_info
    assert "ul_formatted" in net_info
    assert "net_history" in net_info

    # 3. Process Radar
    procs = worker._collect_top_processes()
    assert isinstance(procs, list)
    assert len(procs) <= 5
    if procs:
        top_p = procs[0]
        assert "name" in top_p
        assert "ram_formatted" in top_p
        assert "cpu_pct" in top_p
        assert "angle_rad" in top_p
        assert "radius_norm" in top_p
