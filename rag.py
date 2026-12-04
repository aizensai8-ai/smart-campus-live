"""
rag.py - Bella's document library (RAG = "look it up first, then answer").

How it works, in plain words:
1. Every document in documents/<theme>/ (PDF, .txt or .md) plus the info file is cut into
   small passages. Each passage remembers its document name and page number.
2. When someone asks a question, two searches run on THIS laptop:
     - word search (BM25): passages that share the important words of the question,
     - meaning search: the local "nomic-embed-text" model (through Ollama) turns text into
       numbers, so "When can I pay fees?" also finds "the fee counter opens at 10 AM".
3. The best passages are given to the AI with their document + page, and shown as citations.
4. If nothing relevant is found, Bella says "I could not find this" instead of guessing,
   and the question is saved in a small log so the office can add the missing document.

Nothing here talks to the internet: Ollama runs on this laptop.
"""

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import urllib.request
from urllib.parse import quote as quote_url, urlencode
from pathlib import Path

import latest_facts

BASE_DIR = Path(__file__).resolve().parent
ALLOWED_TYPES = (".pdf", ".txt", ".md")
MAX_UPLOAD_BYTES = 10_000_000
CHUNK_CHARS = 700                # about one paragraph or two
EMBED_MODEL_DEFAULT = "nomic-embed-text"
MEANING_MIN = 0.62               # below this, a passage is "not really about the question"
WORD_MIN = 2.5                   # BM25 score needed when meaning search is not available
MEANING_STRONG = 0.72            # a question word that is in NO document is allowed only with a match this strong
NOT_FOUND = "I could not find this in the college documents. Please ask the {desk}."

_STOP = set("""a an the is are was were be been am do does did of to in on at for from by with and or
not no it its this that these those what when where which who whom why how can could should would will
i me my we our you your he she they them there here about into than then so if as any some much many
tell please kindly know need want get got college campus cbit bella happen happens happened happening""".split())
_PAGE_MARK = re.compile(r"^\s*-{3,}\s*page\s+(\d+)\s*-{3,}\s*$", re.IGNORECASE)

_lock = threading.Lock()
_build_lock = threading.RLock()   # one document read at a time (RLock: _ensure holds it while it rebuilds)
_state = {"key": None, "chunks": [], "vectors": None, "df": {}, "avg_len": 1.0,
          "version": 0, "building": False, "last_embed_try": 0.0, "docs": []}


# ---------- folders and names ----------

def theme_name(settings):
    return Path(settings.get("documents_dir", "documents/campus")).name or "campus"


def documents_dir(settings):
    folder = BASE_DIR / settings.get("documents_dir", "documents/campus")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL"} | {f"{kind}{n}" for kind in ("COM", "LPT") for n in range(1, 10)}


def safe_name(name):
    """Keeps only a plain file name (no folders) with safe characters and an allowed type."""
    name = Path(str(name or "")).name
    name = re.sub(r"[^A-Za-z0-9 ._()&-]", "_", name).strip(" .")
    if not name or Path(name).suffix.lower() not in ALLOWED_TYPES or name.startswith("."):
        return None
    if name.split(".")[0].strip().upper() in _WINDOWS_DEVICES:   # "CON.pdf" is a device on Windows, not a file
        return None
    return name[:120]


def display_name(file_name):
    return Path(file_name).stem.replace("_", " ")


# ---------- reading documents into pages ----------

def _pdf_pages(path):
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]


# pypdf prints "Ignoring wrong pointing object ..." for every slightly broken PDF: harmless, only noise
logging.getLogger("pypdf").setLevel(logging.ERROR)


def _pages_cache_file(settings):
    return BASE_DIR / f"rag_cache_pages_{theme_name(settings)}.json"


def _cached_pages(path, cache):
    """Reading a big PDF takes many seconds, so the text of each file is saved once and re-used until the
    file changes (same name, size and time stamp). Only text is saved, on this laptop."""
    stat = path.stat()
    key = f"{path.name}|{stat.st_size}|{stat.st_mtime_ns}"
    if key not in cache:
        pages = _pdf_pages(path) if path.suffix.lower() == ".pdf" else _text_pages(path)
        cache[key] = [[number, text] for number, text in pages]
    return key, [(number, text) for number, text in cache[key]]


