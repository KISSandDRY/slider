# Phone Slider

A lightweight, secure, cross-platform Wi-Fi remote control that turns your phone's browser into a remote for presentations, media playback, or custom keyboard shortcuts — with **zero mandatory third-party dependencies**.

## Features

- **Cross-platform out of the box:**
  - **Windows:** Uses native Win32 `SendInput` via Python `ctypes` (no extra packages needed).
  - **Linux (Wayland):** Uses `ydotool` and **automatically starts & cleans up `ydotoold`** in the background when no daemon is running — no extra terminal window required. Also supports `wtype` as an option.
  - **Linux (X11):** Uses `xdotool`.
- **General & Customizable:**
  - Built-in profiles: `presentation` (default), `simple`, `media`, and `navigation`.
  - Custom `.toml` or `.json` layouts with custom buttons, colors, icons, sizes, and key combinations (e.g. `["ctrl", "f5"]`).
- **Mobile-first Web UI:**
  - Responsive touch buttons, swipe left/right gestures, haptic vibration, connection status indicator, and screen wake lock.
- **Security:**
  - Random per-session URL token verified with constant-time comparison (`secrets.compare_digest`).
  - Automatic first-device IP lock (optional `--no-ip-lock`).
- **Terminal QR Code:**
  - Automatically renders a scannable QR code if `qrcode` (Python) or `qrencode` (Linux CLI) is available.

## Quick Start

Run directly from the repository (Python 3.11+):

```bash
python main.py
```

Or install as a package / CLI command:

```bash
pip install -e .
phone-slider
```

With optional QR code support on Windows/Linux:

```bash
pip install -e ".[qr]"
```

## Usage Examples

```bash
# Default presentation remote (Prev, Next, Start/F5, Black/B, Esc)
python main.py

# Classic 2-button Left/Right layout
python main.py --profile simple

# Media remote (Play/Pause, Next, Prev, Volume)
python main.py --profile media

# Custom port and allow multiple phones to connect
python main.py --port 8080 --no-ip-lock

# Use a custom TOML config file
python main.py --config remote.toml

# Dry-run without pressing real OS keys
python main.py --backend mock -v

# Check environment, display server, input backend, and firewall status
python main.py --doctor

# Write detailed debug logs to a file
python main.py --log-level debug --log-file phone-slider.log
```

## Custom Config Example (`remote.toml`)

```toml
title = "Workshop Slides"
port = 41458
lock_ip = true
swipe_left_action = "next"
swipe_right_action = "prev"

[[actions]]
id = "prev"
label = "Previous"
icon = "◀"
keys = ["left"]
color = "#1565c0"
size = "large"

[[actions]]
id = "next"
label = "Next"
icon = "▶"
keys = ["right"]
color = "#2e7d32"
size = "large"

[[actions]]
id = "present"
label = "Present"
keys = ["shift", "f5"]
color = "#37474f"
size = "compact"
```

## Platform Notes

### Linux (Firewalls & Wayland)

- **Firewalls (`firewalld`, `ufw`, `nftables`, `iptables`, `OpenSnitch`):**
  On startup (unless `--no-firewall-check` is passed), Phone Slider detects the active Linux firewall and **attempts to open the TCP port temporarily for the current session only** (via native Polkit for `firewalld`, `pkexec`, or interactive `sudo`) and **removes the rule automatically on exit** — never writing permanent rules.
  If authentication is cancelled or unavailable, it prints the exact manual fallback commands:
  - **`firewalld`** (Fedora, Arch, RHEL):
    ```bash
    # Temporary (automatically cleared on reload/reboot; pass --zone=<zone> e.g. --zone=home if not in default zone):
    sudo firewall-cmd --zone=home --add-port=41458/tcp

    # Or remove immediately after your presentation:
    sudo firewall-cmd --zone=home --remove-port=41458/tcp
    ```
  - **`ufw`** (Ubuntu, Debian, Mint):
    ```bash
    sudo ufw allow 41458/tcp
    # Remove when done:
    sudo ufw delete allow 41458/tcp
    ```
  - **`iptables`:**
    ```bash
    sudo iptables -I INPUT -p tcp --dport 41458 -j ACCEPT
    # Remove when done:
    sudo iptables -D INPUT -p tcp --dport 41458 -j ACCEPT
    ```
  - **`OpenSnitch`:** OpenSnitch filters **outbound** connections, whereas Phone Slider only accepts **inbound** connections on your LAN. On Linux, Phone Slider reads `/proc/net/route` instead of probing `8.8.8.8`, so OpenSnitch should not pop up an outbound prompt on startup.
- **Wayland input (`ydotool`):** Install `ydotool` (e.g. `sudo pacman -S ydotool` on Arch, `sudo apt install ydotool` on Debian/Ubuntu).
  - Phone Slider automatically detects whether `ydotoold` is already running. If not, it launches a private `ydotoold` instance and stops it cleanly on exit.
  - Your user needs write permission on `/dev/uinput` (most distros grant this via the `input` group or udev rules). Alternatively, you can enable the systemd user service:
    ```bash
    systemctl --user enable --now ydotool
    ```
  - If you prefer `wtype` on wlroots compositors (Sway/Hyprland), run with `--backend wtype`.

### Windows

- Works with standard Python 3.11+ (`python main.py`) with no extra installations.
- **Windows Defender Firewall:**
  1. Ensure your Wi-Fi network profile is set to **Private** (Windows Settings → Network & internet → Wi-Fi → Network profile type → **Private**). New Wi-Fi networks often default to **Public**, which blocks incoming LAN connections.
  2. When Python opens port `41458` for the first time, click **Allow access** in the Windows Security Alert dialog.
  3. If you prefer an explicit temporary rule in an Administrator PowerShell:
     ```powershell
     New-NetFirewallRule -DisplayName "Phone Slider" -Direction Inbound -Protocol TCP -LocalPort 41458 -Action Allow -Profile Private
     # Remove when done:
     Remove-NetFirewallRule -DisplayName "Phone Slider"
     ```
- **UAC note:** Windows blocks `SendInput` from controlling elevated (Administrator) windows unless `python` is also running with the same privilege level.

## Project Structure

```text
phone_slider/
├── main.py                     # Direct launcher wrapper
├── pyproject.toml              # Package metadata & CLI script entry
├── src/phone_slider/
│   ├── cli.py                  # Argument parsing & lifecycle management
│   ├── config.py               # Profiles, validation, TOML/JSON loader
│   ├── firewall.py             # Cross-distro Linux & Windows firewall advisor
│   ├── network.py              # Offline-safe LAN IP & QR helpers
│   ├── server.py               # ThreadingHTTPServer & auth/API routing
│   ├── backends/               # Windows SendInput, Linux ydotool/xdotool/wtype, Mock
│   └── web/                    # Mobile HTML/CSS/JS remote UI
└── tests/                      # Automated unit & integration tests
```

## Running Tests

```bash
python -m unittest discover -s tests -v
```

## License

Licensed under the **GNU General Public License v3.0 or later (GPLv3+)** — see [LICENSE](LICENSE) for the full text.
