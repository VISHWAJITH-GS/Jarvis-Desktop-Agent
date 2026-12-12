"""
plugins/whatsapp_desktop.py — WhatsApp Desktop application automation.

Supports:
- open_app: Launch and focus WhatsApp Desktop
- search_contact / open_chat: Search for a contact and open their chat
- type_message: Type text into the chat text box without sending
- send_message: Open chat, type message, and send
- voice_call / video_call: Open chat and start a WhatsApp voice or video call
"""

from __future__ import annotations

import subprocess
import time
from typing import Optional

from core.lazyimport import LazyModule, installed

_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")

pyautogui = LazyModule("pyautogui")
pyperclip = LazyModule("pyperclip")

_WA_AUMID = "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"


def _focus_or_launch_whatsapp(wait_sec: float = 2.0) -> bool:
    """Focus an existing WhatsApp Desktop window or launch it."""
    try:
        # Try focusing existing WhatsApp window via PowerShell / Win32
        ps_focus = (
            "$w = Get-Process | Where-Object { $_.ProcessName -match 'WhatsApp' -and $_.MainWindowHandle -ne 0 } | Select-Object -First 1; "
            "if ($w) { "
            "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class W { [DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(IntPtr h); [DllImport(\"user32.dll\")] public static extern bool ShowWindow(IntPtr h, int n); }'; "
            "[W]::ShowWindow($w.MainWindowHandle, 9); "
            "[W]::SetForegroundWindow($w.MainWindowHandle); "
            "Write-Output 'FOCUSED' }"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_focus],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if "FOCUSED" in (res.stdout or ""):
            time.sleep(0.4)
            return True
    except Exception:
        pass

    # Launch WhatsApp Desktop via AUMID
    try:
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{_WA_AUMID}"])
        time.sleep(wait_sec)
        return True
    except Exception:
        try:
            subprocess.Popen(["cmd", "/c", "start", "", "whatsapp:"], shell=False)
            time.sleep(wait_sec)
            return True
        except Exception:
            return False


def _paste_text(text: str) -> None:
    if not _PYAUTOGUI:
        raise RuntimeError("pyautogui is not installed.")
    if _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.15)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.15)
    else:
        pyautogui.write(text, interval=0.03)


def _open_contact_chat(contact: str) -> None:
    if not _PYAUTOGUI:
        raise RuntimeError("pyautogui is not installed.")
    # Ctrl+F focuses the search bar in WhatsApp Desktop
    pyautogui.hotkey("ctrl", "f")
    time.sleep(0.35)
    pyautogui.hotkey("ctrl", "a")
    time.sleep(0.1)
    _paste_text(contact)
    time.sleep(1.0)
    # Select first matching chat
    pyautogui.press("down")
    time.sleep(0.15)
    pyautogui.press("enter")
    time.sleep(0.5)


def _trigger_uia_call(call_type: str = "voice") -> bool:
    """Use Windows UI Automation via PowerShell to click the Voice or Video call button."""
    target_pattern = "Video" if call_type == "video" else "Voice|Audio"
    ps_uia = f"""
Add-Type -AssemblyName UIAutomationClient
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "WhatsApp")
$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
if (-not $win) {{ exit 1 }}
$btnCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)
$buttons = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $btnCond)
foreach ($b in $buttons) {{
    $name = $b.Current.Name
    if ($name -match "{target_pattern}" -and $name -match "call|Call") {{
        $inv = $b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $inv.Invoke()
        Write-Output "CALLED:$name"
        exit 0
    }}
}}
exit 2
"""
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_uia],
            capture_output=True,
            text=True,
            timeout=6,
        )
        return "CALLED:" in (res.stdout or "")
    except Exception:
        return False


PLUGIN = {
    "name": "whatsapp_desktop",
    "description": (
        "Controls the WhatsApp Desktop application (instead of WhatsApp Web): "
        "open the app, search for a contact, open a chat, type in the text box, "
        "send messages, and make WhatsApp voice or video calls."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "Action to perform: 'open_app', 'search_contact', 'open_chat', "
                    "'type_message', 'send_message', 'voice_call', or 'video_call'."
                ),
            },
            "contact": {
                "type": "STRING",
                "description": "Contact name or phone number to search/open/message/call.",
            },
            "message": {
                "type": "STRING",
                "description": "Message text to type or send.",
            },
        },
        "required": ["action"],
    },
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        action = str(parameters.get("action", "")).strip().lower()
        contact = str(parameters.get("contact", "")).strip()
        message = str(parameters.get("message", "")).strip()

        if not action:
            return "Please specify a WhatsApp Desktop action."

        if not _focus_or_launch_whatsapp():
            return "Could not open WhatsApp Desktop. Please make sure it is installed."

        if action in ("open_app", "open", "launch"):
            return "WhatsApp Desktop is now open."

        if action in ("search_contact", "open_chat", "search", "chat"):
            if not contact:
                return "Please specify a contact name to search."
            _open_contact_chat(contact)
            return f"Opened WhatsApp Desktop chat for {contact}."

        if action in ("type_message", "type", "draft"):
            if contact:
                _open_contact_chat(contact)
            if not message:
                return "Please provide the message text to type."
            _paste_text(message)
            return f"Typed the message in WhatsApp Desktop{' for ' + contact if contact else ''}."

        if action in ("send_message", "send"):
            if contact:
                _open_contact_chat(contact)
            if not message:
                return "Please provide the message text to send."
            _paste_text(message)
            time.sleep(0.15)
            pyautogui.press("enter")
            return f"Sent WhatsApp message{' to ' + contact if contact else ''}."

        if action in ("voice_call", "call", "audio_call", "video_call"):
            if contact:
                _open_contact_chat(contact)
            call_kind = "video" if action == "video_call" else "voice"
            if _trigger_uia_call(call_kind):
                return f"Started WhatsApp {call_kind} call{' with ' + contact if contact else ''}."
            return (
                f"Opened chat{' for ' + contact if contact else ''}, but could not locate the "
                f"{call_kind} call button automatically."
            )

        return f"Unknown WhatsApp Desktop action: {action}"
    except Exception as e:
        return f"WhatsApp Desktop action failed: {e}"
