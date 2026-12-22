# Macroni Gap Closure Plan — 5 Phases

## Phase 1 — Semantic Vision & OCR ✅ DONE
- Windows accessibility provider (UI Automation via win32com + ctypes fallback)
- Enhanced OCR: TextLine grouping, PassthroughOCRProvider for tests
- Semantic element finding: `find_element_by_text`, `find_elements_by_type`, `number_elements`
- New MCP tools: `find_element_by_text`, `find_elements_by_type`, `number_elements`, `click_text`
- New agent commands: `click_text "Submit"`, `find_element "Search"`
- Vision engine wired into Agent + Executor

## Phase 2 — Window & App Management ✅ DONE
- macOS: list_apps, launch_app, front_window, list_windows, focus_window (NSWorkspace + Quartz)
- Windows: list_apps (psutil), launch_app (ShellExecute), front_window, list_windows (EnumWindows), focus_window
- New agent commands: `open "Safari"`, `list_apps`, `list_windows`, `focus_window "1234"`
- New MCP tools: `list_apps`, `list_windows`, `launch_app`, `focus_window`
- Cross-platform via osapi.py

## Phase 3 — Cross-Platform (Linux) ✅ DONE
- Linux screen capture (scrot / X11 via ctypes fallback)
- Linux input injection (xdotool)
- Linux app/window management (psutil / xdotool / /proc)
- osapi.py dispatches to macos/windows/linux backends

## Phase 4 — Permissions & Security Onboarding ✅ DONE
- doctor checks Input Monitoring, Screen Recording, Accessibility (macOS)
- permission_fixes() gives exact System Settings panes + x-apple.systempreferences shortcuts
- doctor_main prints fixes and returns error code when permissions missing
- Security engine: high-risk auto-allow forbidden, 100 pending approval cap, audit log capped at 10k

## Phase 5 — Agent Integration & Polish ✅ DONE
- End-to-end tests with mocked vision (test_agent_e2e.py)
- CLI interactive mode (`macroni-agent interactive`) + dry-run default
- Documentation updates (SKILL.md, docs/api_reference.md)
- Packaging: pyproject.toml updated with httpx, tomli, macroni-agent entry point