def _text_pages(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    pages, number, lines = [], 1, []
    for line in text.replace("\f", "\n--- page 0 ---\n").splitlines():
        mark = _PAGE_MARK.match(line)
        if mark:
            if any(l.strip() for l in lines):
                pages.append((number, "\n".join(lines)))
            number = int(mark.group(1)) or number + 1
            lines = []
        else:
            lines.append(line)
    if any(l.strip() for l in lines):
        pages.append((number, "\n".join(lines)))
    return pages


def _is_heading(line):
    s = line.strip()
    if s.startswith("#"):
        return True
    head = s.split("(")[0].strip()
    return bool(head) and not s.startswith("-") and head == head.upper() and any(c.isalpha() for c in head) and len(head) < 70


def _chunks_from_page(doc, file_name, page, text, page_numbers=True):
    """Splits one page into passages of about CHUNK_CHARS, keeping the latest heading as the section."""
    out, section, buf = [], "", []

    def flush():
        body = "\n".join(buf).strip()
        if len(body) > 20:
            out.append({"doc": doc, "file": file_name, "page": page if page_numbers else None,
                        "section": section.strip("# ").strip()[:80], "text": body})
        buf.clear()

    for line in text.splitlines():
        if not line.strip():
            continue
        if _is_heading(line):
            flush()
            section = line
            buf.append(line.strip("# ").strip())
            continue
        if sum(len(b) for b in buf) + len(line) > CHUNK_CHARS:
            flush()
            if section:
                buf.append(section.strip("# ").strip())
        buf.append(line.strip())
    flush()
    return out


# Signs that a page is one student's own form (name, birth date, USN, parents, Aadhaar, home email).
# Two or more different signs on one page = a personal form: Bella never reads it, so she can never quote it.
_PERSONAL_SIGNS = {
    "birth date": re.compile(r"date\s*of\s*birth|\bD\.?O\.?B\b", re.I),
    "name boxes": re.compile(r"first\s*name\s*(middle\s*name\s*)?last\s*name", re.I),
    "USN": re.compile(r"\b[1-4][A-Z]{2}\d{2}[A-Z]{2,3}\d{3}\b"),
    "parent": re.compile(r"(father|mother|guardian)'?s?\s*name", re.I),
    "Aadhaar": re.compile(r"\baadha?a?r\b", re.I),
    "home email": re.compile(r"[\w.]+@(gmail|yahoo|hotmail|outlook|rediffmail)\.com", re.I),
}


def is_personal_page(text):
    return sum(1 for sign in _PERSONAL_SIGNS.values() if sign.search(text or "")) >= 2


def _load_all(settings):
    chunks, docs = [], []
    hidden = 0
    info = BASE_DIR / settings.get("info_file", "campus_info.txt")
    if info.exists():                     # Bella's original fact sheet is a document too (cited by section)
        part = _chunks_from_page("Campus Information" if "campus" in info.stem else display_name(info.name),
                                 None, 1, info.read_text(encoding="utf-8"), page_numbers=False)
        chunks += part
        docs.append({"name": info.name, "title": part[0]["doc"] if part else info.stem, "pages": 1,
                     "chunks": len(part), "bytes": info.stat().st_size, "builtin": True})
    facts = latest_facts.chunks()        # staff's newest facts (Admin page): always searched, always win
    if facts:
        chunks += facts
        docs.append({"name": "latest_facts", "title": "Latest updates (typed on this Admin page)", "pages": 1,
                     "chunks": len(facts), "bytes": sum(len(c["text"]) for c in facts), "builtin": True,
                     "latest": True})
    cache_path = _pages_cache_file(settings)
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    except (ValueError, OSError):
        cache = {}
    saved_keys = set(cache)
    used = {}
    for path in sorted(documents_dir(settings).iterdir()):
        if not path.is_file() or path.suffix.lower() not in ALLOWED_TYPES:
            continue
        try:
            key, pages = _cached_pages(path, cache)
            used[key] = cache[key]
        except Exception as error:
            print(f"[Documents] Could not read {path.name}: {type(error).__name__}")
            continue
        part = []
        for number, text in pages:
            if is_personal_page(text):
                hidden += 1
                continue
            part += _chunks_from_page(display_name(path.name), path.name, number, text)
        chunks += part
        docs.append({"name": path.name, "title": display_name(path.name), "pages": len(pages),
                     "chunks": len(part), "bytes": path.stat().st_size, "builtin": False})
    if set(used) != saved_keys:      # save new files, forget deleted ones
        try:
            cache_path.write_text(json.dumps(used), encoding="utf-8")
        except OSError:
            pass
    if hidden:
        print(f"[Documents] Hidden {hidden} page(s) with a student's personal details")
    return chunks, docs


# ---------- word search (BM25) ----------

def _words(text):
    out = []
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if w in _STOP or len(w) < 2:
            continue
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def _bm25_scores(query_words, chunks, df, avg_len):
    n, k1, b = max(len(chunks), 1), 1.4, 0.75
    scores = []
    for chunk in chunks:
        words = chunk["_words"]
        length = len(words) or 1
        score = 0.0
        for w in set(query_words):
            tf = words.count(w)
            if not tf:
                continue
            idf = math.log(1 + (n - df.get(w, 0) + 0.5) / (df.get(w, 0) + 0.5))
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / avg_len))
        scores.append(score)
    return scores


