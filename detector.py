"""
detector.py - the "eyes" of Smart Campus Live.

For every place (zone) in settings.json this file runs two helpers in the background:
  1. CameraReader - keeps grabbing pictures from the camera and remembers only the newest one,
                    so the video never lags behind (important for phone cameras later).
  2. Zone         - takes the newest picture, asks YOLO to find people, ignores people that are
                    too small (far-away posters), blurs everyone for privacy, counts them, and
                    keeps a ready-to-show picture plus the numbers for the website.
"""

import ipaddress
import os
import socket
import statistics
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")      # Hide OpenCV's technical warnings (we print our own)
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")   # Hide FFmpeg's technical network messages
import cv2                      # OpenCV: camera, drawing, picture compression
import numpy as np              # Number grids: a picture is a grid of numbers
import torch                    # Only used to check for the graphics card
from ultralytics import YOLO    # The ready-trained people detector

PERSON_CLASS = 0                # In YOLO's list of object types, 0 means "person"

# Hide OpenCV's long technical warnings; we print our own short messages instead.
cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)


MAX_BLUR_BLOCKS_X = 8
MAX_BLUR_BLOCKS_Y = 10


def pixelate_region(picture, x1, y1, x2, y2):
    """Applies heavy adaptive mosaic blur (capped grid size so high-res feeds stay unrecognizable)."""
    box_w, box_h = x2 - x1, y2 - y1
    if box_w <= 0 or box_h <= 0:
        return
    blocks_w = max(1, min(MAX_BLUR_BLOCKS_X, box_w // 16))
    blocks_h = max(1, min(MAX_BLUR_BLOCKS_Y, box_h // 16))
    area = picture[y1:y2, x1:x2]
    small = cv2.resize(area, (blocks_w, blocks_h), interpolation=cv2.INTER_AREA)
    picture[y1:y2, x1:x2] = cv2.resize(small, (box_w, box_h), interpolation=cv2.INTER_NEAREST)


def make_message_picture(text_line_1, text_line_2=""):
    """Makes a plain dark picture with a message, shown when a camera is not working."""
    picture = np.full((360, 640, 3), 35, dtype=np.uint8)
    cv2.putText(picture, text_line_1, (40, 170), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (200, 200, 200), 2)
    if text_line_2:
        cv2.putText(picture, text_line_2, (40, 220), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (150, 150, 150), 2)
    ok, buffer = cv2.imencode(".jpg", picture)
    return buffer.tobytes()


def render_ghost_frame(width, height, people):
    """Draws only green silhouettes on a dark grid so zero real camera pixels are shown."""
    canvas = np.full((height, width, 3), (24, 24, 22), dtype=np.uint8)
    for x in range(0, width, 48):
        cv2.line(canvas, (x, 0), (x, height), (38, 38, 34), 1)
    for y in range(0, height, 48):
        cv2.line(canvas, (0, y), (width, y), (38, 38, 34), 1)
    for x1, y1, x2, y2 in people:
        w, h = x2 - x1, y2 - y1
        cx = (x1 + x2) // 2
        head_r = max(6, min(w // 4, h // 7))
        head_y = y1 + head_r + max(4, h // 16)
        cv2.circle(canvas, (cx, head_y), head_r, (90, 220, 120), -1)
        body_top = head_y + head_r + 4
        if body_top < y2 - 4:
            cv2.rectangle(canvas, (x1 + max(2, w // 6), body_top), (x2 - max(2, w // 6), y2 - 2), (65, 165, 92), -1)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), (90, 220, 120), 2)
    cv2.putText(canvas, "GHOST VIEW - 0 HUMAN PIXELS", (14, max(24, height - 14)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.52, (140, 145, 135), 1, cv2.LINE_AA)
    return canvas


COMMON_PORTS = {80, 443, 554, 8000, 8001}       # never searched for: routers, printers, this app itself


def _local_networks():
    """This laptop's private IPv4 networks right now (Wi-Fi, hotspot, LAN) as /24 blocks, with its own address
    in each. Asks Windows only: the UDP "connect" sends no data, it just picks the active adapter."""
    addresses = []
    for target in (("8.8.8.8", 80), ("10.255.255.254", 1), ("192.168.0.1", 1)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(target)
                addresses.append(s.getsockname()[0])
        except OSError:
            pass
    try:
        addresses += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    networks = {}
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if ip.is_private and not ip.is_loopback and not ip.is_link_local:
            networks.setdefault(ipaddress.ip_network(f"{address}/24", strict=False), ip)
    return list(networks.items())[:4]


def find_phone_camera(port, skip=(), timeout=0.4):
    """Looks for a phone camera app (e.g. DroidCam on port 4747) on this laptop's own Wi-Fi / hotspot.
    It only tries to open a connection to that one port on each local address (no data is sent, nothing leaves
    the local network). Returns the first address that answers, or None. Takes about 1-2 seconds."""
    candidates = [str(host) for network, me in _local_networks() for host in network.hosts()
                  if host != me and str(host) not in skip]

    def answers(host):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return host
        except OSError:
            return None

    if not candidates:
        return None
    with ThreadPoolExecutor(max_workers=64) as pool:
        return next((host for host in pool.map(answers, candidates) if host), None)


class CameraReader(threading.Thread):
    """Keeps reading pictures from one camera (or phone, or video file) and stores only the newest."""

    claimed = set()                     # phone addresses a camera is streaming from right now
    claimed_lock = threading.Lock()

    def __init__(self, source, name):
        super().__init__(daemon=True)
        self.name = name
        self.source = source            # 0 = laptop camera, "http://..." = phone, "file.mp4" = video
        self.is_video_file = isinstance(source, str) and not source.lower().startswith(("http://", "https://", "rtsp://"))
        self.lock = threading.Lock()
        self.frame = None
        self.frame_number = 0
        self.online = False
        self.running = True

    def phone_reachable(self, timeout=1.5):
        """True if something answers at the phone camera's address (IP and port). Nothing is sent."""
        try:
            parts = urlsplit(self.source)
            port = parts.port or (443 if parts.scheme == "https" else 554 if parts.scheme == "rtsp" else 80)
            with socket.create_connection((parts.hostname, port), timeout=timeout):
                return True
        except (OSError, ValueError, TypeError):
            return False

    def _phone_host(self):
        try:
            return urlsplit(self.source).hostname if isinstance(self.source, str) else None
        except ValueError:
            return None

    def find_moved_phone(self):
        """The phone isn't at its saved address (a judge's hotspot, another Wi-Fi: the phone gets a new one).
        Look for the same camera app (same port, e.g. DroidCam's 4747) on this laptop's network and use it.
        settings.json is not changed. Returns True if the phone was found."""
        try:
            parts = urlsplit(self.source)
            port = parts.port
        except (ValueError, TypeError):
            return False
        if parts.scheme != "http" or not port or port in COMMON_PORTS:
            return False                                            # only a camera app's own port, never 80 (routers)
        with CameraReader.claimed_lock:
            skip = set(CameraReader.claimed)                        # never take a phone another place is using
        host = find_phone_camera(port, skip=skip)
        if not host or host == parts.hostname:
            return False
        login = parts.netloc.rpartition("@")[0]
        self.source = parts._replace(netloc=(login + "@" if login else "") + f"{host}:{port}").geturl()
        print(f"[{self.name}] Phone camera found at its new address {host} (new Wi-Fi or hotspot); "
              f"settings.json still says {parts.hostname}.")
        return True

    def open_camera(self):
        if isinstance(self.source, int):
            camera = cv2.VideoCapture(self.source, cv2.CAP_DSHOW)   # Faster way to open webcams on Windows
            if not camera.isOpened():
                camera = cv2.VideoCapture(self.source)              # Normal way, if the fast way fails
            return camera
        if self.is_video_file:
            return cv2.VideoCapture(self.source)
        # Phone cameras: first a 1.5-second "is the phone there at all?" check. If not, skip the real open:
        # it would block for 5 seconds and print FFmpeg warnings that look like errors in the terminal.
        # Not there: on a new Wi-Fi or hotspot the phone gets a new address, so look for it on this network.
        if not self.phone_reachable() and not self.find_moved_phone():
            return cv2.VideoCapture()                               # an empty (closed) camera = "not found"
        # Give up after 5 seconds if the phone answers but sends no video, then retry
        return cv2.VideoCapture(self.source, cv2.CAP_FFMPEG,
                                [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])

    def run(self):
        warned = False
        wait = 5                                                    # Seconds between reconnect tries (grows to 30)
        while self.running:
            camera = self.open_camera()
            if not camera.isOpened():
                self.online = False
                camera.release()
                if not warned:
                    print(f"[{self.name}] Camera not found - will keep trying in the background...")
                    warned = True
                time.sleep(wait)                                    # Wait, then try to reconnect
                wait = min(wait * 2, 30)                            # Try less often while it stays offline
                continue
            wait = 5
            if warned or not self.is_video_file:
                print(f"[{self.name}] Camera connected.")
            warned = False
            host = self._phone_host()
            if host:
                with CameraReader.claimed_lock:
                    CameraReader.claimed.add(host)

            video_speed = camera.get(cv2.CAP_PROP_FPS) or 25
            while self.running:
                ok, frame = camera.read()
                if not ok:
                    break                                           # Camera lost (or video ended)
                with self.lock:
                    self.frame = frame
                    self.frame_number += 1
                self.online = True
                if self.is_video_file:
                    time.sleep(1 / video_speed)                     # Play video files at normal speed

            self.online = False
            camera.release()
            if host:
                with CameraReader.claimed_lock:
                    CameraReader.claimed.discard(host)
            if self.running and not self.is_video_file:
                print(f"[{self.name}] Camera lost - reconnecting...")
                time.sleep(2)                                       # Videos restart at once (loop)

    def newest(self):
        with self.lock:
            return self.frame_number, self.frame

    def stop(self):
        self.running = False


class Zone(threading.Thread):
    """One place on campus (library, canteen...): finds and counts the people in its camera."""

    def __init__(self, zone_settings, app_settings):
        super().__init__(daemon=True)
        self.id = zone_settings["id"]
        self.name = zone_settings["name"]
        self.capacity = max(1, int(zone_settings.get("capacity", 20)))
        self.spot_mode = bool(zone_settings.get("spot_mode", False))
        self.min_height = float(zone_settings.get("min_person_height", 0.05))
        self.app_settings = app_settings
        self.confidence = float(app_settings.get("confidence", 0.50))
        self.blur_people = bool(app_settings.get("blur_people", True))
        self.model_file = app_settings.get("model", "yolo26n.pt")

        self.camera = CameraReader(zone_settings["source"], self.name)
        self.lock = threading.Lock()
        self.count = 0
        self.state_since = time.time()
        self.recent_counts = deque(maxlen=15)                       # Last ~1 second of counts, for steady numbers
        self.fps = 0.0
        self.offline_picture = make_message_picture("Camera offline", f"{self.name}: reconnecting...")
        starting_picture = make_message_picture("Starting camera...", self.name)
        self._cached_blur_jpeg = starting_picture
        self._cached_ghost_jpeg = starting_picture
        self.running = True

    def run(self):
        self.camera.start()
        model = YOLO(self.model_file)                               # Each zone gets its own copy (safe with threads)
        device = 0 if torch.cuda.is_available() else "cpu"           # Graphics card if present
        last_frame_number = -1
        last_time = time.time()

        while self.running:
            frame_number, frame = self.camera.newest()
            if not self.camera.online or frame is None:
                with self.lock:
                    self._cached_blur_jpeg = self.offline_picture
                    self._cached_ghost_jpeg = self.offline_picture
                    self.count = 0
                time.sleep(0.5)
                continue
            if frame_number == last_frame_number:
                time.sleep(0.005)                                   # No new picture yet
                continue
            last_frame_number = frame_number

            # 1. Find people
            result = model.predict(frame, classes=[PERSON_CLASS], conf=self.confidence,
                                   device=device, verbose=False)[0]

            # 2. Keep only people tall enough (ignores tiny far-away posters/photos)
            height, width = frame.shape[:2]
            people = []
            for x1, y1, x2, y2 in result.boxes.xyxy.cpu().numpy().astype(int):
                x1, y1 = max(0, x1), max(0, y1)
                x2, y2 = min(width, x2), min(height, y2)
                if x2 > x1 and y2 > y1 and (y2 - y1) / height >= self.min_height:
                    people.append((x1, y1, x2, y2))

            # 3. Pre-encode JPEGs ONCE per processed frame so get_jpeg() never re-encodes per client.
            ghost_frame = render_ghost_frame(width, height, people)
            ok_ghost, ghost_buffer = cv2.imencode(".jpg", ghost_frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            ghost_bytes = ghost_buffer.tobytes() if ok_ghost else None
            if self.app_settings.get("ghost_view", False):
                blur_bytes = ghost_bytes
            else:
                picture = frame.copy()
                for x1, y1, x2, y2 in people:
                    if self.blur_people:
                        pixelate_region(picture, x1, y1, x2, y2)
                    cv2.rectangle(picture, (x1, y1), (x2, y2), (90, 220, 120), 2)
                ok_blur, blur_buffer = cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, 80])
                blur_bytes = blur_buffer.tobytes() if ok_blur else None

            # 5. Work out the speed (pictures checked per second), smoothed so it doesn't jump around
            now = time.time()
            speed = 1 / max(now - last_time, 1e-6)
            last_time = now

            # 6. Steady counting: use the typical count of the last ~1 second, so a brief mistake
            #    (a knee, a hand, a shadow for a split second) doesn't make the number jump
            self.recent_counts.append(len(people))
            steady_count = int(round(statistics.median(self.recent_counts)))

            with self.lock:
                if (self.count > 0) != (steady_count > 0):
                    self.state_since = now
                self.count = steady_count
                self.fps = speed if self.fps == 0 else 0.9 * self.fps + 0.1 * speed
                if blur_bytes is not None:
                    self._cached_blur_jpeg = blur_bytes
                if ghost_bytes is not None:
                    self._cached_ghost_jpeg = ghost_bytes

    def get_jpeg(self, ghost_only=False):
        with self.lock:
            if ghost_only or self.app_settings.get("ghost_view", False):
                return self._cached_ghost_jpeg
            return self._cached_blur_jpeg

    def status(self):
        """The numbers the website shows for this place."""
        with self.lock:
            count, fps, since = self.count, self.fps, self.state_since
        online = self.camera.online
        percent = round(100 * count / self.capacity)
        if not online:
            level = "offline"
        elif self.spot_mode:
            level = "high" if count > 0 else "low"
        elif percent < 40:
            level = "low"
        elif percent < 75:
            level = "medium"
        else:
            level = "high"
        return {
            "id": self.id,
            "name": self.name,
            "count": count,
            "capacity": self.capacity,
            "percent": percent,
            "level": level,
            "online": online,
            "fps": round(fps),
            "spot_mode": self.spot_mode,
            "spot_minutes": max(0, int((time.time() - since) // 60)),
        }

    def stop(self):
        self.running = False
        self.camera.stop()
