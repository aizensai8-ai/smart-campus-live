# Smart Campus Live — Know before you go

A live crowd monitor plus an AI help desk that runs on one laptop.

Cameras (the laptop webcam and any old phone) count how many people are in each place,
like the library or the fee office. A web dashboard shows how crowded each place is **right now**
and how busy it **usually** is at this hour. Anyone can ask questions by typing or by voice
("Is the fee office busy?") and the assistant answers using the live camera counts and the college's own documents.
The same app becomes a hospital help desk (OPD, pharmacy, registration) by switching one settings file.

## See it in action

[![Watch the 2-minute demo](media/demo_thumbnail.jpg)](media/demo.mp4)

**[Watch the 2-minute demo video](media/demo.mp4)** (click "View raw" or the download button on the next page if
it doesn't play there). Recorded early on 4 Dec 2026, before the second camera moved from the Canteen to the
Fee Office. The accuracy run shown in the video scored 1/5 made-up answers; after the fixes listed below,
every later run scores 0/5.

| Dashboard | Bella answers with the exact page |
|---|---|
| ![Dashboard: live crowd levels on a campus map](media/dashboard.jpg) | ![Ask Bella: 85% attendance rule with VTU regulations page citations](media/ask_bella_citation.jpg) |
| **Cameras in Ghost view: outlines only, no real pixels** | **Find a room: campus map with live crowd** |
| ![Library and canteen cameras in Ghost view](media/ghost_view_cameras.jpg) | ![Find a room: campus map](media/find_a_room_map.jpg) |
| **Accuracy test on the Admin page** | **On a phone, opened from the QR code** |
| ![Accuracy test: 15/15 correct, 15/15 correct page, 0/5 made up, 5/5 safe refusals](media/accuracy_test.jpg) | ![Phone view of the dashboard](media/phone_view.jpg) |

## Built before the hackathon vs built during Quantum Quest 2.0

Team **Closed loop** (Team ID 35), Domain 02, **PS 04: College Information Assistant using RAG**.
The Git tag [`before-hackathon`](../../tree/before-hackathon) marks the exact state of the code before the
hackathon started (commit `ecf12c6`, 2 Dec 2026). Every commit after it was made during Quantum Quest 2.0.
See it yourself: `git log before-hackathon..main --oneline`

**Built before the hackathon (up to tag `before-hackathon`)**
- Live head-counts with YOLO, blurred / ghost-outline video, count history, busy/quiet levels
- Dashboard + phone QR, Smart Wait chime, Plan My Visit, staff notices, optional ESP32 buzzer
- Assistant "Bella": local Ollama model (Privacy mode) or Gemini (Online mode), voice in (Whisper) and out (Kokoro)
- Answers came from a single plain-text info file, with no page citations
- Security guard (`security.py`)

**Built during Quantum Quest 2.0 (after the tag)**
- PS 04 document assistant (`rag.py`): answers only from uploaded college documents, page-by-page search
  (local meaning search + word search), document + page citations, "I could not find this" instead of guessing,
  number check against the source, unanswered-question log
- Laptop-only `/admin` page to upload/remove documents
- Real CBIT documents (NAAC SSR, IIQA, Mandatory Disclosures, VTU 2022 regulations, CBIT web pages)
- Staff-notice and live-camera citations; stricter refusals for topics in no document
- New interface: live campus map, departure-board animations, privacy story (all offline, no outside requests)
- Accuracy scoreboard: `eval/questions.json` (20 questions: 15 answerable with expected answer, document and page,
  5 out-of-scope) and a **Run evaluation** button on `/admin` that scores correct answers, correct citations,
  made-up answers and safe refusals. First run (local AI, Privacy mode): 13/15 answers, 13/15 citations,
  0/5 made up, 5/5 refused safely. After fixing the two causes (who-questions, number-check quote): 15/15 answers,
  15/15 citations, 0/5 made up, 5/5 refused (two runs). Also from the command line: `python evaluate.py`
- Cited-passage page (`/cite`): tapping a citation opens that page's text with the exact sentences the answer
  used highlighted, plus the original PDF at that page on big screens
- Thumbs up / down under each answer, totals on `/admin`. Counts only (split into answered and
  "could not find" replies): no question text, no IP address, no device id is stored
- Office insights on `/admin`: the questions the assistant could not answer, grouped by topic with counts,
  and the document the office should publish next to answer the most of them (keyword rules, no AI, offline)
- Kannada (Online mode only): a typed Kannada question is translated to English by Gemini (question text only),
  searched in the English documents, and answered in Kannada with the same citations and checks. In Privacy
  mode it says Kannada needs Online mode instead of guessing. (Online mode is switched off for the final round,
  see "Final round" below.)
- **Latest facts** (`latest_facts.py`): staff type a short fact on `/admin` ("The principal is ...") and Bella
  answers from it at once, word for word, ahead of older documents, with an "updated <date>" citation
- **Office answers**: when Bella can't answer, she says the question was passed to the office; staff type the
  answer on `/admin` (no document needed) and Bella answers it from the next question on, also when reworded
- **Two voices**: Rabbit (Kokoro, on the laptop) or Turbo (the browser's own voice), one switch, remembered
  per device, with a clear message and a one-tap swap if a voice fails
- **Staff logins and areas** (`staff.py`): the Admin creates staff accounts and gives each person areas
  ("Bus routes", "CSE department"); a Bus Incharge can change only bus items, a HOD only their department.
  Passwords are stored only as salted PBKDF2 hashes; 5 wrong tries lock the name for 5 minutes
- **Today's notice vs a saved fact**: a today-only notice about the same thing as a saved fact is read out with
  it ("Today's notice: ... Normally: ..."), so the small AI can't mix the two times
- **Phones on any network** (`public_link.py`): one switch in the laptop's Phone QR window opens a free
  Cloudflare link, so phones at home, on mobile data or on a friend's hotspot see live counts and can use
  "Notify me when quiet (<30%)", without joining the laptop's hotspot. Count only: no video, no Admin.

## Final round setup

- `settings.json` has two switches: `"online_mode": false` (Gemini and the Online switch are off; everything runs
  on the laptop, nothing is sent out) and `"live_crowd": true` (cameras and head-counts on).
- Accuracy on the built-in test (`/admin` → Run evaluation, local AI): **15/15 correct answers, 15/15 correct
  citations, 0/5 made up, 5/5 refused safely**. Our extra question sets: hard 27/27, loosely worded 20/20,
  never-seen 15/15, one-word 21/21.

## What it does

- **Live head-counts** per place using a YOLO person detector.
- **Busy / quiet levels** and a "usually quietest / busiest" hint from saved count history.
- **Ask the help desk** by text or voice; it answers from the live counts and the college's documents.
- **College document assistant (RAG)**: the assistant answers **only** from documents the college uploads
  (PDF, TXT or MD), shows the **document name and page** for every answer, and says
  "I could not find this in the college documents" instead of guessing. Numbers and times in an answer are
  checked against the document; if the AI made one up, the exact sentence from the document is shown instead.
- **Admin page** at `/admin` (laptop only, staff log in): upload or remove documents, add latest facts, answer
  the questions the assistant could not answer, manage staff accounts and who may change what.
- **Plan my visit**: give a list of places and it suggests an order with estimated waits.
- **Smart Wait**: get a chime when a place you are waiting for becomes quiet.
- **Phone QR code** so visitors on the same Wi-Fi can open the dashboard on their phones.
- **Optional ESP32 buzzer** (USB serial) that beeps on a Smart Wait alert. Works fine without it.

## Privacy design

| | Privacy mode (default, offline) | Online mode |
|---|---|---|
| Camera video | Processed in memory on the laptop. People are pixel-blurred or shown as green "ghost" outlines. **Never saved, never sent.** | Same — video never leaves the laptop. |
| What is stored | Only head-counts with a time, in a local SQLite file. | Same. |
| Voice questions | Turned into text on the laptop (Whisper). Audio is never saved or sent. | Same. |
| Help-desk AI | Small local model through Ollama. Nothing leaves the laptop. | The **question text, live head-counts, the matching document passages, the info file text and staff notices** are sent to Google Gemini. |
| College documents | Read, split into passages and searched on the laptop (Ollama `nomic-embed-text`). | Same; only the few passages that match a question are sent with it. |
| Read-aloud voice | Kokoro, on the laptop. | The **answer text** is sent to Gemini text-to-speech. |

Other privacy details:
- Phones that open the dashboard only ever see ghost outlines, never the real camera picture.
- **Phones on any network** (off until the laptop turns it on): requests from remote phones (the page, live
  counts, notices, their questions to the assistant and its answers) pass through Cloudflare. Camera video, the
  Admin page and staff logins never do. The link closes when the app stops.
- Changing Privacy mode, posting notices, the QR code and the ESP32 alert only work on the laptop itself.
- Online mode falls back to the local model automatically if Gemini is offline or rate-limited.
- The dashboard's fonts, GSAP and Lenis files are stored in `static/`, so the page itself never contacts
  an outside server (no font CDN, no analytics).
- Hugging Face and ONNX Runtime telemetry are switched off in the code; YOLO's is switched off in install step 4.
- Note: Google's free Gemini tier may use prompts to improve its products. Use Privacy mode for anything sensitive.

## Security

`security.py` sits in front of every request:
- Only `localhost` or a plain IP address is accepted as the site address (blocks DNS-rebinding tricks).
- POST/DELETE requests coming from other websites are refused, so a web page open on the laptop can't
  secretly turn Privacy mode off or change settings.
- Uploads are size-limited, and each phone can ask the AI at most 30 times per minute.
- Pages can't be framed by other sites, and the automatic API docs (`/docs`) are switched off.

It runs over plain HTTP on a local network: anyone on the same Wi-Fi can open the dashboard (by design),
and traffic is not encrypted. Only head-counts and question text travel over it, never video.

**Phones on any network** uses a second door, `127.0.0.1:8001`, that only the Cloudflare tunnel on the laptop
can reach. Everything that arrives there is a visitor from the internet, never "this laptop", even though the
tunnel connects from 127.0.0.1: Admin, staff login, the QR, camera video and the debug tools answer 404, staff
data 403. The per-phone limit uses the phone's real address from Cloudflare. That link is https.

## Install (Windows)

You need: Windows 10/11, **Python 3.13**, and ideally an NVIDIA GPU (tested on an RTX 3050 4 GB).
Run these in **Command Prompt** inside the project folder.

1. Create and turn on a virtual environment:
   ```
   py -3.13 -m venv venv
   venv\Scripts\activate
   ```
2. Install the **GPU** build of PyTorch first:
   ```
   pip install torch torchvision --index-url https://download.pytorch.org/whl/cu132
   ```
   ⚠️ **Never** run plain `pip install torch`. That installs the CPU-only build and detection becomes very slow.
3. Install everything else:
   ```
   pip install -r requirements.txt
   ```
4. Turn off YOLO's usage statistics:
   ```
   yolo settings sync=False
   ```
   The YOLO model file (`yolo26n.pt`) downloads automatically the first time the app runs.
5. **Ollama** (local AI): install it from https://ollama.com, then:
   ```
   ollama pull qwen3.5:2b-q4_K_M
   ollama pull nomic-embed-text
   ```
   `nomic-embed-text` is a small local model used to search the college documents by meaning.
   Without it, document search still works using word matching.
   Use local models only. You do not need to sign in, and keep "Expose Ollama to the network" off.
6. **Kokoro voice files**: download `kokoro-v1.0.onnx` and `voices-v1.0.bin` from the
   [kokoro-onnx model files release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0)
   and put both in a folder called `models` inside the project.
7. **Whisper small** (speech-to-text) downloads automatically from Hugging Face the first time someone asks by voice.
   After that it works offline.
8. Optional, for Online mode: copy `.env.example` to `.env` and fill in your own `GEMINI_API_KEY`.

## Set up cameras

Open `settings.json` and look at each place under `"zones"`:
- `"source": 0` is the laptop webcam.
- A phone camera app (for example DroidCam) gives an address like `http://PHONE_IP:4747/video`.
  Replace `PHONE_IP` with the address the phone app shows. Laptop and phone must be on the same Wi-Fi or hotspot.
  If the phone gets a new address (another Wi-Fi or hotspot), the app finds it by itself: it tries the same port
  on the laptop's own network only (no data sent, nothing leaves the network) and prints the new address.
- If your camera needs a username and password, write `${CAMERA_USER}` and `${CAMERA_PASSWORD}` in the address
  and put the real values in `.env` (see `settings_hospital.json` for an example).

## Run it

With `(venv)` active, in the project folder:

- Campus mode (uses `settings.json` and `campus_info.txt`):
  ```
  python app.py
  ```
- Hospital mode (uses `settings_hospital.json` and `hospital_info.txt`):
  ```
  python app.py hospital
  ```

Open http://localhost:8000 on the laptop. Click **Phone QR** to open it on phones on the same Wi-Fi.
Press `Ctrl + C` to stop. Only one copy can run at a time (it uses the camera and ports 8000 and 8001).

### Phones on any network (optional)

For phones that are not on the laptop's Wi-Fi or hotspot (at home, on mobile data, on a friend's hotspot):
1. Install Cloudflare's free tunnel program once: `winget install --id Cloudflare.cloudflared`
   (no Cloudflare account needed).
2. On the laptop, click **Phone QR** and turn on **Phones on any network**. After 10-60 seconds the QR shows an
   `https://....trycloudflare.com` link. Phones on any network can scan it.

Only the laptop uses its internet connection: about 220 KB when a phone first opens the page, then about 8 KB a
minute while it stays open (live counts every 5 seconds, no video). The link changes every time it is turned on,
so a QR printed on paper works only until the app restarts. A fixed link needs a free Cloudflare account and
your own domain (a "named tunnel"), not set up here.

To make your own theme, copy a settings file and an info file and change the places, wording and facts.

### College documents

Put PDF, TXT or MD files in `documents/campus` (hospital mode: `documents/hospital`), or upload them at
http://localhost:8000/admin on the laptop. `documents/campus` holds four CBIT web pages (hostel, transport,
placement, academic calendar) saved as text. The college's PDFs (NAAC Self Study Report, IIQA, Mandatory
Disclosures, VTU 2022 regulations) are not in Git because one is 42 MB; download them from the college and VTU
websites into the same folder. PDFs made only of scanned photos have no text, so those pages are skipped.
In a text file, write `--- page 2 ---` to start a new page so citations show the right page number.

