"""
Jarvis-Desktop-Agent — one-time setup.

Installs the Python dependencies for THIS operating system only: the OS-specific
packages in requirements.txt carry `sys_platform` markers, so a macOS or Linux
user never pulls Windows-only libraries (and vice-versa). Then it fetches the
Playwright browsers needed for web automation (current-OS builds only).

Two things it deliberately does NOT install:
  * the optional local wake word ("Hey Jarvis") — one-click, opt-in, from
    ⚙ → WAKE WORD inside the app;
  * anything for the avatar — the holographic head renders in software on the
    PyQt6 and numpy already listed here. No GPU, no OpenGL, no extra packages.
"""

import platform
import subprocess
import sys
import venv
from pathlib import Path

from core.version import PROJECT_NAME, __version__

OS = platform.system()  # "Windows" | "Darwin" | "Linux"
HERE = Path(__file__).resolve().parent

MIN_PY = (3, 11)  # hard floor: below this the syntax used here won't parse
MAX_PY = (3, 13)  # highest version this is actually tested on


def _run(label: str, args: list[str]) -> None:
    print(f"\n▶ {label}")
    subprocess.run(args, check=True)


def _check_python() -> None:
    """Fail immediately and clearly rather than deep inside a pip resolver.

    A wrong interpreter is the single most common way this install goes sideways,
    and the error it produces on its own names a wheel, not the real problem.
    """
    v = sys.version_info[:2]
    if v > MAX_PY:
        # Newer is a warning, not a wall. Turning away someone who installed
        # today's Python is a worse first impression than a version that
        # turns out to work fine, and if a wheel really is missing pip says
        # so plainly.
        print(
            f"\n⚠️  Python {v[0]}.{v[1]} is newer than the "
            f"{MAX_PY[0]}.{MAX_PY[1]} this is tested on. Continuing — if a "
            f"package has no wheel yet, install Python "
            f"{MAX_PY[0]}.{MAX_PY[1]} and run setup with that."
        )
        return
    if v < MIN_PY:
        print(f"\n❌ Python {v[0]}.{v[1]} detected — {PROJECT_NAME} needs at least Python {MIN_PY[0]}.{MIN_PY[1]}.")
        print("   Install a supported version and run setup with it, e.g.:")
        print(f"     py -{MIN_PY[0]}.{MIN_PY[1]} setup.py        (Windows)")
        print(f"     python{MIN_PY[0]}.{MIN_PY[1]} setup.py      (macOS / Linux)")
        sys.exit(1)


def _check_assets() -> None:
    """The avatar's face is a shipped file; a truncated clone should say so."""
    face = HERE / "core" / "face_model.obj"
    if not face.exists() or face.stat().st_size < 4096:
        print(
            "\n⚠️  core/face_model.obj is missing or truncated — the avatar will "
            "fall back to the plain glowing core.\n"
            "    Re-clone the repository, or fetch that one file again."
        )


def _ensure_venv() -> tuple[str, bool]:
    """Use the active venv, or create a local `.venv` to satisfy PEP 668."""
    if sys.prefix != sys.base_prefix:
        return sys.executable, False

    venv_dir = HERE / ".venv"
    venv_py = venv_dir / "bin" / "python"
    if not venv_py.exists():
        print(f"\n▶ Creating virtual environment at {venv_dir} (PEP 668 safe)…")
        try:
            venv.create(venv_dir, with_pip=True)
        except Exception as e:
            print(f"\n❌ Could not create .venv ({e}).")
            print("   Install venv support and retry:  sudo apt install -y python3-venv")
            sys.exit(1)
    return str(venv_py), True


def main() -> None:
    print(
        f"⚙  {PROJECT_NAME} v{__version__} setup — detected OS: {OS or 'unknown'}, "
        f"Python {sys.version_info[0]}.{sys.version_info[1]}"
    )
    _check_python()

    py_exec, using_local_venv = _ensure_venv()

    _run(
        "Installing Python dependencies…",
        [py_exec, "-m", "pip", "install", "-r", "requirements.txt"],
    )

    try:
        _run(
            "Installing Playwright browser (chromium)…",
            [py_exec, "-m", "playwright", "install", "chromium"],
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"\n⚠️  Playwright browser was not installed ({e}).")
        print("    Everything except browser automation works. Retry later with:")
        print(f"    {py_exec} -m playwright install chromium")

    _check_assets()

    # ── Linux post-install notes ─────────────────────────────────────────────
    print(
        "\nℹ️  Linux Mint / X11 note — native CLI & Qt system packages:\n"
        "    sudo apt install libxcb-cursor0 xdotool wmctrl pulseaudio-utils brightnessctl libnotify-bin playerctl"
    )

    launch_cmd = ".venv/bin/python main.py" if using_local_venv else "python3 main.py"
    print("\n✅ Setup complete!")
    print(f"   1) Launch it:  {launch_cmd}")
    print("   2) Paste your free Gemini API key when the setup screen appears.")
    print("   3) (Optional) Enable 'Hey Jarvis' from ⚙ → WAKE WORD.")


if __name__ == "__main__":
    main()
