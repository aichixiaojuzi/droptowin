# 随手传 · DropToWin

> Send files, photos and clipboard text between an iPhone and a Windows PC over your local network. No cloud, no account, no app to install on the phone.

[中文](README.md) · [Download](https://github.com/aichixiaojuzi/droptowin/releases/latest) · [Config example](_tools/config.example.json) · v1.1.0

| Phone web page: open and go | Files copied on the PC, downloadable on the phone |
|---|---|
| ![Phone web page: clipboard and text box](docs/2-phone.jpg) | ![Files copied on the PC, offered as downloads](docs/5-clipboard-files.jpg) |

![PC inbox: arriving files land here and Explorer pops up on them](docs/4-pc-inbox.jpg)

*Arriving on the PC: into the inbox, Explorer pops up on it*


---

## What it solves

Sending a file through WeChat takes five steps: open the app, find "File Transfer", tap plus, pick the file, send.
This takes three, and you never leave the app you are already in: long-press a file → Share → Send to PC.

Three things it does:

| Ability | Notes |
|---|---|
| **Browser transfer** | Open one URL on the phone to send or receive files and read the PC clipboard. Nothing to install |
| **Shortcuts integration** | From WeChat, Photos, or any share sheet, send straight to the PC |
| **Two-way clipboard** | Push phone text to the PC, pull PC text back. Images and copied files show up in the browser too |

Compared with LocalSend or Snapdrop, the difference is: share-sheet first, two-way clipboard, and zero install on the phone.

---

## Requirements

- **Windows 10 / 11** — clipboard access uses Win32 APIs, Windows only
- **Python 3.10+**, with `Add Python to PATH` ticked during install
- **iPhone with the built-in Shortcuts app**
- Phone and PC on the **same LAN** (same router; Wi-Fi or Ethernet both work)

Optional dependencies — everything works without them, the matching feature just stays off:

- `Pillow` — reads images from the PC clipboard. Without it the clipboard image is not shown.
- `pillow-heif` — converts iPhone HEIC photos to JPG. Without it HEIC files are kept as-is (Windows Photos cannot open them).

```
pip install pillow pillow-heif
```

---

## Install

**Download first**

| You want | Grab it | Good for |
|---|---|---|
| EXE installer | [`DropToWin-Setup-1.1.0.exe`](https://github.com/aichixiaojuzi/droptowin/releases/latest/download/DropToWin-Setup-1.1.0.exe) | No Python needed, just double-click |
| Script build zip | [`DropToWin-v1.1.0.zip`](https://github.com/aichixiaojuzi/droptowin/releases/latest/download/DropToWin-v1.1.0.zip) | Already have Python, unzip and go |

Every version is on the [Releases](https://github.com/aichixiaojuzi/droptowin/releases) page. Then follow whichever section below matches what you downloaded.

**EXE build (no Python needed)**

1. Run the `DropToWin-Setup-1.1.0.exe` you just downloaded
2. Keep the default folder (`%LOCALAPPDATA%\DropToWin`) unless you have a reason not to
3. Tick "Launch" when it finishes - the setup wizard opens on first run

The installer creates `收件箱` / `文本`, registers an entry under Settings > Apps, and never asks for administrator rights. Do **not** install into `C:\Program Files`: it needs admin and the folder is not writable, so the inbox would break.

**Script build (needs Python 3.9+)**

1. Download and unzip anywhere, e.g. `D:\iPhone`
2. Double-click `_tools\install.bat`
3. Pick a folder for received files (defaults to `D:\iPhone`) and let it finish

The installer creates the data folders, writes `logs\config.json`, sets up auto-start and starts the service, then opens the four-step wizard. It does **not** touch the firewall: the first time the service listens, Windows shows its own "allow access" prompt — tick **Private only**. Public would let anyone on the same network reach port 8899; only tick it for a phone hotspot.

When it finishes, the console prints the address for your phone plus a **QR code** - scan it or type the address, either works.

> **Antivirus will complain. That is expected.** Huorong/360 treat "a script launching pythonw, changing firewall rules, writing a startup entry" as suspicious and will pop three or four prompts during install - click **Allow** every time. Blocking any of them breaks the service.
> To silence it permanently, whitelist `pythonw.exe`, `_tools\droptowin.py` and `_tools\watchdog.py` in your antivirus.

| | |
|---|---|
| ![Setup page: the address to open](docs/1-setup.jpg) | This page opens by itself after install: the address to use on your phone on top, one step per method below. Just follow it. |

Preview what it would do without changing anything:

```
install.bat --dry-run
```

Install somewhere else, or skip the firewall step:

```
install.bat --dir D:\DropToWin
install.bat --no-firewall
```

> Since 1.1.0 the installer is pure Python: no PowerShell, no `.vbs` in the Startup
> folder (auto-start now goes to `HKCU\...\Run`). Only the firewall step asks for UAC.

---

## On the phone

### Option 1: browser (nothing to install)

Open `http://<PC-IP>:8899` in Safari, then Share → **Add to Home Screen** so it opens like an app.

What the page does:

- Read the PC clipboard: copy text with one tap, long-press images to save, download copied files
- Send files to the PC: pick photos or any file
- Download files from the PC, grouped by folder (`Inbox / Text / SendTo`)

The page is bilingual and follows your browser language; the toggle is in the top-right corner.

### Option 2: Shortcuts (set up once, then share from anywhere)

Two shortcuts:

| Name | What it does | How to trigger |
|---|---|---|
| **Send to PC** | Send files and photos to the PC | Long-press a file in WeChat → Share → Send to PC |
| **Sync clipboard** | Two-way clipboard sync | Run manually (bind it to Back Tap if you like) |

How "Sync clipboard" decides:

| Situation | Result |
|---|---|
| Only the phone changed | Push to the PC |
| Only the PC changed | Pull to the phone |
| Both changed | **Phone wins, push to the PC** |

So when you want to pull from the PC, do not copy anything on the phone first. Overwritten content is archived into that day's md file in `文本\`.

| | |
|---|---|
| ![Send to PC inside the iPhone share sheet](docs/3-share-sheet.jpg) | Pick photos in the library → Share → **Send to PC**; WeChat files take the same path. It shows up in the share sheet once installed. |

Setup (the `/setup` page walks you through it):

1. Open `http://<PC-IP>:8899/setup` and tap both **Add** buttons
2. Open each shortcut and replace the IP with the one shown on that page (only the IP; keep `http://` and `/api/...`)
3. Back on the Shortcuts home screen, long-press **Send to PC** → Details → enable **Show in Share Sheet** → Done
   (skip this and the shortcut will not appear in the share sheet)
4. Optional: scroll the share sheet to the bottom → Edit Actions → tap the green **+** next to it, so it sits on the first screen

---

## On the PC

| Folder | Contents |
|---|---|
| `收件箱\` (Inbox) | Files and photos sent from the phone |
| `文本\` (Text) | Text pushed from the phone, archived as a daily md file |

When files arrive:

- **No inbox window open** - a new one opens with the file selected
- **Inbox already open** - no new window: that window is brought to the front and the new file is selected (ten transfers, still one window)

Add `"open_folder": false` to `config.json` to receive files quietly.

---

## Configuration

`logs\config.json` is optional — every field falls back to a default:

```json
{
  "base_dir": "D:\\iPhone",
  "port": 8899,
  "advertise_ip": "",
  "heic_to_jpg": true,
  "open_folder": true,
  "shortcuts": [
    {
      "name": "Send to PC",
      "name_en": "Send to PC",
      "url": "https://www.icloud.com/shortcuts/...",
      "url_en": "https://www.icloud.com/shortcuts/...",
      "note": "分享文件、照片到电脑",
      "note_en": "Share files and photos to the PC"
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `base_dir` | Data folder; defaults to the parent of the program folder |
| `port` | Defaults to 8899 |
| `heic_to_jpg` | Save a JPG copy of every HEIC photo, defaults to `true`; set `false` to keep HEIC only |
| `advertise_ip` | Address used for the phone. If TUN/VPN makes the app pick `198.18.x`, pin it here, e.g. `192.168.1.10` |
| `open_folder` | Pop up Explorer with the new file selected, defaults to `true`; set `false` for silent delivery |
| `shortcuts` | Add buttons on the setup page; `name` must match the real shortcut name on the phone |
| `name_en` / `note_en` | Optional English text; falls back to Chinese |
| `url_en` | Optional iCloud link of the English-named shortcut; used when the setup page is in English, falls back to `url` |
| `shortcuts_pin` | Set to `true` to leave `shortcuts` completely alone, see below |

Restart the service after editing `shortcuts` — config is read once at startup.

**Shortcut links update themselves.** On every start the app reads `config.default.json` next to the program (`app\config.default.json`) and swaps out any link in `config.json` that still points at `icloud.com/shortcuts`. When a shortcut is replaced, installing a new version is enough — no manual edit.

Entries you pointed somewhere else (a self-hosted URL, say) are left alone. To freeze the whole `shortcuts` block, add `"shortcuts_pin": true`.

---

## Uninstall

- **EXE build**: Settings > Apps > 随手传 · DropToWin > Uninstall (Control Panel works too).
  The install folder also has `卸载随手传 · DropToWin.lnk`, which does the same thing. No admin prompt.
- **Script build**: double-click `_tools\uninstall.bat`.

Both stop the service and tray, remove the auto-start entry, then delete the program files.

`收件箱` and `文本` are **always kept**; `config.json` lives in `logs\` and goes away with it.
The result window self-checks (process / port / auto-start / files) and only says
"uninstalled" when all four pass.

Or from a terminal:

```
python _tools\droptowin.py --uninstall            # for real
python _tools\droptowin.py --uninstall --dry-run  # just print what it would do
```

Packaged build: `DropToWin.exe --uninstall`, or still double-click `uninstall.bat`.

## Troubleshooting

**The phone cannot open the page**

1. Make sure both devices are on the same LAN (first three octets of the IP match)
2. Double-click `_tools\start.vbs`, wait 15 seconds
3. Check the last lines of `_tools\watchdog.log` for a recovery message
4. Still nothing: run `_tools\allow-firewall.bat`

**Files never arrive**

Check `logs\access.log` for `POST /api/file` at that time:

- Present → the PC got it, look in `收件箱\`
- Absent → the phone never sent it; check the IP inside the shortcuts

**Service is not running after boot**

Since 1.1.0 auto-start lives in `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
(value `DropToWin`); no `.vbs` is dropped into the Startup folder any more.
If it did not start, check Task Manager for `pythonw.exe`; if antivirus blocked it,
whitelist `pythonw.exe` and `_tools\watchdog.py`. To start it right now,
double-click `重启服务.vbs`.

**Service will not start**

Read `logs\DropToWin-启动.log` and `_tools\watchdog.log` — the first one has a few
startup lines when healthy, real tracebacks when not.

**After switching Wi-Fi or rebooting the router**

The IP may change. Check with `ipconfig` and update the shortcuts and bookmarked URL.
A DHCP reservation on the router avoids this entirely.

**Clash / VPN in TUN or global mode**

It may hijack LAN traffic. Add a direct rule for private ranges:

```yaml
rules:
  - IP-CIDR,192.168.0.0/16,DIRECT
  - IP-CIDR,10.0.0.0/8,DIRECT
```

---

## Security

**There is no authentication. Use it only on a network you trust.**

- The server listens on `0.0.0.0:8899`; anyone on the same subnet can read the clipboard and download files
- Fine at home; **do not run it on café, hotel or airport Wi-Fi**
- **Never expose it to the internet.** No port forwarding, no tunnels — it would publish your inbox and clipboard
- Traffic is plain HTTP. Do not sync passwords or one-time codes

---
---

## For developers

See `DEVELOPMENT.md` in the repository root for the project layout, HTTP API and
building instructions.

---

## License

[MIT](LICENSE)
