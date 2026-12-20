# CONTROL ROOM (v1.0.0)

Lightweight, zero-telemetry Windows 10/11 laptop monitoring and power-control utility featuring a **full-bleed frosted-glass WebView2 UI**, adaptive color theming, native Windows thermal toast alerts, and a **multi-brand hardware adapter architecture**.

> **Zero unsigned drivers bundled.** Public builds contain no `WinRing0` or `InpOutx64` binaries. All controls use safe, documented Windows APIs (`psutil`, `nvidia-ml-py`, `powercfg`, CIM/WMI) and gracefully disable unsupported vendor controls per chassis.

## Features by Laptop Brand

| Vendor | Detection | Live Telemetry & Toast Alerts | `powercfg` Presets (`Silent` / `Balanced` / `Performance`) | Battery Limit / Fan Mode / Cooler Boost |
| --- | --- | :---: | :---: | --- |
| **MSI** | `MS-1585` & `MS-` prefix / Micro-Star SMBIOS | Yes | Yes | Via signed native `root\WMI` `MSI_ACPI` when exposed on BIOS *(otherwise gracefully disabled)* |
| **ASUS** | `ASUSTeK` / `ROG` / `TUF` / `Zenbook` SMBIOS | Yes | Yes | Via signed native `root\WMI` `AsusAtkWmi_WMNB` when unlocked *(Cooler Boost disabled)* |
| **Universal** *(Dell, HP, Lenovo, Acer, etc.)* | Automatic fallback | Yes | Yes | Cleanly marked `Not supported on this chassis` |

## Privacy & Runtime Efficiency
- **Zero telemetry / zero network calls** — everything stays local inside the app folder.
- **Adaptive polling** — `2.5s` on AC, `8.0s` on battery, **`10.0s` when minimized to tray** (WebView2 DOM polling pauses while hidden).
- **Cached SMBIOS identity** — detected once at startup with zero repeated PowerShell calls per tick.
- **Capped CSV logging** — `logs/telemetry.csv` rotates automatically at `2 MB` (`telemetry.1.csv` backup).
- **Custom hero artwork** — click **Change Art** or place any `.png/.jpg/.webp` at `assets/hero/hero_game.png`; the UI extracts dominant accent colors automatically.

## UAC & Administrator Behavior
- Release executables (`dist\ControlRoom\ControlRoom.exe`) embed Windows' `requireAdministrator` manifest via PyInstaller `--uac-admin`, so launching the app or Desktop shortcut requests UAC cleanly once.
- For development or non-elevated test harnesses, run with `--no-elevate` (graceful read-only fallback).
- Optional legacy port-I/O DLL bridging (`src/ec/direct_ec.py`) is **disabled by default** (`"enable_optional_direct_ec": false` in `config/settings.json`) and no driver DLLs are bundled or committed.

## Development Setup
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-ui.txt
```

## CLI & Testing
- Run unit tests:
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -v
  ```
- Print live snapshot, detected vendor, and hardware capabilities JSON:
  ```powershell
  .\.venv\Scripts\python.exe -m src.main --test-once --no-elevate
  ```
- Launch from source:
  ```powershell
  .\.venv\Scripts\python.exe -m src.main
  ```
- Tray-only lightweight mode:
  ```powershell
  .\.venv\Scripts\python.exe -m src.main --tray-only
  ```

## Building Release EXE & Windows Installer
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_app.ps1
```
This script:
1. Runs `pytest` (aborts if any test fails).
2. Builds `dist\ControlRoom\ControlRoom.exe` (`--uac-admin --noconsole --onedir`, zero bundled kernel drivers).
3. Refreshes the Desktop shortcut `CONTROL ROOM.lnk`.
4. If **Inno Setup 6/7** (`ISCC.exe`) is installed, compiles `Output\CONTROL-ROOM-Setup-1.0.0.exe` using `installer/ControlRoomSetup.iss` (installs to `{autopf}\CONTROL ROOM` and preserves existing `config\settings.json` on upgrade).

## License
Personal / open-source project utility — no warranty expressed or implied.
