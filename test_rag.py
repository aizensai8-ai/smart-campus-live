"""
test_rag.py - checks Bella's document library (RAG): reading PDFs page by page, search, citations,
"I could not find this", the number check, and the laptop-only admin routes.

No cameras, no internet, no .env access. Works with or without Ollama running
(without it, only word search is used). Run inside the project folder with (venv) active:
    python test_rag.py
"""

import json
import shutil
import tempfile
import time
from pathlib import Path

import dotenv

dotenv.load_dotenv = lambda *args, **kwargs: False   # never read .env in tests

import app  # noqa: E402
import ask  # noqa: E402
import rag  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

BASE = Path(__file__).resolve().parent


def tiny_pdf(pages):
    """Builds a small real PDF where each page holds one line of text."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 50 750 Td ({text}) Tj ET".encode("latin-1")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode('latin-1')}\nendstream")
        content_id = len(objects)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)


def main():
    start = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="ragtest_"))
    settings = dict(app.SETTINGS)
    settings.update(documents_dir=str(tmp), info_file="campus_info.txt", privacy_mode=True)
    saved_settings = app.SETTINGS
    app.SETTINGS = settings
    try:
        # 1. File names: no folders, only allowed types
        assert rag.safe_name("../../etc/passwd") is None
        assert rag.safe_name("..\\secret.txt") == "secret.txt"
        assert rag.safe_name("notes.exe") is None and rag.safe_name(".env") is None
        assert rag.safe_name("Exam Rules.pdf") == "Exam Rules.pdf"

        laptop = TestClient(app.app, base_url="http://localhost:8000", client=("127.0.0.1", 1))
        phone = TestClient(app.app, base_url="http://10.0.0.36:8000", client=("10.0.0.55", 1))

        # 2. Admin routes are laptop-only
        pdf = tiny_pdf(["Hostel admission desk opens on Monday.", "The hostel warden is Mr Ramesh, room 12."])
        assert phone.get("/admin").status_code == 403
        assert phone.post("/api/documents", files={"file": ("x.pdf", pdf, "application/pdf")}).status_code == 403
        assert phone.get("/api/unanswered").status_code == 403
        assert laptop.post("/api/documents", files={"file": ("bad.exe", b"MZ", "application/octet-stream")}).status_code == 400
        assert laptop.post("/api/documents", files={"file": ("fake.pdf", b"hello", "application/pdf")}).status_code == 400

        # 3. Upload a real 2-page PDF: page numbers must be right
        res = laptop.post("/api/documents", files={"file": ("Hostel Guide.pdf", pdf, "application/pdf")})
        assert res.status_code == 200, res.text
        listed = {d["name"]: d for d in res.json()["documents"]}
        assert listed["Hostel Guide.pdf"]["pages"] == 2, listed
        found, hits = rag.search("Who is the hostel warden?", settings)
        assert found and hits[0]["doc"] == "Hostel Guide" and hits[0]["page"] == 2, hits[:1]
        assert laptop.get("/admin").status_code == 200
        assert phone.get("/documents/Hostel Guide.pdf").status_code == 200       # cited documents can be opened
        assert phone.get("/documents/..%2F.env").status_code == 404

        # 4. Answer with citations (AI replaced by a fake so the test is fast and repeatable)
        real_ai = ask._run_ai_prompt
        ask._run_ai_prompt = lambda online, local, privacy, key, s: ("The hostel warden is Mr Ramesh, room 12.", "local", None)
        ask.clear_answer_cache()
        out = ask.answer("Who is the hostel warden?", {}, settings)
        assert out["citations"] and out["citations"][0]["label"] == "Hostel Guide, page 2", out
        cite_url = out["citations"][0]["url"]
        assert cite_url.startswith("/cite?file=Hostel%20Guide.pdf&page=2&q="), cite_url
        # The citation page highlights the exact cited line on that page and links to the real PDF page
        cite_html = phone.get(cite_url).text
        assert '<mark class="cite-mark">The hostel warden is Mr Ramesh, room 12.</mark>' in cite_html, cite_html[-1500:]
        assert "/documents/Hostel%20Guide.pdf#page=2" in cite_html
        assert phone.get("/cite?file=..%2F.env&page=1").status_code == 404
        assert phone.get("/cite?file=Hostel%20Guide.pdf&page=9").status_code == 404
        # Other sites may never frame anything; our own cite page may show the PDF
        assert phone.get("/documents/Hostel Guide.pdf").headers["x-frame-options"] == "SAMEORIGIN"
        assert phone.get("/admin").headers["x-frame-options"] == "DENY"

        # 5. Number check: an invented time is replaced by a word-for-word quote
        ask._run_ai_prompt = lambda online, local, privacy, key, s: ("The warden sits in room 99 until 7:30 PM.", "local", None)
        ask.clear_answer_cache()
        out = ask.answer("Where does the hostel warden sit?", {}, settings)
        assert "99" not in out["answer"] and "room 12" in out["answer"], out
        assert "Quoted" in (out.get("note") or "")

        # 6. Nothing relevant: refuse WITHOUT asking the AI, and log it for the office
        def must_not_run(*args):
            raise AssertionError("AI must not be asked when no document matches")
        ask._run_ai_prompt = must_not_run
        ask.clear_answer_cache()
        out = ask.answer("Who won the football world cup in 1998?", {}, settings)
        assert out["answer"].startswith("I could not find this") and out["citations"] == [], out
        assert laptop.get("/api/unanswered").json()["questions"][0]["question"].startswith("Who won the football")
        # A key word that is in no document at all ("helipad") also means "not found"
        assert rag.search("Is there a helipad near the hostel?", settings)[0] is False
        ask._run_ai_prompt = real_ai

        # 7. Remove the document
        assert laptop.delete("/api/documents/Hostel Guide.pdf").status_code == 200
        assert phone.get("/documents/Hostel Guide.pdf").status_code == 404
        assert laptop.delete("/api/unanswered").json() == {"questions": []}
    finally:
        app.SETTINGS = saved_settings
        ask.clear_answer_cache()
        rag.rebuild(saved_settings, wait=True)
        shutil.rmtree(tmp, ignore_errors=True)
        for leftover in (BASE / f"rag_cache_{tmp.name}.json", BASE / f"unanswered_{tmp.name}.json"):
            leftover.unlink(missing_ok=True)
    print(f"RAG_TESTS_PASSED in {time.time() - start:.2f}s")


if __name__ == "__main__":
    main()