def _coverage(query_words, chunks):
    """Share of the question's different words that a passage contains (0..1).
    Stops a page that repeats ONE word many times (e.g. "Companies" on a registration certificate)
    from beating a passage that matches the whole question."""
    wanted = set(query_words)
    if not wanted:
        return [0.0] * len(chunks)
    return [sum(1 for w in wanted if w in chunk["_word_set"]) / len(wanted) for chunk in chunks]


# ---------- meaning search (local embeddings through Ollama) ----------

def _embed(texts, settings, kind):
    prefix = "search_query: " if kind == "query" else "search_document: "
    body = json.dumps({"model": settings.get("embed_model", EMBED_MODEL_DEFAULT),
                       "input": [prefix + t[:2000] for t in texts],
                       "keep_alive": "2h"}).encode("utf-8")   # stay loaded: no slow reload after 5 idle minutes
    request = urllib.request.Request(settings.get("ollama_url", "http://127.0.0.1:11434") + "/api/embed",
                                     data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())["embeddings"]


def _normalise(vec):
    size = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / size for x in vec]


def _cache_file(settings):
    return BASE_DIR / f"rag_cache_{theme_name(settings)}.json"


def _vectors_for(chunks, settings):
    """Embeds passages, re-using saved numbers for passages that did not change."""
    path = _cache_file(settings)
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (ValueError, OSError):
        saved = {}
    keys = [hashlib.sha1(c["text"].encode("utf-8")).hexdigest() for c in chunks]
    missing = [i for i, k in enumerate(keys) if k not in saved]
    for start in range(0, len(missing), 16):
        batch = missing[start:start + 16]
        for i, vec in zip(batch, _embed([chunks[i]["text"] for i in batch], settings, "doc")):
            saved[keys[i]] = _normalise(vec)
    try:
        path.write_text(json.dumps({k: saved[k] for k in keys}), encoding="utf-8")
    except OSError:
        pass
    return [saved[k] for k in keys]


# ---------- building the index ----------

def _settings_key(settings):
    return (settings.get("documents_dir", "documents/campus"), settings.get("info_file", ""))


def rebuild(settings, wait=False):
    """(Re)reads every document. Runs in the background unless wait=True.
    Only ONE read runs at a time (_build_lock): a caller that arrives during a read waits for it instead of
    starting another one (before, every question asked during start-up started a new full read)."""
    def work():
        with _build_lock:
            _work()

    def _work():
        try:
            chunks, docs = _load_all(settings)
            df = {}
            for c in chunks:
                c["_words"] = _words(c["section"] + " " + c["doc"] + " " + c["text"])
                c["_word_set"] = set(c["_words"])
                for w in set(c["_words"]):
                    df[w] = df.get(w, 0) + 1
            avg_len = sum(len(c["_words"]) for c in chunks) / max(len(chunks), 1)
            with _lock:                                  # word search works right away
                _state.update(key=_settings_key(settings), chunks=chunks, df=df, avg_len=avg_len or 1.0,
                              docs=docs, vectors=None, version=_state["version"] + 1,
                              last_embed_try=time.monotonic())
            try:
                vectors = _vectors_for(chunks, settings)
                with _lock:
                    if _state["chunks"] is chunks:
                        _state["vectors"] = vectors
                print(f"[Documents] Ready: {len(docs)} documents, {len(chunks)} passages, meaning search ON")
            except Exception as error:
                print(f"[Documents] Ready: {len(docs)} documents, {len(chunks)} passages, "
                      f"meaning search OFF ({type(error).__name__}) - is Ollama running?")
        finally:
            with _lock:
                _state["building"] = False

    with _lock:
        if _state["building"] and not wait:
            return
        _state["building"] = True
    if wait:
        work()
    else:
        threading.Thread(target=work, name="rag-index", daemon=True).start()


def _ensure(settings):
    with _lock:
        stale = _state["key"] != _settings_key(settings)
        retry_vectors = (_state["vectors"] is None and _state["chunks"] and not _state["building"]
                         and time.monotonic() - _state["last_embed_try"] > 60)
    if stale:
        with _build_lock:                      # waits here if the start-up read is still running
            with _lock:
                still_stale = _state["key"] != _settings_key(settings)
            if still_stale:
                rebuild(settings, wait=True)
    elif retry_vectors:
        rebuild(settings)


def version():
    return _state["version"]


