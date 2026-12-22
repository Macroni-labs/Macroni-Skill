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

## Phase 3 — Cross-Platform (Linux) (in progress)
- Linux screen capture (X11 via python-xlib / scrot fallback)
- Linux input injection (xdotool / evdev)
- Graceful degradation when tools missing
- Platform abstraction in osapi.py

## Phase 4 — Permissions & Security Onboarding
- Permission diagnosis (macOS TCC: Screen Recording, Accessibility, Input Monitoring)
- Graceful degradation when permissions missing
- `macroni doctor` permission fixes with exact System Settings panes
- Hardened security: rate limits, action allowlists, audit retention

## Phase 5 — Agent Integration & Polish
- End-to-end tests with mocked vision
- CLI interactive mode + dry-run preview
- Documentation updates (SKILL.md, API reference)
- Performance optimization + packaging/release readiness
