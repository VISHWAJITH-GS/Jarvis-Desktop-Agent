"""Local Windows OCR and secret-field detection (no external network calls).

Adapted from OpenUltron's screen_text module for JARVIS.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from typing import Any

_MAX_SIDE = 10000  # Windows.Media.Ocr.OcrEngine.MaxImageDimension
_KIND = re.compile(
    r"^(the|a|an) | (button|link|tab|menu|menu item|text|label|option|word|icon)$",
    re.I,
)
_SECRET = re.compile(
    r"\b(password|passcode|pass code|pin|cvv|cvc|otp|parola\w*|[sş]ifre\w*|senha)\b|पासवर्ड",
    re.I,
)

# Inline WinRT OCR script so no separate .ps1 file is required on disk.
_WINRT_OCR_PS = r"""
param([string]$Path)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
function Await($WinRtTask, $ResultType) {
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod
    })[0].MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.GetAwaiter().GetResult()
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { exit 2 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $result.Lines) {
    $words = @()
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        $words += ,@($w.Text, [double]$r.X, [double]$r.Y, [double]$r.Width, [double]$r.Height)
    }
    if ($words.Count -gt 0) {
        ConvertTo-Json -InputObject $words -Compress -Depth 4
    }
}
"""


def ocr(img: Any, scale: int = 2) -> list[list[list]] | None:
    """Return lines of [word, x, y, width, height] in *img* pixels, or None if unavailable."""
    if img is None or getattr(img, "width", 0) <= 0 or getattr(img, "height", 0) <= 0:
        return None
    scale = max(1, min(scale, _MAX_SIDE // max(img.width, img.height)))
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "screen.png")
        scaled = img.resize((img.width * scale, img.height * scale))
        scaled.save(path)
        try:
            r = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    f"& {{ {_WINRT_OCR_PS} }} -Path '{path.replace(chr(39), chr(39)*2)}'",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
    if r.returncode != 0:
        return None
    lines: list[list[list]] = []
    for raw in (r.stdout or "").splitlines():
        raw = raw.strip()
        if not raw.startswith("["):
            continue
        try:
            words = json.loads(raw)
        except ValueError:
            continue
        if words and isinstance(words[0], str):
            words = [words]
        lines.append(
            [[t, x / scale, y / scale, bw / scale, bh / scale] for t, x, y, bw, bh in words]
        )
    return lines


def _plain(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text).strip().casefold()


def find(lines: list[list[list]], target: str) -> list[tuple[int, int, str]]:
    """Find every phrase match: (center_x, center_y, whole_line)."""
    want = (target or "").strip().strip("\"'“”")
    while (cut := _KIND.sub("", want)) != want:
        want = cut
    want = _plain(want)
    hits: list[tuple[int, int, str]] = []
    for words in lines if want else []:
        for i in range(len(words)):
            for j in range(i + 1, len(words) + 1):
                if _plain(" ".join(str(w[0]) for w in words[i:j])) != want:
                    continue
                left, right = words[i][1], words[j - 1][1] + words[j - 1][3]
                top = min(w[2] for w in words[i:j])
                bottom = max(w[2] + w[4] for w in words[i:j])
                line = " ".join(str(w[0]) for w in words)
                hits.append((round((left + right) / 2), round((top + bottom) / 2), line))
    return hits


def asks_for_secret(lines: list[list[list]]) -> bool:
    """Return True if any OCR line contains a password, PIN, OTP, or card-code label."""
    return any(_SECRET.search(" ".join(str(w[0]) for w in words)) for words in (lines or []))