def status(settings):
    _ensure(settings)
    with _lock:
        return {"documents": list(_state["docs"]), "passages": len(_state["chunks"]),
                "meaning_search": _state["vectors"] is not None, "building": _state["building"]}


# ---------- searching ----------

WHO_RE = re.compile(r"\s*who\b", re.I)
WHO_NAME_BONUS = 0.08
FAQ_BONUS = 0.05   # a plain-words FAQ answer (it names its real source page) wins when it matches about as well
LATEST_BONUS = 0.08  # a staff "latest fact" beats an older document passage about the same thing
# A person's name: a title before a capital letter, or a "Name of ..." label (forms like NAAC tables)
# Also initials + surname ("S N CHANDRASHEKARA", "M S Sathish"), but not the college's own name "C Byregowda Institute"
_NAME_MARK = re.compile(r"\b(?:Dr|Prof|Sri|Smt|Shri|Mr|Mrs|Ms)\b\.?\s*[A-Z]|\bName\b"
                        r"|\b(?:[A-Z]\.?\s+){1,3}[A-Z][A-Za-z]{3,}\b(?!\s+(?:Institute|INSTITUTE|Educational|EDUCATIONAL))")


def _name_near(text, q_words, window=90):
    """True if a person's name appears within `window` characters of a question word."""
    low = text.lower()
    for word in set(q_words):
        for m in re.finditer(rf"\b{re.escape(word)}", low):
            if _NAME_MARK.search(text[max(0, m.start() - window): m.end() + window]):
                return True
    return False


# Students say "internals", the VTU rules say "CIE". Each match adds the official words to the search (the AI
# still sees the student's own question).
_STUDENT_WORDS = [
    (re.compile(r"\binternals\b|\binternal (?:pass(?:ing)? )?(?:marks|exams?|tests?|assessments?)\b", re.I), "CIE marks"),
    (re.compile(r"\bexternals\b|\bexternal (?:marks|exams?)\b|\b(?:final|semester|university) exams?\b", re.I), "SEE semester end examination"),
    (re.compile(r"\b(?:compulsory|mandatory)\b", re.I), "minimum required"),
    (re.compile(r"\b(?:wear|wearing|clothes|clothing|outfit|uniform|jeans|t-?shirts?|shoes)\b", re.I), "dress code"),
    (re.compile(r"\bhead of (?:the )?(?:college|institute|institution|cbit)\b|\b(?:college|institute) head\b"
                r"|\bboss\b|\bin charge of (?:the )?college\b", re.I), "Principal"),
    (re.compile(r"\b(?:food|eat|eating|hungry|snacks?|tea|coffee|meals?)\b", re.I), "canteen"),
    (re.compile(r"\bwardens?\b|\bhostel (?:in ?charge|head|incharge)\b", re.I), "Hostel Administrative Officer"),
    (re.compile(r"\binternals?\b.{0,30}\bout of\b|\bout of\b.{0,30}\binternals?\b", re.I),
     "maximum CIE marks weightage"),
    (re.compile(r"\b(?:SEE|externals?|final exams?|semester end exams?)\b.{0,30}\bout of\b"
                r"|\bout of\b.{0,30}\b(?:SEE|externals?|final exams?|semester end exams?)\b", re.I),
     "maximum SEE marks weightage"),
    (re.compile(r"\bpass(?:ing)? marks?\b|\bmarks?\b.{0,25}\bpass\b|\bpass\b.{0,25}\bmarks?\b", re.I),
     "minimum marks to be secured for passing"),
    (re.compile(r"\binternals?\b.{0,40}\b(?:write|appear|sit|eligib\w*)\b"
                r"|\b(?:write|appear|sit|eligib\w*)\b.{0,40}\binternals?\b", re.I),
     "minimum marks allotted for CIE to be eligible to appear for the SEE"),
]


def expand_student_words(question):
    extra = [words for pattern, words in _STUDENT_WORDS if pattern.search(question or "")]
    return f"{question} ({'; '.join(extra)})" if extra else question


