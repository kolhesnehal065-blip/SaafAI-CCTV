"""SaafAI On-Site CCTV Agent — Windows GUI Launcher.

Double-click SaafAI-Agent.exe, enter your Server URL / Agent Key (saved locally
in agent_config.json), and click Start to sync cameras and stream screenshots
to Cloudinary & Gemini Vision.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import scrolledtext
from typing import Any, Dict, List

from capture import fetch_cameras, grab_frame_bytes, send_heartbeat, upload_frame


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


CONFIG_PATH = _app_dir() / "agent_config.json"


def _load_saved_config() -> Dict[str, str]:
    defaults = {
        "url": os.getenv("SAAFAI_URL", "https://saafai-cctv.onrender.com"),
        "agent_key": os.getenv("SAAFAI_AGENT_KEY", ""),
        "company_id": os.getenv("SAAFAI_COMPANY_ID", ""),
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for k in defaults:
                if saved.get(k):
                    defaults[k] = str(saved[k])
        except Exception:
            pass
    return defaults


def _save_config(url: str, agent_key: str, company_id: str) -> None:
    try:
        CONFIG_PATH.write_text(
            json.dumps(
                {"url": url, "agent_key": agent_key, "company_id": company_id},
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


class SaafAIAgentApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("SaafAI CCTV — On-Site Agent")
        self.root.geometry("640x500")
        self.root.configure(bg="#070b14")
        self.root.resizable(True, True)

        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._log_queue: queue.Queue[str] = queue.Queue()

        cfg = _load_saved_config()
        self._build_ui(cfg)
        self._poll_logs()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self, cfg: Dict[str, str]) -> None:
        bg = "#070b14"
        card = "#0e1525"
        fg = "#f1f5f9"
        muted = "#94a3b8"

        header = tk.Frame(self.root, bg=bg, padx=18, pady=14)
        header.pack(fill="x")
        tk.Label(
            header,
            text="SaafAI CCTV — On-Site Station Agent",
            font=("Segoe UI", 14, "bold"),
            fg=fg,
            bg=bg,
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Syncs cameras from the web dashboard & uploads frames to Cloudinary.",
            font=("Segoe UI", 9),
            fg=muted,
            bg=bg,
        ).pack(anchor="w")

        form = tk.Frame(self.root, bg=card, padx=16, pady=14, highlightbackground="#1e2d4a", highlightthickness=1)
        form.pack(fill="x", padx=18)

        self.url_var = tk.StringVar(value=cfg["url"])
        self.key_var = tk.StringVar(value=cfg["agent_key"])
        self.company_var = tk.StringVar(value=cfg["company_id"])

        self._add_field(form, "Server URL:", self.url_var, 0)
        self._add_field(form, "Agent Key:", self.key_var, 1, show="*")
        self._add_field(form, "Company ID (optional):", self.company_var, 2)

        controls = tk.Frame(self.root, bg=bg, padx=18, pady=12)
        controls.pack(fill="x")

        self.start_btn = tk.Button(
            controls,
            text="▶ Start Agent",
            command=self._start_agent,
            bg="#0284c7",
            fg="#ffffff",
            activebackground="#0369a1",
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
        self.stop_btn.pack(side="left", padx=(10, 0))

        self.status_lbl = tk.Label(
            controls,
            text="● STOPPED",
            font=("Consolas", 10, "bold"),
            fg="#94a3b8",
            bg=bg,
        )
        self.status_lbl.pack(side="right")

        log_frame = tk.Frame(self.root, bg=bg, padx=18, pady=4)
        log_frame.pack(fill="both", expand=True, pady=(0, 14))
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
            width=20,
            anchor="w",
        ).grid(row=row, column=0, pady=5, sticky="w")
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
        entry.grid(row=row, column=1, pady=5, sticky="ew")
        parent.columnconfigure(1, weight=1)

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
        base_url = self.url_var.get().strip().rstrip("/")
        agent_key = self.key_var.get().strip()
        company_id = self.company_var.get().strip()

        if not base_url or not agent_key:
            self._log("ERROR: Server URL and Agent Key are required.")
            return

        _save_config(base_url, agent_key, company_id)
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
        self._log("Agent stopped by user.")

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
                            f"Score {res.get('cleanliness_score')}/100 ({res.get('status')})"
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


def main() -> None:
    root = tk.Tk()
    SaafAIAgentApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