## Tests

```
python test_public_limits.py
python test_plan_visit.py
python test_rag.py
python test_floor_map.py
python test_latest_facts.py
python test_voice_modes.py
python test_staff_roles.py
python test_public_link.py
python test_audit_fixes.py
```
All nine run in a few seconds with no cameras and no internet, using temporary files (real accounts, facts and
documents are never touched). They use a fake AI or none, so they do not need Ollama.

## Honest limitations

- Counts are estimates. Crowded scenes, people hiding behind others, bad lighting or odd camera angles cause miscounts.
- The small local AI (2B parameters, 1.9 GB) is fast and private, but it can still mix up facts. Keep the info file short and clear.
  The number check catches invented numbers and times, not every wrong word, so the citation is there to verify.
- Scanned PDFs (photos of pages) have no text to read; use PDFs with real text, or TXT files.
- Phone cameras over Wi-Fi can lag or drop out; the dashboard then marks that place as offline.
- History is only as good as the hours the app was actually running.
- Wait times are simple estimates (people × minutes per person), not real queue measurements.
- Tested on Windows only. Linux/macOS should work but are untested.
- Staff logins are kept in memory: restarting the app logs everyone out. The `/admin` page opens only on the laptop.
- Some firewalls or antivirus programs block phones from reaching port 8000 on hotspots; allow it if phones can't connect.
- Phones on any network: the free Cloudflare link changes on every start, needs internet on the laptop, and some
  college networks block it. "Notify me when quiet" works only while the page is open on the phone.
- This is a hackathon project, not a certified safety or medical system.

## License

MIT — see [LICENSE](LICENSE).

Third-party files shipped in `static/`:
- Fonts Space Grotesk and JetBrains Mono (from Fontsource) — SIL Open Font License 1.1, see `static/fonts/OFL.txt`.
- GSAP 3.15.1 with ScrollTrigger and SplitText — GSAP Standard "no charge" licence, see `static/vendor/LICENSE-gsap.txt`.
- Lenis 1.3.27 — MIT, see `static/vendor/LICENSE-lenis.txt`.