def _search_once(question, settings, k, topic_words=None):
    """One search with one wording. Returns (found, [(score, chunk index)] best first)."""
    with _lock:
        chunks, vectors, df, avg_len = _state["chunks"], _state["vectors"], _state["df"], _state["avg_len"]
    question = expand_student_words(question)
    q_words = _words(question)
    word_scores = _bm25_scores(q_words, chunks, df, avg_len)
    best_word = max(word_scores) if word_scores else 0.0
    coverage = _coverage(q_words, chunks)

    meaning = None
    if vectors is not None:
        try:
            q_vec = _normalise(_embed([question], settings, "query")[0])
            meaning = [sum(a * b for a, b in zip(q_vec, v)) for v in vectors]
        except Exception:
            meaning = None

    who = bool(WHO_RE.match(question or ""))
    combined = []
    for i, chunk in enumerate(chunks):
        w = word_scores[i] / best_word * coverage[i] if best_word > 0 else 0.0
        score = (0.65 * meaning[i] + 0.35 * w) if meaning is not None else w
        if who and w > 0 and _name_near(chunk["text"], q_words):
            score += WHO_NAME_BONUS     # "Who is the principal?" wants the passage that NAMES the principal
        if _SOURCE_LINE.search(chunk["text"]):
            score += FAQ_BONUS
        if chunk.get("latest"):
            score += LATEST_BONUS
        combined.append((score, i))
    combined.sort(reverse=True)

    if meaning is not None:
        best_meaning = max(meaning)
        found = best_meaning >= MEANING_MIN or (best_meaning >= MEANING_MIN - 0.07 and best_word >= WORD_MIN)
    else:
        found = best_word >= WORD_MIN
    # A key word of the question ("swimming", "helipad") that appears in no document at all usually means
    # the documents don't cover it - unless the meaning match is very strong (a typo or a synonym).
    missing = [w for w in set(q_words) if not df.get(w)]
    if topic_words is not None:
        # Searching with the AI's rewrite: only the student's own topic words count ("swimming" stays
        # "swimming"); words the AI added or slang it translated away ("boss") do not
        missing = [w for w in missing if w in topic_words]
    if found and missing and (meaning is None or max(meaning) < MEANING_STRONG):
        found = False
    return found, combined[:k * 2]


def search(question, settings, k=4, meaning=""):
    """Returns (found, hits). Each hit: {"score", "doc", "file", "page", "section", "text"}.
    `meaning`: the same question in official words, written by the laptop AI ("who is the boss here" ->
    "Who is the Principal?"). Both wordings are searched and each passage keeps its better score, so a clear
    question is never made worse by the rewrite, and a loose one is rescued by it."""
    _ensure(settings)
    with _lock:
        chunks = _state["chunks"]
    if not chunks:
        return False, []
    found, ranked = _search_once(question, settings, k)
    if meaning:
        found2, ranked2 = _search_once(meaning, settings, k, topic_words=set(_words(question)))
        if found2:
            best = {}
            for score, i in (ranked if found else []) + ranked2:
                best[i] = max(best.get(i, 0.0), score)
            ranked = sorted(((score, i) for i, score in best.items()), reverse=True)
            found = True
    if not found:
        return False, []

    top = ranked[0][0]
    hits = []
    for score, i in ranked[:k]:
        if hits and score < top * 0.75:         # keep only passages close to the best one
            break
        c = chunks[i]
        hits.append({"score": round(score, 3), "doc": c["doc"], "file": c["file"], "page": c["page"],
                     "section": c["section"], "text": c["text"]})
        if c.get("latest"):
            hits[-1].update(latest=True, fact_text=c["fact_text"], updated=c["updated"], answer=c["answer"])
    # A staff "latest fact" close to the best match is always kept, even 5th or later: it is the newest information,
    # and older pages about the same thing must not push it out
    for score, i in ranked[len(hits):]:
        c = chunks[i]
        if c.get("latest") and score >= top * 0.75:
            hits.append({"score": round(score, 3), "doc": c["doc"], "file": c["file"], "page": c["page"],
                         "section": c["section"], "text": c["text"], "latest": True, "fact_text": c["fact_text"],
                         "updated": c["updated"], "answer": c["answer"]})
    return True, hits


def _tidy(text):
    """PDF text often has tabs or runs of spaces between words and broken quote marks (�): the small AI
    reads plain single spaces much better. Only what the AI reads changes; the stored passage stays as it was."""
    text = text.replace("�", "'")
    return "\n".join(re.sub(r"[ \t ]+", " ", line).strip() for line in text.splitlines())


def facts_text(hits):
    """The passages as the AI sees them, each labelled with where it came from."""
    return "\n\n".join(f"[{n}] ({cite_label(h)})\n{_tidy(h['text'])}" for n, h in enumerate(hits, 1))


def cite_label(hit):
    where = f"page {hit['page']}" if hit.get("page") else (hit.get("section") or "").title()
    return f"{hit['doc']}, {where}" if where else hit["doc"]


_SOURCE_LINE = re.compile(r"^Source:\s*(.+?),\s*(pages?\b.*)$", re.I | re.M)


