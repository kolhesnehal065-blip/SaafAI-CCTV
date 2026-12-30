"""Shared branded UI & capture engine for SaafAI Desktop Agents."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext
from typing import Any, Dict, List

from PIL import Image, ImageOps, ImageTk

from capture import fetch_cameras, grab_frame_bytes, send_heartbeat, upload_frame


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(relative_path: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    candidate = base / relative_path
    if candidate.exists():
        return candidate
    return Path(__file__).resolve().parent / relative_path


CONFIG_PATH = app_dir() / "agent_config.json"


def load_config() -> Dict[str, Any]:
    defaults: Dict[str, Any] = {
        "url": os.getenv("SAAFAI_URL", "https://saafai-cctv.onrender.com"),
        "agent_key": os.getenv("SAAFAI_AGENT_KEY", ""),
        "company_id": os.getenv("SAAFAI_COMPANY_ID", "").strip(),
        "auto_start": False,
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for k in defaults:
                if k in saved and saved[k] is not None:
                    defaults[k] = saved[k].strip() if isinstance(saved[k], str) else saved[k]
        except Exception:
            pass
    return defaults


def save_config(url: str, agent_key: str, company_id: str, auto_start: bool) -> None:
    try:
        CONFIG_PATH.write_text(
            json.dumps(
                {
                    "url": url.strip().rstrip("/"),
                    "agent_key": agent_key.strip(),
                    "company_id": company_id.strip(),
                    "auto_start": bool(auto_start),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


def _install_windows_startup(exe_path: Path) -> None:
    startup_dir = Path(os.getenv("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    if not startup_dir.exists():
        raise RuntimeError("Windows Startup folder not found.")
    bat_path = startup_dir / "SaafAI-Auto-Service.bat"
    bat_path.write_text(f'@echo off\nstart "" "{exe_path}"\n', encoding="utf-8")


class SaafAIAgentWindow:
    def __init__(self, root: tk.Tk, mode: str = "station") -> None:
        self.root = root
        self.mode = mode  # "station" (interactive) or "autoservice" (auto-starts immediately)
        title = (
            "SaafAI CCTV — Auto-Start Service"
            if mode == "autoservice"
            else "SaafAI CCTV — Station Agent"
        )
        self.root.title(title)
        self.root.geometry("720x580")
        self.root.minsize(640, 500)
        self.root.configure(bg="#070b14")

        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._log_queue: queue.Queue[str] = queue.Queue()
        self._images: List[ImageTk.PhotoImage] = []

        self._set_window_icon()
        cfg = load_config()
        self._build_ui(cfg)
        self._poll_logs()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        if self.mode == "autoservice" or cfg.get("auto_start"):
            self.root.after(400, self._start_agent)

    def _set_window_icon(self) -> None:
        try:
            mascot_path = resource_path("backend/static/assets/saafai-mascot.jpg")
            if mascot_path.exists():
                img = Image.open(mascot_path).convert("RGBA")
                img = ImageOps.contain(img, (64, 64))
                photo = ImageTk.PhotoImage(img)
                self.root.iconphoto(True, photo)
                self._images.append(photo)
        except Exception:
            pass

    def _load_brand_image(self, rel_path: str, size: tuple[int, int]) -> ImageTk.PhotoImage | None:
        p = resource_path(rel_path)
        if not p.exists():
            return None
        try:
            img = Image.open(p).convert("RGBA")
            img = ImageOps.contain(img, size)
            photo = ImageTk.PhotoImage(img)
            self._images.append(photo)
            return photo
        except Exception:
            return None

    def _build_ui(self, cfg: Dict[str, Any]) -> None:
        bg = "#070b14"
        card = "#0e1525"
        card_border = "#1e2d4a"
        fg = "#f1f5f9"
        muted = "#94a3b8"

        # --- Branded Hero Header ---
        hero = tk.Frame(
            self.root,
            bg=card,
            padx=18,
            pady=14,
            highlightbackground=card_border,
            highlightthickness=1,
        )
        hero.pack(fill="x", padx=18, pady=(16, 12))

        mascot_photo = self._load_brand_image("backend/static/assets/saafai-mascot.jpg", (68, 68))
        if mascot_photo:
            m_lbl = tk.Label(hero, image=mascot_photo, bg=card)
            m_lbl.pack(side="left", padx=(0, 14))

        title_col = tk.Frame(hero, bg=card)
        title_col.pack(side="left", fill="x", expand=True)

        logo_photo = self._load_brand_image("backend/static/assets/saafai-logo.jpg", (110, 34))
        if logo_photo:
            l_frame = tk.Frame(title_col, bg="#ffffff", padx=8, pady=3)
            l_frame.pack(anchor="w", pady=(0, 4))
            tk.Label(l_frame, image=logo_photo, bg="#ffffff").pack()

        subtitle = (
            "24/7 Auto-Start Service · Automatically resumes capture after reboot"
            if self.mode == "autoservice"
            else "On-Site Station Agent · Syncs cameras & uploads frames to Cloudinary"
        )
        tk.Label(
            title_col,
            text=subtitle,
            font=("Segoe UI", 9),
            fg=muted,
            bg=card,
        ).pack(anchor="w")

        status_col = tk.Frame(hero, bg=card)
        status_col.pack(side="right", anchor="n")
        self.status_lbl = tk.Label(
            status_col,
            text="● STOPPED",
            font=("Consolas", 10, "bold"),
            fg="#94a3b8",
            bg="#141e33",
            padx=10,
            pady=5,
        )
        self.status_lbl.pack(anchor="e")
        self.cam_count_lbl = tk.Label(
            status_col,
            text="Cameras: --",
            font=("Consolas", 8),
            fg=muted,
            bg=card,
            pady=4,
        )
        self.cam_count_lbl.pack(anchor="e")

        # --- Configuration Card ---
        form = tk.Frame(
            self.root,
            bg=card,
            padx=16,
            pady=12,
            highlightbackground=card_border,
            highlightthickness=1,
        )
        form.pack(fill="x", padx=18)

        self.url_var = tk.StringVar(value=cfg["url"])
        self.key_var = tk.StringVar(value=cfg["agent_key"])
        self.company_var = tk.StringVar(value=cfg["company_id"])
        self.autostart_var = tk.BooleanVar(value=bool(cfg.get("auto_start", False)))

        self._add_field(form, "Server URL:", self.url_var, 0)
        self._add_field(form, "Agent Key:", self.key_var, 1, show="*")
        self._add_field(form, "Company ID (blank = all):", self.company_var, 2)

        opts = tk.Frame(form, bg=card)
        opts.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        tk.Checkbutton(
            opts,
            text="Auto-start capture when app opens",
            variable=self.autostart_var,
            bg=card,
            fg=fg,
            selectcolor="#141e33",
            activebackground=card,
            activeforeground=fg,
            font=("Segoe UI", 9),
        ).pack(side="left")

        # --- Action Controls ---
        controls = tk.Frame(self.root, bg=bg, padx=18, pady=12)
        controls.pack(fill="x")

        self.start_btn = tk.Button(
            controls,
            text="▶ Start Agent",
            command=self._start_agent,
            bg="#2563eb",
            fg="#ffffff",
            activebackground="#1d4ed8",
            activeforeground="#ffffff",
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            padx=18,
            pady=8,
            cursor="hand2",
        )
        self.start_btn.pack(side="left")

        self.stop_btn = tk.Button(
            controls,
            text="■ Stop",
            command=self._stop_agent,
            bg="#1e293b",
            fg="#fca5a5",
            activebackground="#334155",
            activeforeground="#fca5a5",
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            padx=16,
            pady=8,
            state="disabled",
            cursor="hand2",
        )
        self.stop_btn.pack(side="left", padx=(8, 0))

        tk.Button(
            controls,
            text="⚙ Enable Auto-Start on Boot",
            command=self._register_startup,
            bg="#141e33",
            fg="#93c5fd",
            activebackground="#1e2d4a",
            activeforeground="#ffffff",
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=12,
            pady=8,
            cursor="hand2",
        ).pack(side="right")

        # --- Live Activity Log ---
        log_frame = tk.Frame(self.root, bg=bg, padx=18)
        log_frame.pack(fill="both", expand=True, pady=(0, 16))
        tk.Label(
            log_frame,
            text="Live Activity Log",
            font=("Segoe UI", 9, "bold"),
            fg=muted,
            bg=bg,
        ).pack(anchor="w", pady=(0, 4))

        self.log_box = scrolledtext.ScrolledText(
            log_frame,
            bg="#03060c",
            fg="#cbd5e1",
            font=("Consolas", 9),
            relief="flat",
            borderwidth=1,
            highlightbackground=card_border,
            highlightthickness=1,
            state="disabled",
        )
        self.log_box.pack(fill="both", expand=True)

    def _add_field(
        self,
        parent: tk.Frame,
        label: str,
        var: tk.StringVar,
        row: int,
        show: str = "",
    ) -> None:
        tk.Label(
            parent,
            text=label,
            font=("Segoe UI", 9, "bold"),
            fg="#94a3b8",
            bg="#0e1525",
            width=22,
            anchor="w",
        ).grid(row=row, column=0, pady=4, sticky="w")
        entry = tk.Entry(
            parent,
            textvariable=var,
            bg="#141e33",
            fg="#f1f5f9",
            insertbackground="#f1f5f9",
            relief="flat",
            font=("Consolas", 9),
            show=show,
        )
        entry.grid(row=row, column=1, pady=4, sticky="ew", ipady=4)
        parent.columnconfigure(1, weight=1)

    def _register_startup(self) -> None:
        target = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else Path(__file__).resolve()
        try:
            _install_windows_startup(target)
            messagebox.showinfo(
                "Startup Enabled",
                f"Added startup launcher for:\n{target.name}\n\nIt will launch automatically when Windows starts.",
            )
        except Exception as exc:
            messagebox.showerror("Startup Error", str(exc))

    def _log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self._log_queue.put(f"[{stamp}] {msg}\n")

    def _poll_logs(self) -> None:
        while not self._log_queue.empty():
            line = self._log_queue.get_nowait()
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.root.after(200, self._poll_logs)

    def _start_agent(self) -> None:
        if self._worker_thread and self._worker_thread.is_alive():
            return
        base_url = self.url_var.get().strip().rstrip("/")
        agent_key = self.key_var.get().strip()
        company_id = self.company_var.get().strip()

        if not base_url or not agent_key:
            self._log("ERROR: Server URL and Agent Key are required.")
            return

        save_config(base_url, agent_key, company_id, self.autostart_var.get())
        self._stop_event.clear()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_lbl.configure(text="● RUNNING", fg="#10b981")

        self._worker_thread = threading.Thread(
            target=self._run_loop,
            args=(base_url, agent_key, company_id),
            daemon=True,
        )
        self._worker_thread.start()

    def _stop_agent(self) -> None:
        self._stop_event.set()
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.status_lbl.configure(text="● STOPPED", fg="#94a3b8")
        self._log("Agent stopped.")

    def _run_loop(self, base_url: str, agent_key: str, company_filter: str) -> None:
        self._log(f"Connecting to {base_url} ...")
        cameras: List[Dict[str, Any]] = []
        last_sync = 0.0
        last_capture_epoch: Dict[int, float] = {}
        last_capture_iso: Dict[int, str] = {}
        last_heartbeat_epoch: Dict[int, float] = {}

        while not self._stop_event.is_set():
            now = time.time()
            if now - last_sync >= 15:
                try:
                    cameras = fetch_cameras(base_url, agent_key, company_filter)
                    last_sync = now
                    self.root.after(0, lambda c=len(cameras): self.cam_count_lbl.configure(text=f"Cameras: {c}"))
                    self._log(f"Synced {len(cameras)} camera(s) from dashboard.")
                except Exception as exc:
                    last_sync = now
                    self._log(f"Sync error: {exc}")

            for cam in cameras:
                if self._stop_event.is_set():
                    break
                cam_db_id = int(cam["id"])
                company_id = cam["company_id"]
                camera_id = cam["camera_id"]
                interval = max(5, int(cam.get("capture_interval_seconds", 60)))

                if not cam.get("is_active", True) or not cam.get("capture_enabled", True):
                    if now - last_heartbeat_epoch.get(cam_db_id, 0.0) >= 30:
                        send_heartbeat(base_url, agent_key, cam_db_id, "paused")
                        last_heartbeat_epoch[cam_db_id] = now
                    continue

                prev = last_capture_epoch.get(cam_db_id, 0.0)
                elapsed = now - prev
                if elapsed >= interval:
                    captured_dt = datetime.now(timezone.utc)
                    captured_at = captured_dt.strftime("%Y%m%d_%H%M%S")
                    try:
                        jpeg_bytes = grab_frame_bytes(cam["stream_url"])
                        res = upload_frame(base_url, company_id, camera_id, captured_at, jpeg_bytes)
                        last_capture_epoch[cam_db_id] = time.time()
                        last_capture_iso[cam_db_id] = captured_dt.isoformat()
                        last_heartbeat_epoch[cam_db_id] = time.time()
                        self._log(
                            f"CAPTURED {company_id}/{camera_id} -> "
                            f"Score {round(float(res.get('cleanliness_score') or 0) / 10.0, 1):.1f}/10 ({res.get('status')})"
                        )
                        send_heartbeat(
                            base_url,
                            agent_key,
                            cam_db_id,
                            status="online",
                            last_capture_at=last_capture_iso[cam_db_id],
                            next_capture_in=interval,
                        )
                    except Exception as exc:
                        last_capture_epoch[cam_db_id] = time.time()
                        last_heartbeat_epoch[cam_db_id] = time.time()
                        self._log(f"ERROR {company_id}/{camera_id}: {exc}")
                        send_heartbeat(
                            base_url,
                            agent_key,
                            cam_db_id,
                            status="offline",
                            last_error=str(exc),
                            last_capture_at=last_capture_iso.get(cam_db_id),
                        )
                elif now - last_heartbeat_epoch.get(cam_db_id, 0.0) >= 20:
                    remaining = max(0, int(round(interval - elapsed)))
                    send_heartbeat(
                        base_url,
                        agent_key,
                        cam_db_id,
                        status="online",
                        last_capture_at=last_capture_iso.get(cam_db_id),
                        next_capture_in=remaining,
                    )
                    last_heartbeat_epoch[cam_db_id] = now

            self._stop_event.wait(1.0)

    def _on_close(self) -> None:
        self._stop_event.set()
        self.root.destroy()
