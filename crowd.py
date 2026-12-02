# crowd.py - Smart Campus Live: Step 1 (people counter)
# Opens your laptop camera, finds people using YOLO26 and shows the live count.
# To quit: click on the video window, then press Q or Esc - or just click the window's X button.

import time

import cv2                      # OpenCV: opens the camera, draws text, shows the window
import torch                    # PyTorch: the AI maths engine (used here only to report GPU or CPU)
from ultralytics import YOLO    # YOLO: the ready-trained people detector

# ---------------- Settings you can change ----------------
CAMERA_NUMBER = 0      # 0 = laptop's built-in camera. Try 1 if you have a second camera.
CONFIDENCE = 0.40      # Only count a person if the AI is at least 40% sure.
PERSON_CLASS = 0       # In YOLO's list of 80 object types, number 0 means "person".
WINDOW_NAME = "Smart Campus Live - Crowd Monitor"
# ----------------------------------------------------------

# Load the small, fast YOLO26 model. The first time, it downloads the file (about 5 MB) automatically.
model = YOLO("yolo26n.pt")

# Use the graphics card if it's available, otherwise the processor.
device = 0 if torch.cuda.is_available() else "cpu"
device_name = torch.cuda.get_device_name(0) if device == 0 else "CPU"
print(f"Running AI on: {device_name}")

# Open the camera. On Windows, DirectShow opens most webcams faster; if that fails, try the default way.
camera = cv2.VideoCapture(CAMERA_NUMBER, cv2.CAP_DSHOW)
if not camera.isOpened():
    camera = cv2.VideoCapture(CAMERA_NUMBER)
if not camera.isOpened():
    raise SystemExit("Could not open the camera. Close other apps using it (Zoom, Teams, Camera app) and try again.")

print("Camera opened. To quit: click the video window and press Q or Esc, or click its X button.")
last_time = time.time()

while True:
    ok, frame = camera.read()          # Grab one picture (frame) from the camera
    if not ok:
        print("Could not read from the camera.")
        break

    # Ask YOLO to find only people in this picture.
    results = model(frame, classes=[PERSON_CLASS], conf=CONFIDENCE, device=device, verbose=False)
    result = results[0]
    people_count = len(result.boxes)   # One box = one person

    # Draw the boxes around each person.
    picture = result.plot()

    # Work out frames per second (how many pictures we check each second).
    now = time.time()
    fps = 1 / max(now - last_time, 1e-6)
    last_time = now

    # Write the people count and speed on the picture.
    cv2.rectangle(picture, (10, 10), (330, 95), (0, 0, 0), -1)
    cv2.putText(picture, f"People: {people_count}", (20, 50),
                cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 0), 3)
    cv2.putText(picture, f"{fps:.0f} FPS on {'GPU' if device == 0 else 'CPU'}", (20, 82),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

    cv2.imshow(WINDOW_NAME, picture)

    # Quit when Q or Esc is pressed (the video window must be selected).
    key = cv2.waitKey(1) & 0xFF
    if key in (ord("q"), ord("Q"), 27):
        break

    # Also quit when the window's X button is clicked.
    if cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1:
        break

camera.release()
cv2.destroyAllWindows()
print("Closed.")
