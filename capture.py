import os
import time
import requests
from requests.auth import HTTPDigestAuth
from datetime import datetime

# --- SETTINGS ---
DVR_IP = "10.15.15.250"
USERNAME = "admin"
PASSWORD = "admin123"          # Apna DVR password yahan daalo
CHANNELS = ["101", "201"]           # Camera 1 aur Camera 2
INTERVAL_SECONDS = 60               # Har 60 second (1 min) mein photo lega
SAVE_FOLDER = "captured_images"

# Optional: Jab SaafAI backend par bhejna ho toh URL daalna
SAAFAI_API_URL = "http://127.0.0.1:8000/api/v1/frames/analyze"

os.makedirs(SAVE_FOLDER, exist_ok=True)

def capture_image(channel):
    url = f"http://{DVR_IP}/ISAPI/Streaming/channels/{channel}/picture"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = os.path.join(SAVE_FOLDER, f"cam_{channel}_{timestamp}.jpg")

    try:
        res = requests.get(url, auth=HTTPDigestAuth(USERNAME, PASSWORD), timeout=10)
        if res.status_code == 200:
            with open(filename, "wb") as f:
                f.write(res.content)
            print(f"[SAVED] {filename}")

            # Agar SaafAI backend URL set hai toh wahan bhi bhej dega
            if SAAFAI_API_URL:
                with open(filename, "rb") as img:
                    r = requests.post(
                        SAAFAI_API_URL,
                        data={"camera_id": f"cam_{channel}", "captured_at": timestamp},
                        files={"image": (os.path.basename(filename), img, "image/jpeg")},
                        timeout=20
                    )
                    print(f"[UPLOADED] {filename} -> HTTP {r.status_code}")
        else:
            print(f"[ERROR] Channel {channel} -> HTTP {res.status_code}")
    except Exception as e:
        print(f"[FAILED] Channel {channel}: {e}")

print("CCTV Image Capture Started... (Rokne ke liye Ctrl+C dabao)")
while True:
    for ch in CHANNELS:
        capture_image(ch)
    time.sleep(INTERVAL_SECONDS)