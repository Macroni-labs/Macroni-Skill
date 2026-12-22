"""Installation and platform diagnostics that avoid capturing screen contents."""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import importlib.util
import os
import platform
import shutil
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from . import __version__


@dataclass(frozen=True)
class DiagnosticResult:
    name: str
    status: str
    detail: str


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _mac_permission(module: str, function: str) -> str:
    try:
        permission_api = importlib.import_module(module)
    except ImportError:
        return f"unknown ({module} permission API is unavailable)"
    check = getattr(permission_api, function, None)
    if not callable(check):
        return "unknown (permission check is unavailable)"
    try:
        return "granted" if check() else "not granted"
    except (OSError, RuntimeError):
        return "unknown (operating-system permission check failed)"


def run_diagnostics() -> tuple[DiagnosticResult, ...]:
    """Report runtime readiness; does not capture screenshots or send input."""
    system = platform.system()
    if system == "Darwin":
        backend: tuple[str, ...] = (
            "Quartz",
            "AppKit",
            "ApplicationServices",
            "pynput",
            "PIL",
            "cv2",
            "tkinter",
        )
        backend_name = "macOS"
    elif system == "Windows":
        backend = ("pynput", "PIL", "cv2", "tkinter")
        backend_name = "Windows"
    else:
        backend = ()
        backend_name = "unsupported"

    missing = [name for name in backend if not _module_available(name)]
    if not backend:
        backend_status = "unsupported"
        backend_detail = f"No desktop backend is implemented for {system}"
    elif missing:
        backend_status = "fail"
        backend_detail = f"Missing required modules: {', '.join(missing)}"
    else:
        backend_status = "pass"
        backend_detail = f"{backend_name} backend dependencies are discoverable"

    try:
        installed_version = importlib.metadata.version("macroni-skill")
    except importlib.metadata.PackageNotFoundError:
        installed_version = f"{__version__} (source checkout)"

    executable = shutil.which("macroni-mcp")
    if executable is None:
        candidate = Path(sys.prefix) / (
            "Scripts/macroni-mcp.exe" if os.name == "nt" else "bin/macroni-mcp"
        )
        executable = str(candidate) if candidate.is_file() else None
    results = [
        DiagnosticResult(
            "Python",
            "pass" if sys.version_info >= (3, 10) else "fail",
            platform.python_version(),
        ),
        DiagnosticResult("Macroni", "pass", installed_version),
        DiagnosticResult("Operating system", "pass", platform.platform()),
        DiagnosticResult("Platform backend", backend_status, backend_detail),
        DiagnosticResult(
            "MCP dependency",
            "pass" if _module_available("mcp") else "fail",
            "MCP server dependency is available"
            if _module_available("mcp")
            else "Install the macroni-skill package dependencies",
        ),
        DiagnosticResult(
            "Screen capture",
            "not checked",
            "Doctor does not capture screen contents; test capture_screen explicitly",
        ),
        DiagnosticResult(
            "MCP server command",
            "pass" if executable else "not found",
            executable or "Install the package or use its virtual environment",
        ),
        DiagnosticResult(
            "MCP client configuration",
            "unknown",
            "Client-specific configuration cannot be detected by Macroni",
        ),
    ]
    if system == "Darwin":
        results.extend(
            [
                DiagnosticResult(
                    "Screen Recording permission",
                    "pass"
                    if (access := _mac_permission("Quartz", "CGPreflightScreenCaptureAccess"))
                    == "granted"
                    else "unknown"
                    if access.startswith("unknown")
                    else "fail",
                    access,
                ),
                DiagnosticResult(
                    "Accessibility permission",
                    "pass"
                    if (access := _mac_permission("ApplicationServices", "AXIsProcessTrusted"))
                    == "granted"
                    else "unknown"
                    if access.startswith("unknown")
                    else "fail",
                    access,
                ),
                DiagnosticResult(
                    "Input Monitoring permission",
                    "pass"
                    if (access := _mac_permission("Quartz", "CGPreflightListenEventAccess"))
                    == "granted"
                    else "unknown"
                    if access.startswith("unknown")
                    else "fail",
                    access,
                ),
            ]
        )
    else:
        results.append(
            DiagnosticResult(
                "Desktop permissions",
                "unknown",
                "This platform's permissions cannot be verified by the doctor command",
            )
        )
    return tuple(results)


def diagnostics_as_dict() -> list[dict[str, str]]:
    return [asdict(result) for result in run_diagnostics()]


def permission_fixes() -> list[str]:
    """Return plain-word fixes for permissions that doctor found missing."""
    fixes: list[str] = []
    system = platform.system()
    if system != "Darwin":
        return fixes
    checks = [
        (
            "CGPreflightScreenCaptureAccess",
            "Screen Recording",
            "Screen Recording",
            "Privacy_ScreenCapture",
        ),
        (
            "CGPreflightListenEventAccess",
            "Input Monitoring",
            "Accessibility",
            "Privacy_ListenEvent",
        ),
        ("AXIsProcessTrusted", "Accessibility", "Accessibility", "Privacy_Accessibility"),
    ]
    for func, label, pane_name, pane_id in checks:
        module = "Quartz" if func.startswith("CGPreflight") else "ApplicationServices"
        try:
            permission_api = importlib.import_module(module)
        except ImportError:
            continue
        check = getattr(permission_api, func, None)
        if not callable(check):
            continue
        try:
            granted = bool(check())
        except (OSError, RuntimeError):
            continue
        if not granted:
            fixes.append(
                f"{label} is off for this terminal. macOS cannot capture the screen or inject input without it. "  # noqa: E501
                f"Open System Settings > Privacy & Security > {pane_name}, enable this terminal app, then quit and reopen it. "  # noqa: E501
                f"Shortcut: open 'x-apple.systempreferences:com.apple.preference.security?{pane_id}'"  # noqa: E501
            )
    return fixes


def doctor_main() -> int:
    parser = argparse.ArgumentParser(prog="macroni")
    parser.add_argument("command", nargs="?", choices=("doctor",), default="doctor")
    parser.parse_args()
    results = run_diagnostics()
    for result in results:
        print(f"{result.status.upper():12} {result.name}: {result.detail}")
    fixes = permission_fixes()
    if fixes:
        print("\nTo fix:")
        for i, fix in enumerate(fixes, 1):
            print(f"  {i}. {fix}")
        return 1
    return int(any(result.status == "fail" for result in results))