def _original_pages(hit):
    """A plain-words FAQ passage ends with "Source: VTU 2022 Scheme Regulations, page 19 and page 22".
    The chip should open THAT real page, so the FAQ passage is swapped for the original pages it names."""
    m = _SOURCE_LINE.search(hit.get("text", ""))
    if not m:
        return [hit]
    doc, pages = m.group(1).strip(), [int(p) for p in re.findall(r"\d+", m.group(2))]
    with _lock:
        chunks = _state["chunks"]
    faq_words = set(_words(hit["text"]))
    out = []
    for page in pages:
        same_page = [c for c in chunks if c["doc"] == doc and c["page"] == page]
        if same_page:
            c = max(same_page, key=lambda c: len(faq_words & c["_word_set"]))
            out.append({"score": hit.get("score", 0), "doc": c["doc"], "file": c["file"], "page": c["page"],
                        "section": c["section"], "text": c["text"]})
    return out or [hit]


def citations(hits, answer_text):
    """Picks the passages the answer actually used (shared words), best first, max 3, no duplicates."""
    hits = [h2 for h in hits for h2 in _original_pages(h)]
    answer_words = set(_words(answer_text))
    scored = [(len(answer_words & set(_words(h["text"]))), -n, h) for n, h in enumerate(hits)]
    best = max(s[0] for s in scored) if scored else 0
    ranked = [s for s in sorted(scored, key=lambda s: (-s[0], -s[1])) if s[0] >= max(2, best * 0.6)]
    if not ranked and hits:
        ranked = [scored[0]]
    picked, seen = [], set()
    for overlap, _n, h in ranked:
        key = (h["doc"], h["page"], "" if h["page"] else h["section"])   # one chip per document page
        if key in seen:
            continue
        seen.add(key)
        quote = best_quote(h["text"], answer_text)
        item = {"doc": h["doc"], "page": h["page"], "section": h["section"].title() if not h["page"] else "",
                "label": cite_label(h), "snippet": " ".join(h["text"].split())[:280], "quote": quote, "match": overlap}
        if h.get("latest"):
            item.update(latest=True, label=latest_facts.cite_label(h["section"], h["updated"], h.get("answer")))
        if h.get("file"):
            # Opens our "cited passage" page: the exact lines highlighted on that page, plus the original document
            item["url"] = "/cite?" + urlencode({"file": h["file"], "page": h["page"] or 1, "q": quote[:300]}, quote_via=quote_url)
        picked.append(item)
        if len(picked) == 3:
            break
    return picked


def _units(text):
    """Cuts passage text into short readable pieces (a sentence or a table row) that can be highlighted."""
    units, buf = [], []
    for line in (text or "").splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        if line[:2] in ("- ", "• ", "* "):     # a bullet point is always its own piece
            if buf:
                units.append(" ".join(buf))
                buf = []
            line = line[2:]
        buf.append(line)
        if re.search(r"[.!?:;]$", line) or sum(len(b) + 1 for b in buf) > 220:
            units.append(" ".join(buf))
            buf = []
    if buf:
        units.append(" ".join(buf))
    # PDF lines rarely end a sentence: cut each piece again at full stops so one sentence can be highlighted alone
    return [part for unit in units for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(])", unit) if part.strip()]


def best_quote(text, answer_text):
    """The 1-2 pieces of a passage that share the most words with the answer (what the answer was built from)."""
    answer_words = set(_words(answer_text))
    units = _units(text)
    if not units:
        return ""
    scored = sorted(((len(answer_words & set(_words(u))), i) for i, u in enumerate(units)), key=lambda s: (-s[0], s[1]))
    best = scored[0][0]
    picked = [i for score, i in scored[:2] if score and score >= best * 0.6] or [scored[0][1]]
    return " ".join(units[i] for i in sorted(picked))


def page_view(settings, file_name, page):
    """All the text Bella has for one page of one document, as highlightable pieces. None if there is no such page."""
    if not file_name or document_path(settings, file_name) is None:
        return None
    _ensure(settings)
    with _lock:
        parts = [c for c in _state["chunks"] if c.get("file") == file_name and (c["page"] or 1) == page]
    if not parts:
        return None
    lines, last_section = [], None
    for c in parts:
        body = c["text"].splitlines()
        # Long sections repeat their heading at the top of every passage: show it once
        if body and c["section"] and c["section"] == last_section and body[0].strip() == c["section"]:
            body = body[1:]
        last_section = c["section"]
        lines += body
    return {"doc": parts[0]["doc"], "file": file_name, "page": page, "units": _units("\n".join(lines)),
            "is_pdf": file_name.lower().endswith(".pdf")}


