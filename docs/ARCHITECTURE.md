# Axis-Evo Architecture (0.2.0 Desktop Frame & Free Model Evolution)

## Core Boundaries

1. **Frozen Academic Core (`src/axis_evo/`)**
   - Permanently frozen at thesis commit `12c789b187a6bf8332b8d5222d00cc0702d4bdc8`.
   - Never imports `web_api/` or desktop code. Guarded on every commit by `python tools/check_architecture.py`.

2. **Local Product Runtime (`web_api/` + `examples/windows_preview.py`)**
   - Serves the original `web/dist` workbench and authenticated `/api/runtime/*` + `/api/agent/*` endpoints over loopback `127.0.0.1:<port>`.
   - Supports DSH-style flexible model connections in desktop product mode (`flexible_providers=True`): arbitrary HTTP/HTTPS Base URLs with automatic protocol path normalization, inline API key storage/rotation in Windows Credential Manager (or DPAPI fallback, zero plaintext in SQLite), ad-hoc `/models` discovery before saving, and selectable `system` / `direct` / custom HTTP proxy routing.
   - Strict administrator policy mode (`flexible_providers=False`) remains intact for academic/isolation test suites.

3. **Original Axis-Evo Workbench UI (`web/`)**
   - Single canonical frontend preserving all M7–M12 capabilities (warm paper-ink / Obsidian Prism / Crystal themes, WorkView, Skill Constellation Graph, MemoryView, AGENTS.md editor, Office/EPUB/SQLite/Archive previews, `#/thesis` vault, and Vitest suite).
   - Minimal frameless desktop integration via `window.axisDesktop` (`web/src/lib/desktopBridge.ts`): `44px` aligned drag strip (`TopBar` + `Sidebar` header), understated centered command bar (`Ctrl+K`), right-side Windows `titleBarOverlay` clearance, and native directory picker.
   - Zero direct Node/Electron imports in `web/src/` (enforced by `tools/check_architecture.py`).

4. **Frameless Electron Desktop Shell & Modern Installer (`apps/desktop/`)**
   - Launches `examples.windows_preview` directly via stdin lifecycle pipe, displays the authentic Axis brand lockup GPU-animated splash launcher (`assets/splash.html`), and hosts `web/dist` in a frameless `titleBarStyle: 'hidden'` + theme-synced `titleBarOverlay` window.
   - Replaces legacy Win95 NSIS installer with Velopack (`scripts/pack-velopack.mjs`) using the authentic Axis emblem (`assets/axis.ico` + `assets/velopack-splash.png`).

## Enforceable Verification

```powershell
python tools/check_architecture.py
npm --prefix web run test
npm --prefix web run build
pnpm --filter @axis/desktop typecheck
pnpm --filter @axis/desktop build
pytest -q tests/test_flexible_providers.py tests/test_m7c_provider_desktop.py tests/test_m7_host_integration.py
```
