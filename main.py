"""
YouTube to MP4/MP3 Converter + Video Compressor
-----------------------------------
Local desktop application with a GUI that uses yt-dlp to download
YouTube videos as MP4 (video) or MP3 (audio), and FFmpeg to compress
video files stored on your computer.

REQUIRED FILES for the standalone .exe (same folder as the app):
    yt-dlp.exe   https://github.com/yt-dlp/yt-dlp/releases/latest
    qjs.exe      https://github.com/quickjs-ng/quickjs/releases/latest  (needed for YouTube)
    ffmpeg.exe   https://www.gyan.dev/ffmpeg/builds/

Running from source without yt-dlp.exe also works:
    pip install -U "yt-dlp[default]"

HOW TO RUN:
    python youtube_downloader.py
"""

import glob
import importlib.util
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from collections import deque
from tkinter import ttk, filedialog, messagebox

# Prevents a console window from flashing when running ffmpeg on Windows
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Lines ffmpeg prints with "-progress"; everything else is treated as log output
PROGRESS_KEYS = re.compile(
    r"^(frame|fps|stream_\d+_\d+_q|bitrate|total_size|out_time_us|out_time_ms|"
    r"out_time|dup_frames|drop_frames|speed|progress)="
)


def get_app_dir():
    """Folder where the running .exe (or this .py file) is located."""
    if getattr(sys, "frozen", False):
        # Running as a PyInstaller-built .exe
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_ffmpeg_location():
    """
    Returns the folder containing ffmpeg.exe if it's bundled next to the app,
    otherwise returns None so yt-dlp falls back to the system PATH.
    """
    local_ffmpeg = os.path.join(get_app_dir(), "ffmpeg.exe")
    if os.path.isfile(local_ffmpeg):
        return get_app_dir()
    return None


def get_ffmpeg_executable():
    """Full path to ffmpeg (bundled next to the app, or on the system PATH)."""
    local_ffmpeg = os.path.join(get_app_dir(), "ffmpeg.exe")
    if os.path.isfile(local_ffmpeg):
        return local_ffmpeg
    return shutil.which("ffmpeg")


def get_ytdlp_command():
    """
    The command that runs yt-dlp: the yt-dlp.exe next to the app (it can update itself),
    or the installed Python package when running from source. None if neither exists.
    """
    local_ytdlp = os.path.join(get_app_dir(), "yt-dlp.exe")
    if os.path.isfile(local_ytdlp):
        return [local_ytdlp]
    if not getattr(sys, "frozen", False) and importlib.util.find_spec("yt_dlp"):
        return [sys.executable, "-m", "yt_dlp"]
    return None