def highlight(units, quote):
    """Marks the pieces of the page that the cited quote came from. Returns [(text, marked), ...]."""
    norm = lambda s: " ".join(re.findall(r"[a-z0-9]+", (s or "").lower()))
    q = norm(quote)
    marks = [bool(q) and len(norm(u)) > 8 and (norm(u) in q or q in norm(u)) for u in units]
    if q and not any(marks):
        # Pieces were cut differently: mark the piece that shares the most words with the quote
        q_words = set(_words(quote))
        overlaps = [len(q_words & set(_words(u))) for u in units]
        best = max(overlaps or [0])
        if best >= max(3, len(q_words) * 0.5):
            marks = [o == best for o in overlaps]
    return list(zip(units, marks))


def is_not_found(text):
    low = (text or "").lower()
    return any(p in low for p in ("could not find", "couldn't find", "do not know", "don't know",
                                  "not mentioned", "not in the documents", "no information", "not listed",
                                  "not provided", "in the facts", "facts or notices", "not available in",
                                  "do not contain", "does not contain", "do not specify", "does not specify",
                                  "not specified")) or bool(
        # "There is no scholarship mentioned in the documents" is a guess about what is missing, not an answer
        re.search(r"\b(no|not|nothing)\b[^.]{0,60}\b(mentioned|stated|listed|given|found|provided|specified|included)\b", low)
        or re.search(r"\b(documents|passages|facts) (provided|given)\b", low))


# Words that only set the scene in a question ("attendance criteria for EXAM"): a tail saying "nothing was given
# for the exam itself" must not throw away the real answer. Topic words ("password", "fee") still count.
_BACKGROUND_WORDS = {"exam", "examination", "student", "course", "semester", "class", "today", "now", "year"}
# Where an answer can be cut: after a sentence or ";", or before ", but / however / although ..."
# (not after "Dr." / "Mr." / "Prof." or an initial like "R.": "Dr. Vasudeva R." is one name, not two sentences)
_ANSWER_PARTS = re.compile(r"(?<!\bDr\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bProf\.)(?<!\bSt\.)(?<!\b[A-Z]\.)"
                           r"(?<=[.!?])\s+|;\s*|,\s+", re.I)


def drop_hedge(question, text):
    """The small AI often answers correctly and then adds a useless tail:
    "...minimum attendance of 85% in each course; however, no exact time is provided in the facts given."
    Keep the answer, drop the tail. The text is returned unchanged (so it is still treated as "not found") when
    it STARTS with "I could not find...", or when the tail names something the question asked for that the
    answer part lacks ("The campus has Wi-Fi, but the password is not listed" for "What is the wifi password?")."""
    if not text or not is_not_found(text):
        return text
    seps = list(_ANSWER_PARTS.finditer(text))
    starts = [0] + [m.end() for m in seps]
    ends = [m.start() for m in seps] + [len(text)]
    for i, (a, b) in enumerate(zip(starts, ends)):
        if is_not_found(text[a:b]):
            if i == 0:
                return text
            kept = text[:ends[i - 1]].strip().rstrip(";,:").strip()
            asked = set(_words(question)) - _BACKGROUND_WORDS
            if is_not_found(kept) or len(_words(kept)) < 3 or (asked & set(_words(text[a:]))) - set(_words(kept)):
                return text
            return kept if kept.endswith((".", "!", "?")) else kept + "."
    return text


def best_hits(hits, keep=0.85, limit=2):
    """For the small on-laptop AI: only the passages nearly as good as the best one (less to get confused by)."""
    if not hits:
        return []
    top = hits[0]["score"]
    return [h for h in hits if h["score"] >= top * keep][:limit]


_NUMBER = re.compile(r"\d+(?:[:.]\d+)?")


def _number_set(text):
    found = set()
    for n in _NUMBER.findall(text or ""):
        found.add(n)
        found.add(re.split(r"[:.]", n)[0])        # "10:00" also allows "10"
        if n.endswith(":00") or n.endswith(".00"):
            found.add(n[:-3])
    return found


def unsupported_numbers(answer_text, context_text):
    """Numbers or times in the answer that appear nowhere in what the AI was given (= invented)."""
    allowed = _number_set(context_text)
    return [n for n in _NUMBER.findall(answer_text or "") if n not in allowed]


