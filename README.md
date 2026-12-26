# VPress

A dark-mode Windows app to **download videos from YouTube and Instagram** and to **compress videos** stored on your computer. No installation and no Python required.

![Platform](https://img.shields.io/badge/platform-Windows-blue)
![Python](https://img.shields.io/badge/built%20with-Python-yellow)

---

## ✨ Features

### ⬇️ Download
- YouTube videos and public Instagram reels
- Save as **MP4** (video) or **MP3** (audio)
- Choose the video quality (up to 4K, when available) or the audio bitrate (up to 320 kbps)
- Downloads a single video from YouTube links, not the whole playlist
- **Update yt-dlp** button to get the latest fixes without waiting for a new release

### 🗜️ Compress
- Works with MP4, MKV, MOV, AVI, WebM and more
- **By quality level:** Light, Balanced or Strong, with an optional maximum resolution
- **By target size:** type the size in MB and VPress picks the best resolution for it
- Your original file is never modified

---

## 🚀 Getting Started

1. Download the latest archive from the [Releases](../../releases/latest) page
2. Extract **everything** to a normal folder, such as your Desktop (avoid `Program Files`)
3. Run `VPress.exe`

The folder must contain these files side by side:

| File | Purpose |
|---|---|
| `VPress.exe` | The app |
| `yt-dlp.exe` | Downloads the videos |
| `qjs.exe` | JavaScript engine needed for YouTube |
| `ffmpeg.exe` | Converts and compresses audio and video |

---

## 🩹 Troubleshooting

| Problem | What to try |
|---|---|
| A download suddenly fails | Click **Update yt-dlp** and try again |
| `yt-dlp not found` or `FFmpeg not found` | Extract the whole archive and keep all files together |
| Instagram asks for a login | Only public posts are supported. Wait a few minutes and retry |

YouTube and Instagram change often, so downloads may stop working until yt-dlp releases a fix. Compression runs entirely on your computer.

---

## 🛠️ Run from Source

Requires Python 3 and FFmpeg (next to the script or on your PATH). YouTube downloads also need `qjs.exe` next to the script, or Deno.

```bash
pip install -r requirements.txt
python main.py
```

### Build the executable

```bash
pip install pyinstaller
python -m PyInstaller --onefile --windowed --icon logo.ico --add-data "logo.ico;." --name VPress main.py
```

The executable is created in the `dist/` folder.

---

## 🙏 Built With

- [yt-dlp](https://github.com/yt-dlp/yt-dlp)
- [FFmpeg](https://ffmpeg.org/)
- [QuickJS-NG](https://github.com/quickjs-ng/quickjs)
- [Tkinter](https://docs.python.org/3/library/tkinter.html) and [PyInstaller](https://pyinstaller.org/)

The bundled third-party tools are distributed under their own licenses.

---

## ⚠️ Disclaimer

For personal use only. Only download content you own or have permission to use. Downloading from YouTube or Instagram may violate their terms of service.
