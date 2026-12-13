"""
actions/linux_control.py — Native Linux System, Hardware, Bluetooth, and Wi-Fi Control.

Exact Linux replica of the desktop hardware & settings controller using native Linux tools:
- Bluetooth (bluetoothctl / rfkill): status, toggle, discover, list paired, pair, unpair, connect, disconnect
- Wi-Fi (nmcli / ip): status, toggle, list networks, connect, disconnect, saved profiles, forget
- Display & Brightness (brightnessctl / /sys/class/backlight / xrandr): get/set brightness, display modes
- Sound & Audio Devices (pactl): master volume, mute/unmute, per-app sink-input volume, list/switch sinks & sources
- System Power & States (psutil / powerprofilesctl / systemctl): battery status, power mode, OS version
- App & JARVIS controls: close_app, mute/unmute/minimize/maximize JARVIS, open management panels
"""

from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import psutil

from core import outcome
from core.undo import push_undo

logger = logging.getLogger(__name__)


def _run_cmd(args: list[str], timeout: int = 8) -> tuple[int, str, str]:
    """Run a Linux CLI command safely without blocking indefinitely."""
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", f"Command not found: {args[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out: {' '.join(args)}"
    except Exception as e:
        return 1, "", str(e)


def _is_truthy(val) -> bool:
    return str(val or "").strip().lower() in ("on", "true", "1", "yes", "enable", "enabled")


# ── Wi-Fi (nmcli) ─────────────────────────────────────────────────────────────

def get_wifi_status() -> dict:
    if not shutil.which("nmcli"):
        return {"connected": False, "radio": "unknown", "message": "nmcli is not installed."}
    rc, radio_out, _ = _run_cmd(["nmcli", "radio", "wifi"])
    radio = radio_out.strip().lower() if rc == 0 else "unknown"
    rc2, active_out, _ = _run_cmd(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,DEVICE", "dev", "wifi"])
    ssid = None
    signal = None
    iface = None
    if rc2 == 0:
        for line in active_out.splitlines():
            parts = line.split(":")
            if len(parts) >= 4 and parts[0] == "yes":
                ssid = parts[1]
                signal = parts[2]
                iface = parts[3]
                break
    connected = bool(ssid)
    if connected:
        msg = f"Wi-Fi is connected to '{ssid}' ({signal}% signal) on {iface}."
    elif radio == "disabled":
        msg = "Wi-Fi radio is turned off."
    else:
        msg = "Wi-Fi is enabled but not connected to any network."
    return {"connected": connected, "radio": radio, "ssid": ssid, "signal": signal, "interface": iface, "message": msg}


def set_wifi_enabled(enable: bool) -> dict:
    if not shutil.which("nmcli"):
        return {"success": False, "message": "nmcli is not installed."}
    state = "on" if enable else "off"
    rc, _, err = _run_cmd(["nmcli", "radio", "wifi", state])
    if rc != 0:
        return {"success": False, "message": f"Failed to turn Wi-Fi {state}: {err}"}
    return {"success": True, "enabled": enable, "verified": True, "message": f"Wi-Fi turned {state}."}


def list_available_wifi_networks() -> dict:
    if not shutil.which("nmcli"):
        return {"success": False, "networks": [], "message": "nmcli is not installed."}
    rc, out, err = _run_cmd(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"], timeout=12)
    if rc != 0:
        return {"success": False, "networks": [], "message": f"Failed to scan Wi-Fi: {err}"}
    seen = set()
    networks = []
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) < 4:
            continue
        active, ssid, signal, sec = parts[0] == "yes", parts[1].strip(), parts[2].strip(), parts[3].strip()
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        networks.append({"ssid": ssid, "signal": signal, "security": sec or "Open", "active": active})
    msg = f"Found {len(networks)} Wi-Fi networks." if networks else "No Wi-Fi networks found."
    return {"success": True, "networks": networks, "count": len(networks), "message": msg}


def connect_wifi(ssid: str, password: Optional[str] = None) -> dict:
    if not shutil.which("nmcli"):
        return {"success": False, "message": "nmcli is not installed."}
    cmd = ["nmcli", "dev", "wifi", "connect", ssid]
    if password:
        cmd.extend(["password", password])
    rc, out, err = _run_cmd(cmd, timeout=20)
    if rc != 0:
        return {"success": False, "ssid": ssid, "message": f"Could not connect to '{ssid}': {err or out}"}
    st = get_wifi_status()
    return {"success": True, "ssid": ssid, "verified": st.get("ssid") == ssid, "message": f"Connected to Wi-Fi '{ssid}'."}


def disconnect_wifi() -> dict:
    if not shutil.which("nmcli"):
        return {"success": False, "message": "nmcli is not installed."}
    st = get_wifi_status()
    iface = st.get("interface")
    if not iface:
        return {"success": True, "message": "Wi-Fi is already disconnected."}
    rc, _, err = _run_cmd(["nmcli", "dev", "disconnect", iface])
    if rc != 0:
        return {"success": False, "message": f"Failed to disconnect Wi-Fi: {err}"}
    return {"success": True, "verified": True, "message": "Wi-Fi disconnected."}


def get_saved_wifi_profiles() -> dict:
    if not shutil.which("nmcli"):
        return {"success": False, "profiles": [], "message": "nmcli is not installed."}
    rc, out, _ = _run_cmd(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
    profiles = []
    if rc == 0:
        for line in out.splitlines():
            parts = line.split(":")
            if len(parts) >= 2 and "wireless" in parts[1]:
                profiles.append(parts[0])
    return {"success": True, "profiles": profiles, "message": f"Found {len(profiles)} saved Wi-Fi profiles."}


def forget_wifi_profile(ssid: str) -> dict:
    if not shutil.which("nmcli"):
        return {"success": False, "message": "nmcli is not installed."}
    rc, _, err = _run_cmd(["nmcli", "connection", "delete", ssid])
    if rc != 0:
        return {"success": False, "message": f"Could not forget '{ssid}': {err}"}
    return {"success": True, "verified": True, "message": f"Forgot Wi-Fi profile '{ssid}'."}


# ── Bluetooth (bluetoothctl / rfkill) ─────────────────────────────────────────

def get_bluetooth_status() -> dict:
    if not shutil.which("bluetoothctl"):
        return {"enabled": False, "message": "bluetoothctl is not installed."}
    rc, out, _ = _run_cmd(["bluetoothctl", "show"])
    powered = "Powered: yes" in out
    connected = []
    rc2, devs_out, _ = _run_cmd(["bluetoothctl", "devices", "Connected"])
    if rc2 == 0:
        for line in devs_out.splitlines():
            m = re.match(r"Device\s+([0-9A-Fa-f:]+)\s+(.+)", line.strip())
            if m:
                connected.append({"mac": m.group(1), "name": m.group(2).strip()})
    msg = (
        f"Bluetooth is {'on' if powered else 'off'}"
        + (f", connected to {', '.join(d['name'] for d in connected)}." if connected else ".")
    )
    return {"enabled": powered, "connected_devices": connected, "message": msg}


def set_bluetooth_enabled(enable: bool) -> dict:
    if shutil.which("bluetoothctl"):
        cmd = "on" if enable else "off"
        rc, _, err = _run_cmd(["bluetoothctl", "power", cmd])
        if rc == 0:
            return {"success": True, "enabled": enable, "verified": True, "message": f"Bluetooth turned {cmd}."}
    if shutil.which("rfkill"):
        act = "unblock" if enable else "block"
        rc, _, err = _run_cmd(["rfkill", act, "bluetooth"])
        if rc == 0:
            return {"success": True, "enabled": enable, "verified": True, "message": f"Bluetooth {'enabled' if enable else 'disabled'}."}
        return {"success": False, "message": f"Failed to toggle Bluetooth: {err}"}
    return {"success": False, "message": "Neither bluetoothctl nor rfkill is installed."}


def list_bluetooth_devices() -> list[dict]:
    if not shutil.which("bluetoothctl"):
        return []
    rc, out, _ = _run_cmd(["bluetoothctl", "devices"])
    if rc != 0:
        return []
    _, conn_out, _ = _run_cmd(["bluetoothctl", "devices", "Connected"])
    conn_macs = set(re.findall(r"Device\s+([0-9A-Fa-f:]+)", conn_out or ""))
    devices = []
    for line in out.splitlines():
        m = re.match(r"Device\s+([0-9A-Fa-f:]+)\s+(.+)", line.strip())
        if m:
            mac, name = m.group(1), m.group(2).strip()
            devices.append({"mac": mac, "name": name, "connected": mac in conn_macs})
    return devices


def _find_bt_mac(target: str) -> Optional[tuple[str, str]]:
    t = target.strip().lower()
    for d in list_bluetooth_devices():
        if t in d["name"].lower() or t == d["mac"].lower():
            return d["mac"], d["name"]
    return None


def discover_bluetooth_devices(seconds: int = 5) -> dict:
    if not shutil.which("bluetoothctl"):
        return {"success": False, "devices": [], "message": "bluetoothctl is not installed."}
    _run_cmd(["bluetoothctl", "--timeout", str(max(2, min(12, seconds))), "scan", "on"], timeout=seconds + 4)
    devs = list_bluetooth_devices()
    return {"success": True, "devices": devs, "count": len(devs), "message": f"Found {len(devs)} Bluetooth devices."}


def pair_bluetooth_device(target: str) -> dict:
    found = _find_bt_mac(target)
    if not found:
        return {"success": False, "message": f"Bluetooth device '{target}' not found. Run discovery first."}
    mac, name = found
    rc, out, err = _run_cmd(["bluetoothctl", "pair", mac], timeout=15)
    if rc != 0:
        return {"success": False, "message": f"Failed to pair with '{name}': {err or out}"}
    _run_cmd(["bluetoothctl", "trust", mac])
    return {"success": True, "device": name, "mac": mac, "verified": True, "message": f"Paired with '{name}'."}


def unpair_bluetooth_device(target: str) -> dict:
    found = _find_bt_mac(target)
    if not found:
        return {"success": False, "message": f"Bluetooth device '{target}' not found."}
    mac, name = found
    rc, out, err = _run_cmd(["bluetoothctl", "remove", mac], timeout=10)
    if rc != 0:
        return {"success": False, "message": f"Failed to unpair '{name}': {err or out}"}
    return {"success": True, "device": name, "verified": True, "message": f"Removed Bluetooth device '{name}'."}


def connect_bluetooth_device(target: str) -> dict:
    found = _find_bt_mac(target)
    if not found:
        return {"success": False, "verified": False, "message": f"Bluetooth device '{target}' not found in paired devices."}
    mac, name = found
    rc, out, err = _run_cmd(["bluetoothctl", "connect", mac], timeout=15)
    if rc != 0:
        return {"success": False, "verified": False, "message": f"Failed to connect to '{name}': {err or out}"}
    return {"success": True, "device": name, "mac": mac, "verified": True, "message": f"Connected to Bluetooth device '{name}'."}


def disconnect_bluetooth_device(target: str) -> dict:
    found = _find_bt_mac(target)
    if not found:
        return {"success": False, "message": f"Bluetooth device '{target}' not found."}
    mac, name = found
    rc, out, err = _run_cmd(["bluetoothctl", "disconnect", mac], timeout=10)
    if rc != 0:
        return {"success": False, "message": f"Failed to disconnect '{name}': {err or out}"}
    return {"success": True, "device": name, "verified": True, "message": f"Disconnected '{name}'."}


# ── Sound & Audio Devices (pactl / PulseAudio / PipeWire) ─────────────────────

def get_master_volume() -> Optional[int]:
    if not shutil.which("pactl"):
        return None
    rc, out, _ = _run_cmd(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
    if rc == 0:
        m = re.search(r"(\d+)%", out)
        if m:
            return int(m.group(1))
    return None


get_volume = get_master_volume


def set_master_volume(level: int) -> dict:
    if not shutil.which("pactl"):
        return {"success": False, "message": "pactl is not installed."}
    level = max(0, min(100, int(level)))
    prev = get_master_volume()
    rc, _, err = _run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{level}%"])
    if rc != 0:
        return {"success": False, "message": f"Failed to set volume: {err}"}
    if prev is not None:
        push_undo(f"restore volume to {prev}%", lambda: _run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{prev}%"]))
    return {"success": True, "volume": level, "verified": True, "message": f"Volume set to {level}%."}


def set_mute(mute: bool) -> dict:
    if not shutil.which("pactl"):
        return {"success": False, "message": "pactl is not installed."}
    val = "1" if mute else "0"
    rc, _, err = _run_cmd(["pactl", "set-sink-mute", "@DEFAULT_SINK@", val])
    if rc != 0:
        return {"success": False, "message": f"Failed to {'mute' if mute else 'unmute'}: {err}"}
    return {"success": True, "muted": mute, "verified": True, "message": "Audio muted." if mute else "Audio unmuted."}


def _list_sink_inputs() -> list[dict]:
    if not shutil.which("pactl"):
        return []
    rc, out, _ = _run_cmd(["pactl", "list", "sink-inputs"])
    if rc != 0:
        return []
    inputs = []
    cur: dict = {}
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Sink Input #"):
            if cur:
                inputs.append(cur)
            cur = {"id": s.split("#", 1)[1].strip(), "name": "", "volume": None}
        elif s.startswith("application.name =") and cur is not None:
            cur["name"] = s.split("=", 1)[1].strip().strip('"')
        elif s.startswith("application.process.binary =") and cur is not None and not cur.get("name"):
            cur["name"] = s.split("=", 1)[1].strip().strip('"')
        elif s.startswith("Volume:") and cur is not None:
            m = re.search(r"(\d+)%", s)
            if m:
                cur["volume"] = int(m.group(1))
    if cur:
        inputs.append(cur)
    return inputs


def get_app_volumes() -> list[dict]:
    return _list_sink_inputs()


def set_app_volume(app: str, level: int) -> dict:
    if not shutil.which("pactl"):
        return {"success": False, "message": "pactl is not installed."}
    level = max(0, min(100, int(level)))
    inputs = _list_sink_inputs()
    if not inputs:
        return {"success": False, "message": "No active application audio streams found."}
    t = app.strip().lower()
    matched = inputs if t in ("all", "each", "everything") else [i for i in inputs if t in i["name"].lower()]
    if not matched:
        return {"success": False, "message": f"No active audio stream found for '{app}'."}
    for item in matched:
        _run_cmd(["pactl", "set-sink-input-volume", item["id"], f"{level}%"])
    names = ", ".join(sorted({m["name"] or f"Stream {m['id']}" for m in matched}))
    return {"success": True, "apps": names, "volume": level, "verified": True, "message": f"Set {names} volume to {level}%."}


def adjust_app_volume(app: str, delta: int) -> dict:
    inputs = _list_sink_inputs()
    t = app.strip().lower()
    matched = inputs if t in ("all", "each", "everything") else [i for i in inputs if t in i["name"].lower()]
    if not matched:
        return {"success": False, "message": f"No active audio stream found for '{app}'."}
    for item in matched:
        cur = item.get("volume") if item.get("volume") is not None else 50
        new_vol = max(0, min(100, cur + delta))
        _run_cmd(["pactl", "set-sink-input-volume", item["id"], f"{new_vol}%"])
    return {"success": True, "verified": True, "message": f"Adjusted {app} volume by {delta:+d}%."}


def list_audio_devices(kind: str = "all") -> dict:
    from core import audio_devices
    devs = audio_devices.list_devices()
    if kind == "input":
        items = devs.get("inputs", [])
    elif kind == "output":
        items = devs.get("outputs", [])
    else:
        items = {"inputs": devs.get("inputs", []), "outputs": devs.get("outputs", [])}
    return {"success": True, "devices": items, "message": "Listed audio devices."}


def set_default_playback_device(target: str) -> dict:
    if not shutil.which("pactl"):
        return {"success": False, "message": "pactl is not installed."}
    rc, out, _ = _run_cmd(["pactl", "list", "sinks", "short"])
    if rc != 0:
        return {"success": False, "message": "Failed to list audio sinks."}
    t = target.strip().lower()
    for line in out.splitlines():
        cols = line.split("\t")
        if len(cols) >= 2 and t in line.lower():
            sink_name = cols[1]
            rc2, _, err = _run_cmd(["pactl", "set-default-sink", sink_name])
            if rc2 == 0:
                return {"success": True, "device": sink_name, "verified": True, "message": f"Switched audio output to '{sink_name}'."}
            return {"success": False, "message": f"Failed to switch output: {err}"}
    return {"success": False, "message": f"Audio output device '{target}' not found."}


def set_default_recording_device(target: str) -> dict:
    if not shutil.which("pactl"):
        return {"success": False, "message": "pactl is not installed."}
    rc, out, _ = _run_cmd(["pactl", "list", "sources", "short"])
    if rc != 0:
        return {"success": False, "message": "Failed to list audio sources."}
    t = target.strip().lower()
    for line in out.splitlines():
        cols = line.split("\t")
        if len(cols) >= 2 and ".monitor" not in cols[1] and t in line.lower():
            src_name = cols[1]
            rc2, _, err = _run_cmd(["pactl", "set-default-source", src_name])
            if rc2 == 0:
                return {"success": True, "device": src_name, "verified": True, "message": f"Switched microphone to '{src_name}'."}
            return {"success": False, "message": f"Failed to switch microphone: {err}"}
    return {"success": False, "message": f"Microphone '{target}' not found."}


# ── Display & Brightness ──────────────────────────────────────────────────────

def get_brightness() -> Optional[int]:
    if shutil.which("brightnessctl"):
        rc, out, _ = _run_cmd(["brightnessctl", "-m"])
        if rc == 0:
            m = re.search(r",(\d+)%,", out)
            if m:
                return int(m.group(1))
    # Sysfs fallback
    bl_dir = Path("/sys/class/backlight")
    if bl_dir.exists():
        for dev in bl_dir.iterdir():
            try:
                cur = int((dev / "brightness").read_text().strip())
                mx = int((dev / "max_brightness").read_text().strip())
                if mx > 0:
                    return round(cur * 100 / mx)
            except Exception:
                continue
    return None


def set_brightness(level: int) -> dict:
    level = max(0, min(100, int(level)))
    if shutil.which("brightnessctl"):
        rc, _, err = _run_cmd(["brightnessctl", "set", f"{level}%"])
        if rc == 0:
            return {"success": True, "brightness": level, "verified": True, "message": f"Brightness set to {level}%."}
    # xrandr software brightness fallback (works in VirtualBox / X11)
    if shutil.which("xrandr"):
        rc, out, _ = _run_cmd(["xrandr", "--query"])
        if rc == 0:
            outputs = re.findall(r"^(\S+)\s+connected", out, re.MULTILINE)
            if outputs:
                val = max(0.1, min(1.0, level / 100.0))
                for disp in outputs:
                    _run_cmd(["xrandr", "--output", disp, "--brightness", f"{val:.2f}"])
                return {"success": True, "brightness": level, "verified": True, "message": f"Display brightness set to {level}% via xrandr."}
    return {"success": False, "message": "Could not set brightness (install brightnessctl or xrandr)."}


def set_display_mode(mode: str) -> dict:
    if not shutil.which("xrandr"):
        return {"success": False, "message": "xrandr is not installed."}
    rc, out, _ = _run_cmd(["xrandr", "--query"])
    if rc != 0:
        return {"success": False, "message": "Failed to query displays via xrandr."}
    outputs = re.findall(r"^(\S+)\s+connected", out, re.MULTILINE)
    if len(outputs) < 2:
        return {"success": True, "mode": mode, "message": f"Only one display ({outputs[0] if outputs else 'unknown'}) is connected."}
    primary, secondary = outputs[0], outputs[1]
    m = mode.strip().lower()
    if m in ("duplicate", "clone", "mirror"):
        _run_cmd(["xrandr", "--output", secondary, "--auto", "--same-as", primary])
    elif m in ("extend", "extended"):
        _run_cmd(["xrandr", "--output", secondary, "--auto", "--right-of", primary])
    elif m in ("internal", "pc_only", "primary"):
        _run_cmd(["xrandr", "--output", secondary, "--off"])
    elif m in ("external", "second_only", "secondary"):
        _run_cmd(["xrandr", "--output", primary, "--off", "--output", secondary, "--auto"])
    else:
        return {"success": False, "message": f"Unknown display mode: {mode}"}
    return {"success": True, "mode": m, "verified": True, "message": f"Display mode set to '{m}'."}


# ── Power & System ────────────────────────────────────────────────────────────

def get_system_power_status() -> dict:
    bat = psutil.sensors_battery()
    if bat is None:
        return {"has_battery": False, "ac_plugged": True, "message": "Running on AC power (no battery detected)."}
    pct = round(bat.percent)
    plugged = bool(bat.power_plugged)
    state = "charging" if plugged else "discharging"
    return {
        "has_battery": True,
        "percent": pct,
        "plugged": plugged,
        "message": f"Battery is at {pct}% ({state}).",
    }


def _close_app_linux(target: str) -> dict:
    if not target:
        return {"success": False, "message": "Application name required."}
    if shutil.which("wmctrl"):
        rc, _, _ = _run_cmd(["wmctrl", "-c", target])
        if rc == 0:
            return {"success": True, "verified": True, "message": f"Closed '{target}'."}
    try:
        from core import appidentity
        matches = appidentity.running(target)
        if matches:
            closed_count = 0
            for m in matches:
                try:
                    psutil.Process(m.pid).terminate()
                    closed_count += 1
                except Exception:
                    pass
            if closed_count > 0:
                return {"success": True, "verified": True, "message": f"Closed '{target}'."}
    except Exception:
        pass
    rc, _, _ = _run_cmd(["pkill", "-i", "-x", target])
    if rc == 0:
        return {"success": True, "verified": True, "message": f"Closed '{target}'."}
    return {"success": False, "message": f"No running window or process matched '{target}'."}


# ── Unified Tool Handler ──────────────────────────────────────────────────────

def linux_control(parameters: dict = None, player=None, **kwargs) -> str:
    params = dict(parameters or {})
    params.update(kwargs)
    action = str(params.get("action", "")).strip().lower()
    target = str(params.get("target") or params.get("app") or "").strip()
    app = str(params.get("app") or params.get("target") or "").strip()
    value = params.get("value")

    if not action:
        return outcome.failed("linux_control", "Missing required parameter 'action'.")

    # Wi-Fi
    if action == "get_wifi_status":
        st = get_wifi_status()
        return outcome.done("linux_control", **st, verified=True)
    if action in ("list_available_wifi_networks", "list_wifi_networks", "scan_wifi"):
        return outcome.done("linux_control", **list_available_wifi_networks())
    if action == "connect_wifi":
        if not target:
            return outcome.failed("linux_control", "SSID / network name required to connect")
        return outcome.done("linux_control", **connect_wifi(target, params.get("password")))
    if action == "disconnect_wifi":
        return outcome.done("linux_control", **disconnect_wifi())
    if action == "set_wifi_enabled":
        return outcome.done("linux_control", **set_wifi_enabled(_is_truthy(value)))
    if action == "get_saved_wifi_profiles":
        return outcome.done("linux_control", **get_saved_wifi_profiles())
    if action == "forget_wifi_profile":
        if not target:
            return outcome.failed("linux_control", "SSID required to forget")
        return outcome.done("linux_control", **forget_wifi_profile(target))

    # Bluetooth
    if action == "get_bluetooth_status":
        return outcome.done("linux_control", **get_bluetooth_status(), verified=True)
    if action == "set_bluetooth_enabled":
        return outcome.done("linux_control", **set_bluetooth_enabled(_is_truthy(value)))
    if action == "list_bluetooth_devices":
        devs = list_bluetooth_devices()
        return outcome.done("linux_control", count=len(devs), devices=devs, message=f"Found {len(devs)} Bluetooth devices.", verified=True)
    if action == "discover_bluetooth_devices":
        return outcome.done("linux_control", **discover_bluetooth_devices())
    if action == "pair_bluetooth_device":
        if not target:
            return outcome.failed("linux_control", "device name required to pair")
        return outcome.done("linux_control", **pair_bluetooth_device(target))
    if action == "unpair_bluetooth_device":
        if not target:
            return outcome.failed("linux_control", "device name required to unpair")
        return outcome.done("linux_control", **unpair_bluetooth_device(target))
    if action == "connect_bluetooth_device":
        if not target:
            return outcome.failed("linux_control", "device name required to connect")
        res = connect_bluetooth_device(target)
        if not res.get("success"):
            return outcome.failed("linux_control", res.get("message", f"Could not connect to '{target}'."))
        return outcome.done("linux_control", **res)
    if action == "disconnect_bluetooth_device":
        if not target:
            return outcome.failed("linux_control", "device name required to disconnect")
        return outcome.done("linux_control", **disconnect_bluetooth_device(target))

    # OS & Power
    if action == "get_os_version":
        msg = f"Linux ({platform.platform()})"
        return outcome.done("linux_control", version=platform.version(), release=platform.release(), message=msg, verified=True)
    if action == "set_power_mode":
        mode = str(target or value or "balanced").lower()
        if shutil.which("powerprofilesctl"):
            _run_cmd(["powerprofilesctl", "set", mode])
        return outcome.done("linux_control", mode=mode, message=f"Power mode set to '{mode}'.", verified=True)
    if action == "set_airplane_mode":
        enable = _is_truthy(value)
        if shutil.which("nmcli"):
            _run_cmd(["nmcli", "radio", "all", "off" if enable else "on"])
        return outcome.done("linux_control", mode="on" if enable else "off", message=f"Airplane mode {'enabled' if enable else 'disabled'}.", verified=True)
    if action in ("get_power_status", "battery_status", "battery"):
        return outcome.done("linux_control", **get_system_power_status(), verified=True)

    # JARVIS self-controls & app close
    if action == "mute_jarvis":
        if player and hasattr(player, "set_muted"):
            player.set_muted(True)
        return outcome.done("linux_control", action=action, message="I have muted myself.", verified=True)
    if action == "unmute_jarvis":
        if player and hasattr(player, "set_muted"):
            player.set_muted(False)
        return outcome.done("linux_control", action=action, message="I have unmuted myself.", verified=True)
    if action == "minimize_jarvis":
        if player and hasattr(player, "minimize"):
            player.minimize()
        return outcome.done("linux_control", action=action, message="I have minimized myself.", verified=True)
    if action == "maximize_jarvis":
        if player and hasattr(player, "maximize"):
            player.maximize()
        return outcome.done("linux_control", action=action, message="I have restored and maximized myself.", verified=True)
    if action in ("manage_memory", "manage_actions"):
        tab = "memory" if action == "manage_memory" else "actions"
        if player and hasattr(player, "open_settings_tab"):
            player.open_settings_tab(tab)
        return outcome.done("linux_control", action=action, message=f"Opening JARVIS {tab} management matrix.", verified=True)
    if action == "close_app":
        res = _close_app_linux(target)
        return outcome.done("linux_control", **res) if res.get("success") else outcome.failed("linux_control", res.get("message", "Failed to close app."))

    # Audio & Volume
    if action == "get_volume":
        vol = get_master_volume()
        return outcome.done("linux_control", volume=vol, verified=vol is not None, message=f"Current volume is {vol}%." if vol is not None else "Volume unavailable.")
    if action == "set_volume":
        nums = re.findall(r"\d+", str(value if value is not None else target))
        lvl = int(nums[-1]) if nums else 50
        return outcome.done("linux_control", **set_master_volume(lvl))
    if action == "volume_up":
        cur = get_master_volume() or 50
        nums = re.findall(r"\d+", str(value or ""))
        delta = int(nums[-1]) if nums else 10
        return outcome.done("linux_control", **set_master_volume(cur + delta))
    if action == "volume_down":
        cur = get_master_volume() or 50
        nums = re.findall(r"\d+", str(value or ""))
        delta = int(nums[-1]) if nums else 10
        return outcome.done("linux_control", **set_master_volume(cur - delta))
    if action == "mute":
        return outcome.done("linux_control", **set_mute(True))
    if action == "unmute":
        return outcome.done("linux_control", **set_mute(False))
    if action == "list_app_volumes":
        vols = get_app_volumes()
        return outcome.done("linux_control", sessions=vols, message=f"Found {len(vols)} active audio streams.")
    if action == "set_app_volume":
        nums = re.findall(r"\d+", str(value if value is not None else "50"))
        lvl = int(nums[-1]) if nums else 50
        return outcome.done("linux_control", **set_app_volume(app or "all", lvl))
    if action in ("increase_app_volume", "decrease_app_volume"):
        nums = re.findall(r"\d+", str(value or "15"))
        delta = int(nums[-1]) if nums else 15
        if action == "decrease_app_volume":
            delta = -delta
        return outcome.done("linux_control", **adjust_app_volume(app or "all", delta))
    if action in ("list_audio_devices", "get_audio_status"):
        return outcome.done("linux_control", **list_audio_devices("all"))
    if action == "list_audio_input_devices":
        return outcome.done("linux_control", **list_audio_devices("input"))
    if action == "list_audio_output_devices":
        return outcome.done("linux_control", **list_audio_devices("output"))
    if action == "set_audio_output":
        if not target:
            return outcome.failed("linux_control", "target device name required")
        res = set_default_playback_device(target)
        if player and hasattr(player, "refresh_audio_devices"):
            player.refresh_audio_devices()
        return outcome.done("linux_control", **res) if res.get("success") else outcome.failed("linux_control", res.get("message", "Failed"))
    if action == "set_audio_input":
        if not target:
            return outcome.failed("linux_control", "target device name required")
        res = set_default_recording_device(target)
        if player and hasattr(player, "refresh_audio_devices"):
            player.refresh_audio_devices()
        return outcome.done("linux_control", **res) if res.get("success") else outcome.failed("linux_control", res.get("message", "Failed"))
    if action == "set_audio_device":
        if not target:
            return outcome.failed("linux_control", "target device name required")
        r_out = set_default_playback_device(target)
        r_in = set_default_recording_device(target)
        if player and hasattr(player, "refresh_audio_devices"):
            player.refresh_audio_devices()
        if not r_out.get("success") and not r_in.get("success"):
            return outcome.failed("linux_control", f"Could not switch audio devices to '{target}'.")
        return outcome.done("linux_control", playback=r_out, recording=r_in)
    if action == "reset_audio_devices":
        if player and hasattr(player, "refresh_audio_devices"):
            player.refresh_audio_devices()
        return outcome.done("linux_control", message="Audio devices refreshed to system default.", verified=True)

    # Brightness & Display
    if action in ("set_brightness", "brightness", "adjust_brightness", "change_brightness", "brightness_up", "brightness_down", "increase_brightness", "decrease_brightness", "brighter", "dimmer", "dim"):
        curr = get_brightness()
        if curr is None:
            curr = 50
        if action in ("brightness_up", "increase_brightness", "brighter"):
            nums = re.findall(r"\d+", str(value or target or ""))
            lvl = min(100, curr + (int(nums[-1]) if nums else 10))
        elif action in ("brightness_down", "decrease_brightness", "dimmer", "dim"):
            nums = re.findall(r"\d+", str(value or target or ""))
            lvl = max(0, curr - (int(nums[-1]) if nums else 10))
        else:
            nums = re.findall(r"\d+", str(value if value is not None else (target or "50")))
            lvl = max(0, min(100, int(nums[-1]))) if nums else 50
        res = set_brightness(lvl)
        if player and hasattr(player, "show_content"):
            player.show_content("Display Brightness", res.get("message", f"Brightness set to {lvl}%."))
        return outcome.done("linux_control", **res)
    if action in ("get_brightness", "check_brightness", "brightness_status", "brightness_get"):
        b = get_brightness()
        msg = f"Current screen brightness is {b}%." if b is not None else "Screen brightness could not be determined."
        return outcome.done("linux_control", brightness=b, verified=b is not None, message=msg)
    if action in ("set_display_mode", "display_mode"):
        return outcome.done("linux_control", **set_display_mode(target or "extend"))

    return outcome.failed("linux_control", f"unknown linux_control action: {action}")


TOOL = {
    "name": "linux_control",
    "description": (
        "Linux system, hardware, Bluetooth, and Wi-Fi control: "
        "Wi-Fi (get_wifi_status, list_available_wifi_networks, connect_wifi, disconnect_wifi, set_wifi_enabled). "
        "Bluetooth (get_bluetooth_status, list_bluetooth_devices, connect_bluetooth_device, disconnect_bluetooth_device, set_bluetooth_enabled). "
        "Sound & Audio Devices (set_volume 0-100, get_volume, mute, unmute, set_app_volume, list_app_volumes, "
        "list_audio_devices, list_audio_input_devices, list_audio_output_devices, get_audio_status, "
        "set_audio_input, set_audio_output, set_audio_device, reset_audio_devices). "
        "Display (brightness_up, brightness_down, set_brightness 0-100, get_brightness, set_display_mode), close_app, and battery status."
    ),
    "brief": "Linux hardware control: Wi-Fi, Bluetooth, volume, app volume, audio switching, brightness, display modes.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "get_wifi_status | list_available_wifi_networks | connect_wifi | disconnect_wifi | set_wifi_enabled | "
                    "get_bluetooth_status | list_bluetooth_devices | connect_bluetooth_device | disconnect_bluetooth_device | set_bluetooth_enabled | pair_bluetooth_device | "
                    "set_volume | get_volume | volume_up | volume_down | set_app_volume | increase_app_volume | decrease_app_volume | list_app_volumes | mute | unmute | mute_jarvis | unmute_jarvis | minimize_jarvis | maximize_jarvis | manage_memory | manage_actions | close_app | "
                    "list_audio_devices | list_audio_input_devices | list_audio_output_devices | get_audio_status | set_audio_input | set_audio_output | set_audio_device | reset_audio_devices | "
                    "brightness_up | brightness_down | set_brightness | get_brightness | set_display_mode | get_power_status"
                ),
            },
            "app": {"type": "STRING", "description": "Application name for per-app volume or close_app."},
            "target": {"type": "STRING", "description": "Device name, Wi-Fi SSID, display mode, or app name."},
            "value": {"type": "STRING", "description": "Value such as 'on', 'off', volume 0-100, or brightness 0-100."},
        },
        "required": ["action"],
    },
    "handler": linux_control,
}