def quoted_answer(question, hits, answer_text=""):
    """Safe fallback: the 1-2 sentences from the best passages that best match the question, word for word.
    If the AI's answer had some numbers that ARE in the documents (e.g. "35%"), the sentence holding them wins:
    that is the sentence the AI was reading before it added something of its own."""
    if not hits:
        return ""
    q_words = set(_words(question))
    pool = best_hits(hits) or hits[:1]
    true_numbers = _number_set(answer_text) & _number_set(" ".join(h["text"] for h in pool)) if answer_text else set()
    candidates = []
    for rank, h in enumerate(pool):
        for unit in _units(h["text"]):
            if len(unit) < 4:
                continue
            score = len(q_words & set(_words(unit))) + 3 * len(true_numbers & set(_NUMBER.findall(unit)))
            candidates.append((score, -rank, unit))
    if not candidates:
        return " ".join(hits[0]["text"].split())[:300]
    candidates.sort(key=lambda c: (-c[0], -c[1]))
    best = candidates[0][0]
    picked = [c[2] for c in candidates[:2] if c[0] > 0 and c[0] >= best * 0.6] or [candidates[0][2]]
    picked = [_LIST_MARK.sub("", u, count=1) for u in picked]   # "8) For a pass ..." -> "For a pass ..."
    return " ".join(u if u.endswith((".", "?", "!")) else u + "." for u in picked)


# A list number at the start of a quoted rule: "8) ", "(iii) ", "b) ", "12. " (not "1.5 hours": needs a space)
_LIST_MARK = re.compile(r"^\(?(?:\d{1,2}|[a-z]|[ivx]{1,4})\)\s+|^\d{1,2}\.\s+(?=[A-Za-z(])")


# ---------- documents admin ----------

def save_upload(settings, name, data):
    name = safe_name(name)
    if not name:
        raise ValueError("Only PDF, TXT or MD files are allowed.")
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("File is empty or larger than 10 MB.")
    if name.lower().endswith(".pdf"):
        if not data.startswith(b"%PDF"):
            raise ValueError("This is not a real PDF file.")
        import io
        from pypdf import PdfReader
        try:
            if not PdfReader(io.BytesIO(data)).pages:
                raise ValueError("The PDF has no pages.")
        except ValueError:
            raise
        except Exception:
            raise ValueError("The PDF could not be read.")
    else:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Text files must be UTF-8.")
    (documents_dir(settings) / name).write_bytes(data)
    rebuild(settings, wait=True)
    return name


def delete_document(settings, name):
    name = safe_name(name)
    path = documents_dir(settings) / name if name else None
    if not path or not path.is_file():
        return False
    path.unlink()
    rebuild(settings, wait=True)
    return True


def document_path(settings, name):
    name = safe_name(name)
    path = documents_dir(settings) / name if name else None
    return path if path and path.is_file() else None


# ---------- who is in charge of each document (staff areas) ----------

def _save_json(path, data, **dump_options):
    """Writes a new file first, then swaps it in: a crash mid-save never leaves half a file."""
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, **dump_options), encoding="utf-8")
    os.replace(temp, path)


def _areas_file(settings):
    return BASE_DIR / f"document_areas_{theme_name(settings)}.json"


def document_areas(settings):
    """{file name: area}. A document with no area is the Admin's (the built-in fact sheet always is)."""
    try:
        data = json.loads(_areas_file(settings).read_text(encoding="utf-8")) if _areas_file(settings).exists() else {}
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def set_document_area(settings, name, area):
    with _lock:
        data = document_areas(settings)
        if area:
            data[name] = area
        else:
            data.pop(name, None)
        if data:
            _save_json(_areas_file(settings), data, indent=1)
        elif _areas_file(settings).exists():
            _areas_file(settings).unlink()      # nothing handed to anyone: no file left behind


# ---------- questions Bella could not answer ----------

def _unanswered_file(settings):
    return BASE_DIR / f"unanswered_{theme_name(settings)}.json"


_quiet = threading.local()   # set while the accuracy test runs, so test questions never reach the office's list


class unanswered_log_paused:
    def __enter__(self):
        _quiet.on = True

    def __exit__(self, *exc):
        _quiet.on = False


def log_unanswered(settings, question):
    if getattr(_quiet, "on", False):
        return
    path = _unanswered_file(settings)
    with _lock:
        try:
            items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        except (ValueError, OSError):
            items = []
        items.insert(0, {"question": " ".join(question.split())[:300], "time": time.strftime("%d %b %I:%M %p")})
        try:
            _save_json(path, items[:200], indent=1)
        except OSError:
            pass


def list_unanswered(settings):
    path = _unanswered_file(settings)
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    except (ValueError, OSError):
        return []


def remove_unanswered(settings, question):
    """The office answered this question: every copy of it leaves the list (same words, any capitals or spaces)."""
    key = " ".join((question or "").lower().split())
    path = _unanswered_file(settings)
    with _lock:
        items = list_unanswered(settings)
        kept = [q for q in items if " ".join(q.get("question", "").lower().split()) != key]
        if len(kept) != len(items):
            try:
                _save_json(path, kept, indent=1)
            except OSError:
                pass
    return len(items) - len(kept)


def clear_unanswered(settings):
    path = _unanswered_file(settings)
    if path.exists():
        path.unlink()