def get_video_info(ffmpeg_path, input_path):
    """
    Reads (duration in seconds, width, height, fps) from ffmpeg's own output,
    so ffprobe isn't needed. Anything that can't be read is returned as None.
    """
    try:
        result = subprocess.run(
            [ffmpeg_path, "-i", input_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        return None, None, None, None
    text = result.stderr

    duration = None
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if match:
        hours, minutes, seconds = match.groups()
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    width = height = fps = None
    video_line = next((line for line in text.splitlines() if "Video:" in line), "")
    size = re.search(r"[,\s](\d{2,5})x(\d{2,5})[,\s\[]", video_line)
    if size:
        width, height = int(size.group(1)), int(size.group(2))
    fps_match = re.search(r"([\d.]+)\s*fps", video_line)
    if fps_match:
        try:
            fps = float(fps_match.group(1))
        except ValueError:
            fps = None

    # Phone videos are often stored sideways with a rotation flag; ffmpeg rotates them
    # automatically, so the real width/height are swapped
    rotation = re.search(r"rotation of (-?\d+(?:\.\d+)?) degrees", text) or re.search(
        r"rotate\s*:\s*(-?\d+)", text
    )
    if rotation and width and height and abs(float(rotation.group(1))) % 180 == 90:
        width, height = height, width

    return duration, width, height, fps


def choose_resolution(video_bps, src_w, src_h, fps):
    """
    Picks the highest resolution that a video bitrate can support without looking blocky,
    judged by bits per pixel per frame. Never upscales.
    Resolutions are measured on the SHORTER side (like YouTube does), so 720 means
    1280x720 for a landscape video and 720x1280 for a portrait one.
    Returns that target size, or None to keep the original resolution.
    """
    if not src_w or not src_h:
        return None
    fps = min(fps or 30, 60)
    min_bpp = 0.06
    short, long_ = min(src_w, src_h), max(src_w, src_h)
    ratio = long_ / short
    candidates = [short] + [s for s in (2160, 1440, 1080, 720, 480, 360, 240) if s < short]
    for side in candidates:
        if video_bps / (ratio * side * side * fps) >= min_bpp:
            return None if side == short else side
    # Even the smallest size is tight: use it anyway
    return None if candidates[-1] == short else candidates[-1]


def format_size(num_bytes):
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}"
        size /= 1024


def unique_output_path(folder, base_name):
    """Never overwrite an existing file: adds _compressed, _compressed_2, ..."""
    candidate = os.path.join(folder, f"{base_name}_compressed.mp4")
    counter = 2
    while os.path.exists(candidate):
        candidate = os.path.join(folder, f"{base_name}_compressed_{counter}.mp4")
        counter += 1
    return candidate


class CompressionError(Exception):
    """A compression problem with a message that is safe to show to the user."""


class YoutubeDownloaderApp:
    # Color palette (dark mode)
    BG = "#1e1e2e"
    BG_ALT = "#2a2a3c"
    FG = "#e4e4ef"
    FG_MUTED = "#9a9ab0"
    ACCENT = "#e0304a"
    ACCENT_HOVER = "#c4283f"
    BORDER = "#3a3a4d"

    def __init__(self, root):
        self.root = root
        self.root.title("VPress")
        self.root.geometry("560x530")
        self.root.resizable(False, False)
        self.root.configure(bg=self.BG)

        # --- Download tab state ---
        self.output_dir = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Downloads"))
        self.format_choice = tk.StringVar(value="mp4")
        self.status_text = tk.StringVar(value="Ready.")

        # Quality options
        self.video_quality_options = ["Best available", "2160p (4K)", "1440p (2K)", "1080p", "720p", "480p", "360p"]
        self.audio_quality_options = ["320 kbps", "256 kbps", "192 kbps", "128 kbps", "96 kbps"]
        self.video_quality = tk.StringVar(value=self.video_quality_options[0])
        self.audio_quality = tk.StringVar(value=self.audio_quality_options[0])

        # --- Compress tab state ---
        # Lower CRF = better quality and bigger file
        self.compression_levels = {
            "Light (high quality)": 23,
            "Balanced (recommended)": 28,
            "Strong (smallest size)": 32,
        }
        self.resolution_options = {
            "Keep original": None,
            "1080p": 1080,
            "720p": 720,
            "480p": 480,
            "360p": 360,
        }
        self.compress_input = tk.StringVar()
        self.compress_output_dir = tk.StringVar()
        self.compress_mode = tk.StringVar(value="level")  # "level" or "size"
        self.compress_target_mb = tk.StringVar(value="50")
        self.compress_level = tk.StringVar(value="Balanced (recommended)")
        self.compress_resolution = tk.StringVar(value="Keep original")
        self.compress_status_text = tk.StringVar(value="Select a video to compress.")

        self._setup_style()
        self._build_ui()
        self._update_quality_visibility()

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")

        style.configure(
            "TCombobox",
            fieldbackground=self.BG_ALT,
            background=self.BG_ALT,
            foreground=self.FG,
            arrowcolor=self.FG,
            bordercolor=self.BORDER,
            lightcolor=self.BG_ALT,
            darkcolor=self.BG_ALT,
            padding=4,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", self.BG_ALT)],
            foreground=[("readonly", self.FG)],
        )
        # The Combobox dropdown list uses the option database, not ttk.Style
        self.root.option_add("*TCombobox*Listbox.background", self.BG_ALT)
        self.root.option_add("*TCombobox*Listbox.foreground", self.FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", self.ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "white")

        style.configure(
            "TProgressbar",
            troughcolor=self.BG_ALT,
            background=self.ACCENT,
            bordercolor=self.BG_ALT,
            lightcolor=self.ACCENT,
            darkcolor=self.ACCENT,
        )

        # Tabs
        style.configure("TNotebook", background=self.BG, borderwidth=0, tabmargins=(8, 8, 8, 0))
        style.configure(
            "TNotebook.Tab",
            background=self.BG_ALT,
            foreground=self.FG_MUTED,
            padding=(18, 8),
            borderwidth=0,
            focuscolor=self.BG_ALT,
            font=("Segoe UI", 10, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", self.ACCENT)],
            foreground=[("selected", "white")],
        )

    def _build_ui(self):
        # Shared widget styles used by both tabs
        self.label_kwargs = {"bg": self.BG, "fg": self.FG, "font": ("Segoe UI", 10, "bold")}
        self.entry_kwargs = {
            "bg": self.BG_ALT,
            "fg": self.FG,
            "insertbackground": self.FG,
            "relief": "flat",
            "highlightthickness": 1,
            "highlightbackground": self.BORDER,
            "highlightcolor": self.ACCENT,
        }
        self.small_button_kwargs = {
            "bg": self.BG_ALT,
            "fg": self.FG,
            "activebackground": self.BORDER,
            "activeforeground": self.FG,
            "relief": "flat",
            "padx": 10,
            "cursor": "hand2",
        }

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True)

        self.tab_download = tk.Frame(self.notebook, bg=self.BG)
        self.tab_compress = tk.Frame(self.notebook, bg=self.BG)
        self.notebook.add(self.tab_download, text="Download")
        self.notebook.add(self.tab_compress, text="Compress")

        self._build_download_tab(self.tab_download)
        self._build_compress_tab(self.tab_compress)

    # ------------------------------------------------------------------
    # Download tab
    # ------------------------------------------------------------------
    def _build_download_tab(self, parent):
        pad = {"padx": 12, "pady": 8}
        parent.columnconfigure(0, weight=1)

        # Video link
        tk.Label(parent, text="YouTube or Instagram link:", **self.label_kwargs).grid(
            row=0, column=0, sticky="w", **pad
        )
        self.url_entry = tk.Entry(parent, width=55, **self.entry_kwargs)
        self.url_entry.grid(row=1, column=0, columnspan=3, sticky="we", padx=12, ipady=4)

        # Format
        tk.Label(parent, text="Output format:", **self.label_kwargs).grid(
            row=2, column=0, sticky="w", **pad
        )
        frame_fmt = tk.Frame(parent, bg=self.BG)
        frame_fmt.grid(row=3, column=0, columnspan=3, sticky="w", padx=12)
        radio_kwargs = {
            "bg": self.BG,
            "fg": self.FG,
            "selectcolor": self.BG_ALT,
            "activebackground": self.BG,
            "activeforeground": self.FG,
            "highlightthickness": 0,
        }
        tk.Radiobutton(
            frame_fmt, text="Video (MP4)", variable=self.format_choice, value="mp4",
            command=self._update_quality_visibility, **radio_kwargs,
        ).pack(side="left", padx=(0, 20))
        tk.Radiobutton(
            frame_fmt, text="Audio (MP3)", variable=self.format_choice, value="mp3",
            command=self._update_quality_visibility, **radio_kwargs,
        ).pack(side="left")

        # Quality
        self.quality_label = tk.Label(parent, text="Quality:", **self.label_kwargs)
        self.quality_label.grid(row=4, column=0, sticky="w", **pad)

        self.video_quality_menu = ttk.Combobox(
            parent, textvariable=self.video_quality, values=self.video_quality_options,
            state="readonly", width=20,
        )
        self.audio_quality_menu = ttk.Combobox(
            parent, textvariable=self.audio_quality, values=self.audio_quality_options,
            state="readonly", width=20,
        )
        # Both occupy the same spot; only one is visible at a time
        self.video_quality_menu.grid(row=5, column=0, columnspan=3, sticky="w", padx=12)
        self.audio_quality_menu.grid(row=5, column=0, columnspan=3, sticky="w", padx=12)

        # Destination folder
        tk.Label(parent, text="Destination folder:", **self.label_kwargs).grid(
            row=6, column=0, sticky="w", **pad
        )
        frame_dir = tk.Frame(parent, bg=self.BG)
        frame_dir.grid(row=7, column=0, columnspan=3, sticky="we", padx=12)
        self.dir_entry = tk.Entry(frame_dir, textvariable=self.output_dir, width=42, **self.entry_kwargs)
        self.dir_entry.pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(
            frame_dir, text="Browse...", command=self._choose_dir, **self.small_button_kwargs,
        ).pack(side="left", padx=(6, 0))

        # Download button + update button
        frame_actions = tk.Frame(parent, bg=self.BG)
        frame_actions.grid(row=8, column=0, columnspan=3, pady=(20, 8))

        self.download_btn = tk.Button(
            frame_actions,
            text="Download",
            font=("Segoe UI", 11, "bold"),
            bg=self.ACCENT,
            fg="white",
            activebackground=self.ACCENT_HOVER,
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            command=self._start_download,
        )
        self.download_btn.pack(side="left", ipadx=10, ipady=6, padx=(0, 10))

        self.update_btn = tk.Button(
            frame_actions,
            text="⟳ Update yt-dlp",
            font=("Segoe UI", 10),
            bg=self.BG_ALT,
            fg=self.FG,
            activebackground=self.BORDER,
            activeforeground=self.FG,
            relief="flat",
            cursor="hand2",
            command=self._start_update,
        )
        self.update_btn.pack(side="left", ipadx=8, ipady=6)

        # Progress bar
        self.progress = ttk.Progressbar(
            parent, orient="horizontal", length=500, mode="determinate", style="TProgressbar"
        )
        self.progress.grid(row=9, column=0, columnspan=3, padx=12)

        # Status
        tk.Label(parent, textvariable=self.status_text, bg=self.BG, fg=self.FG_MUTED).grid(
            row=10, column=0, columnspan=3, pady=(8, 0)
        )

    def _update_quality_visibility(self):
        if self.format_choice.get() == "mp3":
            self.video_quality_menu.grid_remove()
            self.audio_quality_menu.grid()
        else:
            self.audio_quality_menu.grid_remove()
            self.video_quality_menu.grid()

    def _start_update(self):
        command = get_ytdlp_command()
        if command is None:
            self._show_missing_ytdlp()
            return

        self.download_btn.config(state="disabled")
        self.update_btn.config(state="disabled")
        self.status_text.set("Updating yt-dlp...")
        self.progress.config(mode="indeterminate")
        self.progress.start(12)

        thread = threading.Thread(target=self._update_ytdlp, args=(command,), daemon=True)
        thread.start()

    def _update_ytdlp(self, command):
        if len(command) == 1:
            update_cmd = command + ["-U"]  # yt-dlp.exe updates itself
        else:
            update_cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp[default]"]
        try:
            result = subprocess.run(
                update_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            if result.returncode == 0:
                self.status_text.set("yt-dlp is up to date.")
            else:
                self.status_text.set("Failed to update yt-dlp.")
                messagebox.showerror(
                    "Update error",
                    f"Could not update yt-dlp:\n\n{(result.stderr or result.stdout)[-800:]}",
                )
        except Exception as e:
            self.status_text.set("Failed to update yt-dlp.")
            messagebox.showerror("Update error", f"An error occurred:\n\n{e}")
        finally:
            self.progress.stop()
            self.progress.config(mode="determinate")
            self.progress["value"] = 0
            self.download_btn.config(state="normal")
            self.update_btn.config(state="normal")

    def _show_missing_ytdlp(self):
        messagebox.showerror(
            "yt-dlp not found",
            "'yt-dlp.exe' was not found.\n\n"
            "Extract the whole zip and keep yt-dlp.exe in the same folder as this app.",
        )

    def _choose_dir(self):
        chosen = filedialog.askdirectory(initialdir=self.output_dir.get())
        if chosen:
            self.output_dir.set(chosen)

    def _start_download(self):
        url = self.url_entry.get().strip()
        if not url:
            messagebox.showwarning("Warning", "Please paste a YouTube or Instagram link.")
            return
        command = get_ytdlp_command()
        if command is None:
            self._show_missing_ytdlp()
            return

        if get_ffmpeg_executable() is None:
            messagebox.showerror(
                "FFmpeg not found",
                "FFmpeg was not found next to the app or on your system PATH.\n\n"
                "Make sure 'ffmpeg.exe' is in the same folder as this app, "
                "or install FFmpeg and add it to your PATH.",
            )
            return

        self.download_btn.config(state="disabled")
        self.update_btn.config(state="disabled")
        self.status_text.set("Starting...")
        self.progress["value"] = 0

        thread = threading.Thread(target=self._download, args=(command, url), daemon=True)
        thread.start()

    def _build_download_command(self, command, url):
        is_instagram = "instagram.com" in url.lower()
        name = "%(title).80s [%(id)s]" if is_instagram else "%(title)s"
        if self.format_choice.get() == "mp3":
            # A different name, so extracting audio never touches an MP4 downloaded before
            name += " (audio)"
        name += ".%(ext)s"
        cmd = command + [
            "--ignore-config", "--no-playlist", "--newline", "--encoding", "utf-8",
            "--progress-template", "download:PROGRESS %(progress._percent_str)s",
            "-o", os.path.join(self.output_dir.get().replace("%", "%%"), name),
        ]

        ffmpeg_location = get_ffmpeg_location()
        if ffmpeg_location:
            cmd += ["--ffmpeg-location", ffmpeg_location]
        # JavaScript engine needed for YouTube: the small QuickJS first, Deno as an alternative
        for runtime, filename in (("quickjs", "qjs.exe"), ("deno", "deno.exe")):
            engine = os.path.join(get_app_dir(), filename)
            if os.path.isfile(engine):
                cmd += ["--js-runtimes", f"{runtime}:{engine}"]
                break

        if self.format_choice.get() == "mp3":
            # Extract only the digits, e.g. "192 kbps" -> "192"
            kbps = "".join(ch for ch in self.audio_quality.get() if ch.isdigit())
            cmd += ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", f"{kbps}K"]
        else:
            digits = self.video_quality.get().split("p")[0]
            max_height = int(digits) if digits.isdigit() else None
            if is_instagram:
                # Reels are vertical: "res" measures the shorter side
                sort = f"res:{max_height},vcodec:h264" if max_height else "vcodec:h264"
                cmd += ["-f", "bestvideo+bestaudio/best", "-S", sort]
            elif max_height:
                cmd += ["-f", (
                    f"bestvideo[height<={max_height}][ext=mp4]+bestaudio[ext=m4a]"
                    f"/best[height<={max_height}][ext=mp4]/best[height<={max_height}]"
                )]
            else:
                cmd += ["-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"]
            cmd += ["--merge-output-format", "mp4"]

        return cmd + ["--", url]

    def _download(self, command, url):
        log_tail = deque(maxlen=30)
        try:
            process = subprocess.Popen(
                self._build_download_command(command, url),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            for raw_line in process.stdout:
                line = raw_line.strip()
                if line.startswith("PROGRESS"):
                    match = re.search(r"([\d.]+)%", line)
                    if match:
                        pct = float(match.group(1))
                        self.progress["value"] = pct
                        self.status_text.set(f"Downloading... {pct:.1f}%")
                elif line:
                    log_tail.append(line)
                    if line.startswith(("[Merger]", "[ExtractAudio]")):
                        self.status_text.set("Converting/processing final file...")
            process.wait()

            if process.returncode == 0:
                self.progress["value"] = 100
                self.status_text.set("Done! File saved successfully.")
            else:
                self.status_text.set("An error occurred.")
                self._show_download_error(url, log_tail)
        except Exception as e:
            self.status_text.set("An error occurred.")
            messagebox.showerror("Error", f"Could not download the video:\n\n{e}")
        finally:
            self.download_btn.config(state="normal")
            self.update_btn.config(state="normal")

    def _show_download_error(self, url, log_tail):
        errors = [line for line in log_tail if line.startswith("ERROR")] or list(log_tail)
        details = "\n".join(errors)[-600:]
        if "instagram.com" in url.lower() and "login required" in details.lower():
            messagebox.showerror(
                "Instagram blocked the download",
                "Instagram is asking for a login (private post, or too many requests).\n\n"
                "Only public posts can be downloaded. Wait a few minutes and try again.",
            )
        else:
            messagebox.showerror(
                "Error",
                f"Could not download the video:\n\n{details}\n\n"
                "Tip: click 'Update yt-dlp' and try again.",
            )

    # ------------------------------------------------------------------
    # Compress tab
    # ------------------------------------------------------------------
    def _build_compress_tab(self, parent):
        pad = {"padx": 12, "pady": 8}
        parent.columnconfigure(0, weight=1)

        # Video file
        tk.Label(parent, text="Video file:", **self.label_kwargs).grid(
            row=0, column=0, sticky="w", **pad
        )
        frame_file = tk.Frame(parent, bg=self.BG)
        frame_file.grid(row=1, column=0, columnspan=3, sticky="we", padx=12)
        self.compress_file_entry = tk.Entry(
            frame_file, textvariable=self.compress_input, width=42, **self.entry_kwargs
        )
        self.compress_file_entry.pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(
            frame_file, text="Browse...", command=self._choose_compress_file, **self.small_button_kwargs,
        ).pack(side="left", padx=(6, 0))

        # Compression mode: quality level or target size
        frame_mode = tk.Frame(parent, bg=self.BG)
        frame_mode.grid(row=2, column=0, columnspan=3, sticky="w", padx=12, pady=(12, 0))
        radio_kwargs = {
            "bg": self.BG,
            "fg": self.FG,
            "selectcolor": self.BG_ALT,
            "activebackground": self.BG,
            "activeforeground": self.FG,
            "highlightthickness": 0,
        }
        tk.Radiobutton(
            frame_mode, text="By quality level", variable=self.compress_mode, value="level",
            command=self._update_compress_mode_visibility, **radio_kwargs,
        ).pack(side="left", padx=(0, 20))
        tk.Radiobutton(
            frame_mode, text="By target size (MB)", variable=self.compress_mode, value="size",
            command=self._update_compress_mode_visibility, **radio_kwargs,
        ).pack(side="left")

        # Mode-specific option + max resolution, side by side
        frame_opts = tk.Frame(parent, bg=self.BG)
        frame_opts.grid(row=3, column=0, columnspan=3, sticky="we", padx=12, pady=(12, 0))
        self.compress_opt_label = tk.Label(frame_opts, text="Compression level:", **self.label_kwargs)
        self.compress_opt_label.grid(row=0, column=0, sticky="w")
        self.compress_res_label = tk.Label(frame_opts, text="Max resolution:", **self.label_kwargs)
        self.compress_res_label.grid(row=0, column=1, sticky="w", padx=(20, 0))

        # Both occupy the same spot; only one is visible at a time
        self.compress_level_menu = ttk.Combobox(
            frame_opts, textvariable=self.compress_level,
            values=list(self.compression_levels.keys()), state="readonly", width=24,
        )
        self.compress_level_menu.grid(row=1, column=0, sticky="w", pady=(4, 0))

        self.compress_size_frame = tk.Frame(frame_opts, bg=self.BG)
        self.compress_size_frame.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.compress_size_entry = tk.Entry(
            self.compress_size_frame, textvariable=self.compress_target_mb, width=10, **self.entry_kwargs
        )
        self.compress_size_entry.pack(side="left", ipady=4)
        tk.Label(self.compress_size_frame, text="MB", bg=self.BG, fg=self.FG).pack(
            side="left", padx=(6, 0)
        )

        # Resolution: a manual choice in quality mode, automatic in target size mode
        self.compress_res_menu = ttk.Combobox(
            frame_opts, textvariable=self.compress_resolution,
            values=list(self.resolution_options.keys()), state="readonly", width=16,
        )
        self.compress_res_menu.grid(row=1, column=1, sticky="w", padx=(20, 0), pady=(4, 0))
        self.compress_auto_label = tk.Label(
            frame_opts, text="Automatic (best for this size)", bg=self.BG, fg=self.FG_MUTED
        )
        self.compress_auto_label.grid(row=1, column=1, sticky="w", padx=(20, 0), pady=(4, 0))

        # Destination folder
        tk.Label(parent, text="Destination folder:", **self.label_kwargs).grid(
            row=4, column=0, sticky="w", **pad
        )
        frame_dest = tk.Frame(parent, bg=self.BG)
        frame_dest.grid(row=5, column=0, columnspan=3, sticky="we", padx=12)
        self.compress_dir_entry = tk.Entry(
            frame_dest, textvariable=self.compress_output_dir, width=42, **self.entry_kwargs
        )
        self.compress_dir_entry.pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(
            frame_dest, text="Browse...", command=self._choose_compress_dir, **self.small_button_kwargs,
        ).pack(side="left", padx=(6, 0))

        # Compress button
        self.compress_btn = tk.Button(
            parent,
            text="Compress",
            font=("Segoe UI", 11, "bold"),
            bg=self.ACCENT,
            fg="white",
            activebackground=self.ACCENT_HOVER,
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            command=self._start_compress,
        )
        self.compress_btn.grid(row=6, column=0, columnspan=3, pady=(20, 8), ipadx=10, ipady=6)

        # Progress bar
        self.compress_progress = ttk.Progressbar(
            parent, orient="horizontal", length=500, mode="determinate", style="TProgressbar"
        )
        self.compress_progress.grid(row=7, column=0, columnspan=3, padx=12)

        # Status
        tk.Label(parent, textvariable=self.compress_status_text, bg=self.BG, fg=self.FG_MUTED).grid(
            row=8, column=0, columnspan=3, pady=(8, 0)
        )

        self._update_compress_mode_visibility()

    def _update_compress_mode_visibility(self):
        if self.compress_mode.get() == "size":
            self.compress_opt_label.config(text="Target size:")
            self.compress_level_menu.grid_remove()
            self.compress_size_frame.grid()
            self.compress_res_label.config(text="Resolution:")
            self.compress_res_menu.grid_remove()
            self.compress_auto_label.grid()
        else:
            self.compress_opt_label.config(text="Compression level:")
            self.compress_size_frame.grid_remove()
            self.compress_level_menu.grid()
            self.compress_res_label.config(text="Max resolution:")
            self.compress_auto_label.grid_remove()
            self.compress_res_menu.grid()

    def _choose_compress_file(self):
        path = filedialog.askopenfilename(
            title="Select a video",
            filetypes=[
                ("Video files", "*.mp4 *.mkv *.mov *.avi *.webm *.flv *.wmv *.m4v"),
                ("All files", "*.*"),
            ],
        )
        if path:
            self.compress_input.set(path)
            # Default the destination to the same folder as the original (can be changed)
            self.compress_output_dir.set(os.path.dirname(path))
            self.compress_status_text.set("Ready.")
            self.compress_progress["value"] = 0

    def _choose_compress_dir(self):
        chosen = filedialog.askdirectory(initialdir=self.compress_output_dir.get() or None)
        if chosen:
            self.compress_output_dir.set(chosen)

    def _start_compress(self):
        input_path = self.compress_input.get().strip()
        if not input_path:
            messagebox.showwarning("Warning", "Please select a video file.")
            return
        if not os.path.isfile(input_path):
            messagebox.showerror("File not found", "The selected video file does not exist.")
            return

        ffmpeg_path = get_ffmpeg_executable()
        if ffmpeg_path is None:
            messagebox.showerror(
                "FFmpeg not found",
                "FFmpeg was not found next to the app or on your system PATH.\n\n"
                "Make sure 'ffmpeg.exe' is in the same folder as this app, "
                "or install FFmpeg and add it to your PATH.",
            )
            return

        out_dir = self.compress_output_dir.get().strip() or os.path.dirname(input_path)
        if not os.path.isdir(out_dir):
            messagebox.showerror("Folder not found", "The destination folder does not exist.")
            return

        target_mb = None
        if self.compress_mode.get() == "size":
            try:
                target_mb = float(self.compress_target_mb.get().strip().replace(",", "."))
                if target_mb <= 0:
                    raise ValueError
            except ValueError:
                messagebox.showwarning("Warning", "Please enter a valid target size in MB (for example: 25).")
                return
            original_mb = os.path.getsize(input_path) / (1024 * 1024)
            if target_mb >= original_mb:
                messagebox.showinfo(
                    "Target too large",
                    f"The original video is only {original_mb:.1f} MB, so a target of "
                    f"{target_mb:g} MB wouldn't make it smaller.\n\nChoose a smaller target.",
                )
                return

        self.compress_btn.config(state="disabled")
        self.compress_status_text.set("Starting...")
        self.compress_progress["value"] = 0

        thread = threading.Thread(
            target=self._compress, args=(ffmpeg_path, input_path, out_dir, target_mb), daemon=True
        )
        thread.start()

    def _run_ffmpeg(self, cmd, duration, start_pct, end_pct, label, log_tail):
        """Runs one ffmpeg process, mapping its progress onto [start_pct, end_pct]. Returns the exit code."""
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        for raw_line in process.stdout:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(("out_time_us=", "out_time_ms=")):
                if duration:
                    try:
                        seconds = int(line.split("=", 1)[1]) / 1_000_000
                    except ValueError:
                        continue
                    local = max(0.0, min(1.0, seconds / duration))
                    overall = start_pct + local * (end_pct - start_pct)
                    self.compress_progress["value"] = overall
                    self.compress_status_text.set(f"{label}... {overall:.1f}%")
            elif not PROGRESS_KEYS.match(line):
                log_tail.append(line)
        process.wait()
        return process.returncode

    def _compress(self, ffmpeg_path, input_path, out_dir, target_mb):
        max_height = self.resolution_options[self.compress_resolution.get()]
        base_name = os.path.splitext(os.path.basename(input_path))[0]
        output_path = unique_output_path(out_dir, base_name)
        duration, src_w, src_h, fps = get_video_info(ffmpeg_path, input_path)
        # Only ever scales down; -2 keeps the aspect ratio with an even width
        scale_args = ["-vf", f"scale=-2:'min(ih,{max_height})'"] if max_height else []
        log_tail = deque(maxlen=30)
        pass_log = os.path.join(tempfile.gettempdir(), f"ytconverter_pass_{os.getpid()}")

        try:
            if target_mb is None:
                # --- Quality mode: constant quality (CRF), single pass ---
                crf = self.compression_levels[self.compress_level.get()]
                cmd = (
                    [ffmpeg_path, "-y", "-i", input_path,
                     "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p"]
                    + scale_args
                    + ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                       "-progress", "pipe:1", "-nostats", output_path]
                )
                # If the duration can't be read, show a moving bar instead of a percentage
                if not duration:
                    self.compress_progress.config(mode="indeterminate")
                    self.compress_progress.start(12)
                    self.compress_status_text.set("Compressing...")
                returncode = self._run_ffmpeg(cmd, duration, 0, 100, "Compressing", log_tail)
            else:
                # --- Target size mode: two-pass encode at a calculated bitrate ---
                if not duration:
                    raise CompressionError(
                        "Could not read the video's duration, which is needed to reach a target size.\n\n"
                        "Try the 'By quality level' option instead."
                    )
                audio_bps = 128_000
                # 5% safety margin for container overhead
                total_bits = target_mb * 1024 * 1024 * 8 * 0.95
                video_bps = total_bits / duration - audio_bps
                if video_bps < 100_000:
                    audio_bps = 64_000
                    video_bps = total_bits / duration - audio_bps
                if video_bps < 50_000:
                    min_mb = (50_000 + 64_000) * duration / (1024 * 1024 * 8 * 0.95)
                    raise CompressionError(
                        f"{target_mb:g} MB is too small for a video of this length.\n\n"
                        f"Try at least {math.ceil(min_mb)} MB."
                    )

                # The resolution is chosen automatically: the highest one this bitrate can support
                auto_side = choose_resolution(video_bps, src_w, src_h, fps)
                if not auto_side:
                    scale_args = []
                elif src_w >= src_h:
                    scale_args = ["-vf", f"scale=-2:{auto_side}"]  # landscape: fix the height
                else:
                    scale_args = ["-vf", f"scale={auto_side}:-2"]  # portrait: fix the width
                chosen_resolution = f"{auto_side}p" if auto_side else "original resolution"

                null_target = "NUL" if os.name == "nt" else "/dev/null"
                common = (
                    [ffmpeg_path, "-y", "-i", input_path,
                     "-c:v", "libx264", "-preset", "medium", "-b:v", str(int(video_bps)),
                     "-pix_fmt", "yuv420p"]
                    + scale_args
                    + ["-passlogfile", pass_log]
                )
                pass1 = common + ["-pass", "1", "-an", "-f", "null",
                                  "-progress", "pipe:1", "-nostats", null_target]
                pass2 = common + ["-pass", "2", "-c:a", "aac", "-b:a", str(audio_bps),
                                  "-movflags", "+faststart",
                                  "-progress", "pipe:1", "-nostats", output_path]

                returncode = self._run_ffmpeg(pass1, duration, 0, 50, "Analyzing (pass 1/2)", log_tail)
                if returncode == 0:
                    returncode = self._run_ffmpeg(pass2, duration, 50, 100, "Compressing (pass 2/2)", log_tail)

            if returncode == 0:
                self.compress_progress.stop()
                self.compress_progress.config(mode="determinate")
                self.compress_progress["value"] = 100
                before = os.path.getsize(input_path)
                after = os.path.getsize(output_path)
                if target_mb is not None:
                    self.compress_status_text.set(
                        f"Done! {format_size(before)} → {format_size(after)} "
                        f"(target: {target_mb:g} MB, {chosen_resolution})"
                    )
                elif after < before:
                    saved = (1 - after / before) * 100
                    self.compress_status_text.set(
                        f"Done! {format_size(before)} → {format_size(after)} ({saved:.0f}% smaller)"
                    )
                else:
                    self.compress_status_text.set(
                        f"Done, but no size reduction ({format_size(before)} → {format_size(after)}). "
                        "Try a stronger level or lower resolution."
                    )
            else:
                self._remove_partial_output(output_path)
                self.compress_status_text.set("Compression failed.")
                messagebox.showerror(
                    "Compression error",
                    "FFmpeg could not compress this video:\n\n" + "\n".join(log_tail)[-800:],
                )
        except CompressionError as e:
            self._remove_partial_output(output_path)
            self.compress_status_text.set("Can't compress with these settings.")
            messagebox.showwarning("Cannot compress", str(e))
        except Exception as e:
            self._remove_partial_output(output_path)
            self.compress_status_text.set("Compression failed.")
            messagebox.showerror("Compression error", f"An error occurred:\n\n{e}")
        finally:
            for leftover in glob.glob(pass_log + "*"):
                self._remove_partial_output(leftover)
            self.compress_progress.stop()
            self.compress_progress.config(mode="determinate")
            self.compress_btn.config(state="normal")

    @staticmethod
    def _remove_partial_output(path):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def set_app_icon(root):
    """Uses logo.ico for the title bar, the taskbar and every popup window."""
    # PyInstaller unpacks files added with --add-data into sys._MEIPASS
    base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    icon_path = os.path.join(base_dir, "logo.ico")
    if os.path.isfile(icon_path):
        root.iconbitmap(default=icon_path)


if __name__ == "__main__":
    if sys.platform == "win32":
        # Gives the app its own taskbar identity; otherwise Windows may show Python's icon
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VPress.App")

    root = tk.Tk()
    set_app_icon(root)
    app = YoutubeDownloaderApp(root)
    root.mainloop()
