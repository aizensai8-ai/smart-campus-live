"""
ask.py - "Ask Bella", the help desk of Smart Campus Live.

When someone types or says a question, this file collects:
  1. the live crowd numbers for every place (from the cameras),
  2. each place's usual quietest / busiest hour (from history.py),
  3. the college's or hospital's own information (info_file in settings),
then asks an AI to answer in English:
  - Privacy mode ON: a small AI running on THIS laptop through Ollama. Nothing leaves the laptop.
  - Privacy mode OFF: Gemini (online), falling back automatically to Ollama on any limit,
    timeout, or connection error (with a 2-minute cooldown).
"""

import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

import history
import latest_facts
import floor_map
import notices
import planner
import rag

BASE_DIR = Path(__file__).resolve().parent

# Words that mean the same thing as a section's topic, so "food" finds the CANTEEN section, etc.
SAME_MEANING = {
    "canteen": "canteen cafeteria food eat lunch snack tea coffee meal hungry stationery stationary",
    "library": "library book books read study borrow return digital journal",
    "transport": "transport bus buses route pickup travel kgf bangarpet mulbagal malur chintamani whitefield hosakote narsapura srinivasapura",
    "placements": "placement placements job jobs company companies recruit recruiter salary package internship training",
    "sports": "sports sport ground cricket football volleyball kabaddi throwball chess carrom yoga play game",
    "hostel": "hostel stay room mess warden",
    "contact": "contact phone number call email fee fees pay payment office bank",
    "medical": "medical doctor sick health emergency ambulance first aid",
    "timings": "time timing timings start reach late lunch break",
    "finding": "where location floor block building office principal hod department lab seminar auditorium xerox photocopy print way stationery stationary",
    # Hospital theme
    "opd": "opd outpatient consultation doctor appointment checkup",
    "doctors": "doctor doctors specialist timing timings available consultant",
    "pharmacy": "pharmacy medicine medicines medical shop chemist prescription tablet tablets",
    "visiting": "visiting visitor visitors visit hours patient ward",
    "emergency": "emergency casualty accident ambulance urgent",
    "billing": "billing bill fees pay payment insurance cashless counter",
    "departments": "department departments ward wards floor wing lab laboratory scan xray x-ray",
}
PLAN_ZONE_EXTRA_WORDS = {
    "canteen": "canteen cafeteria food eat lunch snack tea coffee meal hungry",
    "library": "library book books read study borrow return",
    "opd": "opd outpatient consultation doctor checkup appointment",
    "pharmacy": "pharmacy medicine medicines prescription tablet tablets chemist",
}
STRICT_PLAN_PHRASES = (
    "plan my visit", "plan visit", "visit plan", "best order", "what order", "which first", "fastest way", "errands",
)
PLAN_TRIGGER_PHRASES = STRICT_PLAN_PHRASES + (
    "i need to", "i have to", "i want to", "need to visit", "want to visit",
)
PLAN_ACTION_WORDS = ("pay", "return", "borrow", "get", "eat", "lunch", "buy", "grab", "visit", "see", "consult", "register", "take")
FAQ_ONLY_RE = re.compile(r"\b(what are|what is|when does|when do|timings?|hours|where is|routes?|rules?)\b")
STOP_WORDS = set(
    "the a an is are was were be been being to of in on at for and or but if as by from with into onto over under "
    "after before between out off up down all both each few more most other some such than then too very just also "
    "what when where which who whom whose why how does do did done can could will would should shall may might must "
    "i my me we our us you your he his him she her it its they them their this that these those there here any about "
    "tell please now new has have had not yes no one two three get got".split()
)

GEMINI_COOLDOWN_SECONDS = 120
ANSWER_CACHE_TTL_SECONDS = 4.0
_cooldown_lock = threading.Lock()
_cache_lock = threading.Lock()
_gemini_paused_until = 0.0
_cloud_bytes_sent = 0
_answer_cache = {}       # cache_key -> (expires_at_monotonic, response_dict)
_inflight_requests = {}  # cache_key -> threading.Event for single-flight coalescing


def clear_answer_cache():
    """Clears in-memory Q&A TTL cache (used by tests or forced refreshes)."""
    with _cache_lock:
        _answer_cache.clear()


def add_cloud_bytes(text):
    global _cloud_bytes_sent
    if text:
        with _cooldown_lock:
            _cloud_bytes_sent += len(text.encode("utf-8"))


def cloud_bytes_sent():
    with _cooldown_lock:
        return _cloud_bytes_sent


def is_gemini_paused():
    with _cooldown_lock:
        return time.time() < _gemini_paused_until


def pause_gemini():
    global _gemini_paused_until
    with _cooldown_lock:
        _gemini_paused_until = time.time() + GEMINI_COOLDOWN_SECONDS


def is_limit_error(error):
    msg = str(error).lower()
    return "429" in msg or "resource_exhausted" in msg or "quota" in msg or "rate limit" in msg


ALERT_VERBS = ("tell me when", "let me know when", "notify", "alert", "remind", "ping me", "inform me")
QUIET_WORDS = ("quiet", "not busy", "less crowded", "free", "empty", "crowd drops", "below 30")
ZONE_ALIASES = {
    "library": ("library",),
    "canteen": ("canteen", "cafeteria"),
    "opd": ("opd",),
    "pharmacy": ("pharmacy", "chemist", "medicine"),
}


def detect_watch_intent(question, zones):
    """Returns zone_id if the user is asking to be alerted when a place becomes quiet."""
    low = (question or "").lower()
    usual_time = re.search(r"\b(quietest|busiest|least busy|least crowded)\b", low)   # "when is it quietest?" = usual hours
    wants_alert = (
        any(v in low for v in ALERT_VERBS) and any(q in low for q in QUIET_WORDS)
    ) or ("when" in low and not usual_time and any(q in low for q in QUIET_WORDS)) or ("quiet" in low and "alert" in low)
    if not wants_alert:
        return None
    for zid, zone in zones.items():
        aliases = set(ZONE_ALIASES.get(zid.lower(), ())) | {zid.lower(), zone.status()["name"].lower()}
        if any(a in low for a in aliases):
            return zid
    if len(zones) == 1:
        return next(iter(zones))
    return None


def info_file(settings):
    return BASE_DIR / settings.get("info_file", "campus_info.txt")


def info_sections(settings):
    """Splits the info file into sections. A section starts at a line whose title is in CAPITALS."""
    path = info_file(settings)
    if not path.exists():
        return []
    sections, title, lines = [], "", []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        head = stripped.split("(")[0].strip()                # e.g. "LIBRARY (Central Library)" -> "LIBRARY"
        is_heading = bool(head) and not stripped.startswith("-") and head == head.upper() and any(c.isalpha() for c in head)
        if is_heading:
            if lines:
                sections.append((title, "\n".join(lines)))
            title, lines = stripped, [line]
        elif stripped:
            lines.append(line)
    if lines:
        sections.append((title, "\n".join(lines)))
    return sections


def relevant_info(question, settings, how_many=2):
    """Picks only the sections that match the question, so the on-laptop AI reads less and answers faster."""
    words = {w.strip("?.,!'\"").lower() for w in question.split()}
    words = {w for w in words if len(w) > 2 and w not in STOP_WORDS}
    scored = []
    for title, text in info_sections(settings):
        section_words = set(text.lower().replace(",", " ").replace(".", " ").replace(":", " ").split())
        for topic, extra in SAME_MEANING.items():
            if topic in title.lower() or topic[:5] in title.lower():
                section_words |= set(extra.split())
        score = len(words & section_words)
        if any(w in title.lower() for w in words):
            score += 5
        scored.append((score, title, text))
    ranked = [item for item in sorted(scored, key=lambda x: -x[0]) if item[0] > 0]
    if ranked:
        title_hits = sum(1 for score, title, text in ranked if score >= 5)
        limit = 1 if title_hits == 1 else how_many           # Single clear topic match: send only that 1 section
        picked = [text for score, title, text in ranked[:limit]]
    else:                                                       # Nothing matched: give the general sections
        picked = [text for score, title, text in scored[:2]]
    return "\n\n".join(picked)


LEVEL_WORDS = {"low": "not busy", "medium": "getting busy", "high": "crowded", "offline": "camera offline"}


def live_crowd_text(zones):
    """Turns the live numbers and history into plain sentences the AI can read."""
    lines = []
    for zone in zones.values():
        s = zone.status()
        if not s["online"]:
            lines.append(f"- {s['name']}: camera offline right now, no live count")
        elif s.get("spot_mode"):
            state = "Occupied" if s["count"] > 0 else "Available / Empty"
            lines.append(f"- {s['name']}: {state} (for {s.get('spot_minutes', 0)} min)")
        else:
            lines.append(f"- {s['name']}: {s['count']} of {s['capacity']} people "
                         f"({s['percent']}% full, {LEVEL_WORDS[s['level']]})")
        past = history.summary(s["id"], s["capacity"], 3)
        if past["quietest"]:
            lines.append(f"  (usually quietest around {past['quietest']}, busiest around {past['busiest']})")
    return "\n".join(lines)


def ask_local_ai(prompt, settings, max_words=None):
    """Asks the small AI running on this laptop (Ollama). Nothing leaves the laptop."""
    options = {"temperature": 0, "seed": 7}     # Same question = same answer every time (no surprises in a demo)
    if max_words:
        options["num_predict"] = int(max_words * 2)
    body = json.dumps({
        "model": settings.get("local_model", "qwen3.5:2b-q4_K_M"),
        "messages": [{"role": "user", "content": prompt}],
        "think": False,                      # Short help-desk answers: skip long "thinking"
        "stream": False,
        "keep_alive": "2h",                  # Ollama normally unloads after 5 idle minutes; reloading made answers slow
        "options": options,
    }).encode("utf-8")
    request = urllib.request.Request(settings.get("ollama_url", "http://127.0.0.1:11434") + "/api/chat",
                                     data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=25) as response:   # Never hang "Thinking..." forever if Ollama stalls
        return json.loads(response.read())["message"]["content"]


REWRITE_BELOW = 0.60   # a clear question's best passage scores 0.66-0.96; loose ones that miss score below this
UNDERSTAND_PROMPT = """A student asked the college help desk a question, often loosely or by voice.
Rewrite it as ONE clear question in the official words used by college documents and VTU exam rules
(CIE = internal marks, SEE = semester end exam). Keep it short (under 15 words). Keep names and places. Do not answer it.

Student: will they let me into the final exam
Official: What attendance and CIE marks are needed to be eligible to appear for the SEE?
Student: how much do I need to score to clear a paper
Official: What are the minimum marks needed to pass a course in CIE and SEE?
Student: who runs this place
Official: Who is the Principal of the college?
Student: I'm hungry where do I go
Official: Where is the canteen and when is it open?
Student: can I skip class and go home early
Official: What are the rules for leaving campus during class hours?
Student: is the gym free for us
Official: Is there a gym for students?
Student: are jeans ok on campus
Official: What is the dress code for students?

Student: {question}
Official:"""
_understood = {}


def understand_question(question, settings):
    """Spoken questions are loose ("what's the condition for attending exam", "who is the boss here").
    The laptop AI turns them into the official words the documents use, so the search finds the right page.
    Returns "" if the AI is not reachable (the search then uses the question as it is)."""
    key = (question.strip().lower(), settings.get("local_model", ""))
    if key in _understood:
        return _understood[key]
    try:
        text = ask_local_ai(UNDERSTAND_PROMPT.format(question=question.strip()), settings, max_words=20) or ""
    except Exception:
        return ""
    text = text.strip().splitlines()[0].strip().strip('"').strip() if text.strip() else ""
    if rag.is_not_found(text) or len(text) > 160:
        text = ""
    if len(_understood) > 500:
        _understood.clear()
    _understood[key] = text
    return text


def warm_up(settings):
    """At start-up, in the background: loads the laptop AI and the meaning-search model into memory, so the
    first student question is as fast as the rest. Nothing leaves the laptop."""
    def work():
        try:
            ask_local_ai("Reply with one word: ready", settings)
            rag._embed(["warm up"], settings, "query")
            print("[Bella] Laptop AI warmed up and kept loaded.")
        except Exception as error:
            print(f"[Bella] Laptop AI not ready yet ({type(error).__name__}) - is Ollama running?")

    threading.Thread(target=work, name="ai-warm-up", daemon=True).start()


def ask_gemini(prompt, key, settings):
    """Asks Gemini online. Only the prompt text (question + head-counts + campus info) is sent."""
    from google import genai
    from google.genai import types
    # Wait at most 25 seconds with no retries so limit errors fall back offline right away
    add_cloud_bytes(prompt)
    client = genai.Client(
        api_key=key,
        http_options=types.HttpOptions(
            timeout=25_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
    response = client.models.generate_content(
        model=settings.get("gemini_model", "gemini-3.5-flash-lite"),
        contents=prompt,
        config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)),
    )
    return response.text


def _mentions_zone(question, zones):
    low = (question or "").lower()
    for zid, zone in zones.items():
        if zid.lower() in low or zone.status()["name"].lower() in low:
            return True
    return False


def _build_prompt(question, zones, settings, campus_info, detected_watch=None, notice_first=False, is_local=False,
                  crowd=True):
    assistant_name = settings.get("assistant_name", "Bella")
    site_name = settings.get("site_name", "Smart Campus Live")
    desk = "reception" if "hospital" in site_name.lower() else "front office"
    zone_ids = ", ".join(zones.keys()) if zones else "none"

    if detected_watch and detected_watch in zones:
        zname = zones[detected_watch].status()["name"]
        alert_rule = f"- Quiet alert for {zname} is already set. Confirm in 1 friendly sentence."
    else:
        alert_rule = (f'- If asked "is X busy?", give the live count and usual quietest hour. '
                      f'If asked to be alerted when quiet, start reply with [ALERT:zone_id] from ({zone_ids}).')

    related_notices = notice_first or _notice_overlaps(question)
    notice_lines = "\n".join(f"- {n['text']}" for n in _notices_for(question)) or "(none posted today)"
    notices_block = f"Today's live staff notices:\n{notice_lines if related_notices else 'None related'}"
    include_crowd = crowd and ((not notice_first) or _mentions_zone(question, zones))
    crowd_text = live_crowd_text(zones) if include_crowd else "None"

    if is_local:
        # Not a crowd question: leave the crowd box out completely, or the small AI comments on it ("no one is here")
        crowd_block = f"\nLIVE CROWD NUMBERS (right now):\n{crowd_text}\n" if include_crowd else ""
        latest_rule = (f"\n   A fact marked ({latest_facts.DOC_NAME}, ...) is the newest: if it disagrees with another "
                       f"passage, use it." if f"({latest_facts.DOC_NAME}, " in campus_info else "")
        return f"""You are {assistant_name}, the help desk for {site_name}.

QUESTION TO ANSWER: {question}
TODAY IS: {time.strftime("%A, %d %B %Y")}
{crowd_block}
FACTS & NOTICES:
{notices_block}
{campus_info}

RULES (follow strictly):
1. Answer ONLY using the {"LIVE CROWD NUMBERS and " if include_crowd else ""}FACTS & NOTICES above. Facts are numbered passages from college documents.{latest_rule}
2. If the answer is NOT in the facts above, say exactly: "I could not find this in the college documents. Please ask the {desk}."
3. NEVER guess, invent, or say "check online" or "visit the website". Copy numbers and times exactly; never add any that are not in the facts.
4. For medical emergencies, tell them to go to Emergency or call 108 / 112 immediately.
{alert_rule}
5. Reply in 1 short, complete English sentence in your own words that answers exactly what was asked, nothing extra. Give ONLY the one fact that was asked for: never add totals, other years or other numbers. Do not copy whole lines from the facts. Do not mention your name unless asked.
   Example: Question: When does the library open? Answer: The library opens at 9:00 AM.

Question: {question}
Answer:"""

    # Online mode (Gemini) retains full context
    latest_rule = (f" Facts marked ({latest_facts.DOC_NAME}, ...) are the newest and override other Facts."
                   if f"({latest_facts.DOC_NAME}, " in campus_info else "")
    context_block = f"Live crowd right now ({time.strftime('%A %I:%M %p')}):\n{crowd_text}\n\nFacts:\n{campus_info}\n\n{notices_block}"
    return f"""You are {assistant_name}, the help desk for {site_name}.

{context_block}

Rules (follow strictly):
1. Answer ONLY from Live crowd, Today's live staff notices, and Facts above (numbered passages from college documents). If the answer is missing, say exactly: "I could not find this in the college documents. Please ask the {desk}." Never guess or say "check online".
2. Permanent notices override Facts. Temporary notices apply only to that day.{latest_rule}
3. For medical emergencies, tell them to go to Emergency or call 108 / 112 immediately.
{alert_rule}
4. Reply in 1 or 2 short, direct sentences.

Question: {question}"""


def _extract_watch_zone(text, detected_zone, zones):
    match = re.search(r"\[ALERT:([a-zA-Z0-9_-]+)\]", text or "")
    ai_zone = match.group(1) if match and match.group(1) in zones else None
    clean = re.sub(r"\[ALERT:[^\]]*\]\s*", "", text or "").strip()
    watch = detected_zone or ai_zone
    return clean, watch


TODAY_REASON_WORDS = ("today", "why", "late", "delay", "delayed", "early", "change", "changed", "cancel", "cancelled", "happening", "gathered", "so many people", "rush", "crowd", "crowded", "busy")


NORMAL_WORDS = ("normal", "normally", "usual", "usually", "general", "generally", "regular", "regularly", "everyday", "every day", "always", "standard")
TEMPORARY_NOTICE_WORDS = ("today", "tomorrow", "tonight", "this morning", "this afternoon", "this evening")
STATIC_DETAIL_WORDS = ("routes", "route", "pickup", "address", "phone", "number", "email", "website", "syllabus", "volumes", "titles", "borrow")
NOTICE_IGNORE_WORDS = STOP_WORDS | {"college", "campus", "time", "timings", "timing", "open", "opens", "close", "closes", "closed", "day", "days", "sir", "madam", "mam"}


def _is_temporary_notice(text):
    low = (text or "").lower()
    if any(word in low for word in TEMPORARY_NOTICE_WORDS):
        return True
    return bool(re.search(r"\b\d{1,2}(st|nd|rd|th)\b", low))


def _notice_tokens(text):
    tokens = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
    expanded = set(tokens)
    for tok in tokens:
        if len(tok) >= 4 and tok.endswith("es"):
            expanded.add(tok[:-2])
        if len(tok) >= 4 and tok.endswith("s"):
            expanded.add(tok[:-1])
    return expanded


def _notices_for(question):
    """Today's staff notices that may answer this question. A "normally / usually" question never gets a today-only
    notice (given "Bus 3 leaves at 5 PM today only", the AI answered "Bus 3 normally leaves at 5 PM today only").
    A notice about another numbered thing is left out too: shown "Bus 3 leaves at 5 PM today only" for "When does
    bus 5 leave?", the AI made up "Bus 5 leaves at 12:00 PM today only"."""
    items = [n for n in notices.list_notices() if n.get("text", "").strip()]
    if any(word in (question or "").lower() for word in NORMAL_WORDS):
        items = [n for n in items if not _is_temporary_notice(n["text"])]
    asked = _subjects(question)
    if asked:
        items = [n for n in items if not _subjects(n["text"]) or asked & _subjects(n["text"])]
    return items


def _with_notice_citation(answer_text, cites, question=""):
    """If the answer came from a staff notice, cite that notice (with its posting time) instead of
    a document that only shares a word or two with the answer."""
    answer_words = set(rag._words(answer_text))
    answer_numbers = rag._number_set(answer_text)
    best, best_words, best_score = None, 0, 0
    for item in _notices_for(question):
        text = item.get("text", "")
        shared = len(answer_words & set(rag._words(text)))
        score = shared + 2 * len(answer_numbers & rag._number_set(text))   # a shared time like 4:30 counts double
        if score > best_score:
            best, best_words, best_score = item, shared, score
    if not best or best_score < 3:
        return cites
    notice_cite = {"label": "Staff notice, posted " + best.get("time", "today"), "notice": True,
                   "snippet": best.get("text", "")[:280]}
    stronger_docs = [c for c in cites if c.get("match", 0) > best_words]
    return [notice_cite] + stronger_docs


def _notice_overlaps(question):
    """True when the question shares a real word with any staff notice (so unrelated notices stay out)."""
    items = _notices_for(question)
    if not items:
        return False
    q_tokens = _notice_tokens(question)
    notice_tokens = _notice_tokens(" ".join(item.get("text", "") for item in items))
    return any(len(w) >= 3 and w not in NOTICE_IGNORE_WORDS and w in notice_tokens for w in q_tokens)


def _asks_about_today_notice(question):
    low = (question or "").lower()
    items = _notices_for(question)
    if not items:
        return False
    asking_normal = any(word in low for word in NORMAL_WORDS)
    if asking_normal:
        # Temporary "today/tomorrow/date" notices must NOT hide normal Facts when asked what's usual/normal
        items = [item for item in items if not _is_temporary_notice(item.get("text", ""))]
        if not items:
            return False
    elif any(word in low for word in TODAY_REASON_WORDS):
        return True
    q_tokens = _notice_tokens(low)
    if any(w in STATIC_DETAIL_WORDS for w in q_tokens):
        return False
    notice_tokens = _notice_tokens(" ".join(item.get("text", "") for item in items))
    return any(len(w) >= 3 and w not in NOTICE_IGNORE_WORDS and w in notice_tokens for w in q_tokens)


def match_visit_places(question, settings):
    """Matches visit places in the exact order they appear in the user's question."""
    low = (question or "").lower()
    places = planner.all_places(settings)
    hits = []
    for pid, cfg in places.items():
        terms = {pid.lower(), cfg.get("name", "").lower()}
        terms.update(PLAN_ZONE_EXTRA_WORDS.get(pid, "").split())
        terms.update(str(k).lower() for k in cfg.get("keywords", []))
        if pid in SAME_MEANING and pid not in PLAN_ZONE_EXTRA_WORDS:
            terms.update(SAME_MEANING[pid].split())
        earliest = None
        for term in terms:
            term = term.strip()
            if len(term) < 2:
                continue
            m = re.search(rf"\b{re.escape(term)}\b", low)
            if m and (earliest is None or m.start() < earliest):
                earliest = m.start()
        if earliest is not None:
            hits.append((earliest, pid))
    hits.sort(key=lambda item: item[0])
    return [pid for _, pid in hits]


def is_plan_request(question, matched_places):
    """Detects multi-stop visit planning requests while letting normal FAQ timings questions pass."""
    low = (question or "").lower()
    if any(phrase in low for phrase in STRICT_PLAN_PHRASES):
        return True
    if not matched_places:
        return False
    q_tokens = _notice_tokens(low)
    has_action = any(w in q_tokens for w in PLAN_ACTION_WORDS)
    if len(matched_places) == 1:
        return any(phrase in low for phrase in PLAN_TRIGGER_PHRASES) and not FAQ_ONLY_RE.search(low)
    if FAQ_ONLY_RE.search(low) and not (has_action or any(phrase in low for phrase in PLAN_TRIGGER_PHRASES)):
        return False
    return True


def _build_plan_phrase_prompt(question, plan, settings):
    assistant_name = settings.get("assistant_name", "Bella")
    return f"""You are {assistant_name}, a helpful campus/hospital desk assistant.
The planner already calculated the exact visit plan below.
Phrase this computed result cleanly in 1 or 2 short, friendly English sentences.
Rules: keep the exact stop order and numbers unchanged, do NOT invent extra times or stops, and do NOT start with your name.

Visitor said: {question}
Computed plan: {plan['summary_text']}"""


def _run_ai_prompt(online_prompt, local_prompt, privacy_mode, key, settings):
    """Dispatches a prompt through Privacy mode (local) or Gemini with automatic offline fallback."""
    assistant_name = settings.get("assistant_name", "Bella")
    text = source = note = None
    if privacy_mode:
        try:
            text = ask_local_ai(local_prompt, settings)
            source = "local"
        except Exception as error:
            print(f"[Ask {assistant_name}] on-laptop AI not reachable: {type(error).__name__}: {str(error)[:200]}")
        return text, source, note

    need_fallback = is_gemini_paused() or not key
    if not need_fallback:
        try:
            text = ask_gemini(online_prompt, key, settings)
            source = "gemini"
        except Exception as error:
            print(f"[Ask {assistant_name}] Gemini failed: {type(error).__name__}: {str(error)[:200]}")
            if is_limit_error(error):
                pause_gemini()
            need_fallback = True
    if need_fallback:
        note = "Online limit reached, answered offline." if key else "Gemini key missing, answered offline."
        try:
            text = ask_local_ai(local_prompt, settings)
            source = "local"
        except Exception as error:
            print(f"[Ask {assistant_name}] Offline fallback AI not reachable: {type(error).__name__}: {str(error)[:200]}")
    return text, source, note


def _format_plan_template(plan):
    """Formats the computed plan deterministically into the locked three-slot template."""
    stops = plan.get("stops") or []
    if not stops:
        return plan.get("summary_text", "")

    saved = float(plan.get("minutes_saved", 0.0))
    first_place = stops[0]["name"]
    reordered = bool(plan.get("reordered", False))
    if round(saved, 1) == 0 and not reordered:
        saved_note = "Your order is already fastest \u2014 0 min saved. I'll keep watching."
    elif round(saved, 1) == 0 and reordered:
        saved_note = f"I'm starting you at {first_place} first for a shorter wait \u2014 same total time."
    else:
        saved_note = f"{planner.fmt_num(saved)} min saved by visiting {first_place} first."

    order_note = "Plan: " + " \u2192 ".join(s["name"] for s in stops) + "."

    why_note = ""
    replanned = [
        s for s in stops
        if s.get("triggered_replan") and s.get("count_used") is not None and s.get("minutes_per_person", 0) > 0
    ]
    if replanned:
        w = replanned[0]
        why_note = (
            f"{w['name']}: {planner.fmt_num(w['count_used'])} people \u00d7 "
            f"{planner.fmt_num(w['minutes_per_person'])} min = {planner.fmt_num(w['wait_minutes'])} min wait."
        )

    parts = [saved_note, order_note]
    if why_note:
        parts.append(why_note)
    if plan.get("rule_notes"):
        parts.append(plan["rule_notes"][0])
    if plan.get("skipped_closed"):
        closed_txt = ", ".join(f"{c['name']} ({c['open_hours']})" for c in plan["skipped_closed"])
        parts.append(f"Skipped closed: {closed_txt}.")
    return " ".join(parts)


def _answer_plan(question, zones, settings, matched_places, privacy_mode=True, key=""):
    plan = planner.plan_visit(matched_places, zones, settings)
    plan["matched_places"] = matched_places

    if not plan["stops"] and not plan["skipped_closed"]:
        return {
            "answer": plan["summary_text"],
            "source": "planner",
            "plan": plan,
        }

    # Privacy mode always uses the fixed template (no Ollama/Gemini call); optional LLM phrasing is OFF by default.
    use_llm_phrasing = bool(settings.get("plan_llm_phrasing", False)) and not privacy_mode
    if not use_llm_phrasing:
        return {
            "answer": _format_plan_template(plan),
            "source": "planner",
            "plan": plan,
        }

    prompt = _build_plan_phrase_prompt(question, plan, settings)
    text, source, note = _run_ai_prompt(prompt, prompt, False, key, settings)
    if not text:
        text = _format_plan_template(plan)
        source = "planner"

    out = {"answer": text, "source": source, "plan": plan}
    if note:
        out["note"] = note
    return out


NOTICE_DOC_MIN = 0.75   # when today's notices match, add documents only if they match this strongly
CROWD_WORDS = ("busy", "crowd", "crowded", "quiet", "rush", "queue", "line", "wait", "waiting", "people",
               "empty", "free seat", "seats", "packed", "full right now", "least", "less crowded")
GREETINGS = ("hi", "hello", "hey", "hai", "namaste", "namaskara", "thanks", "thank you", "good morning",
             "good afternoon", "good evening", "ok", "okay", "bye")


def _asks_about_crowd(question):
    low = (question or "").lower()
    return any(re.search(rf"\b{re.escape(w)}\b", low) for w in CROWD_WORDS)


LIVE_STATUS_WORDS = ("busy", "crowd", "crowded", "rush", "packed", "full", "quiet", "empty", "quietest", "busiest")
# A crowd question that names no place ("is it crowded right now?", "how busy is the campus?", "which place is quiet?")
GENERAL_CROWD_RE = re.compile(r"\b(is it|it is|how busy|campus|anywhere|places?|which (?:one|area|spot)|quietest|busiest)\b")
HOURS_RE = re.compile(r"\b(timings?|hours|open|opens|opening|close|closes|closing|working)\b", re.I)


def _live_status_answer(question, zones, detected_watch):
    """ "Is the Library busy right now?" is answered straight from the camera count, in a fixed sentence.
    The small AI used to say odd things like "2 of 5 people full, making it busy around 11 AM"."""
    if detected_watch or not zones:
        return None
    low = (question or "").lower()
    if not (any(re.search(rf"\b{w}\b", low) for w in LIVE_STATUS_WORDS) or "how many people" in low):
        return None
    named = [zone for zid, zone in zones.items() if zid.lower() in low or zone.status()["name"].lower() in low]
    if not named and GENERAL_CROWD_RE.search(low):
        return _all_places_answer(zones)
    if len(named) != 1:
        return None
    s = named[0].status()
    if not s["online"]:
        text = f"The {s['name']} camera is offline right now, so I have no live count."
    elif s.get("spot_mode"):
        text = f"{s['name']} is {'occupied' if s['count'] > 0 else 'free'} right now."
    else:
        verb, people = ("is", "person") if s["count"] == 1 else ("are", "people")
        text = (f"There {verb} {s['count']} {people} in the {s['name']} right now, {s['percent']}% of its capacity "
                f"of {s['capacity']}, so it is {LEVEL_WORDS[s['level']]}.")
    # Usual hours only from college hours (8 AM - 5 PM): a camera left running at night must not say "quietest at 12 AM"
    usual = {h: c for h, c in history.usual_hourly_counts(s["id"], days=7, min_samples=5).items() if 8 <= h <= 16}
    if len(usual) >= 2:
        quiet, busy = min(usual, key=usual.get), max(usual, key=usual.get)
        text += (f" It is usually quietest around {history._hour_label(quiet)} "
                 f"and busiest around {history._hour_label(busy)}.")
    return {"answer": text, "source": "live",
            "citations": [{"label": "Live camera count, " + time.strftime("%I:%M %p").lstrip("0"), "live": True}]}


def _watch_answer(zone_id, zones):
    """ "Tell me when the Library is quiet": the alert is set from the question alone, so the reply is a fixed sentence
    with the same rule the alert uses (below 30% for 15 seconds, static/smart_wait.js). The small AI added made-up
    lines like "far below its usual quietest time of 7 PM"."""
    if not zone_id or zone_id not in zones:
        return None
    s = zones[zone_id].status()
    text = f"Okay, I will alert you when the {s['name']} stays quiet (below 30%) for 15 seconds."
    if s["online"] and not s.get("spot_mode"):
        text += f" Right now it is {s['percent']}% full."
    elif not s["online"]:
        text += " Its camera is offline right now, so the alert waits until it is back."
    return {"answer": text, "source": "live", "watch_zone": zone_id, "watch_zone_name": s["name"],
            "citations": [{"label": "Live camera count, " + time.strftime("%I:%M %p").lstrip("0"), "live": True}]}


def _all_places_answer(zones):
    """ "Is it crowded right now?" / "Which place is quiet?" (no place named): every camera place in one fixed line.
    The small AI called a 20%-full Library "moderately busy" and made up "usually quietest around 7 PM"."""
    parts, online = [], []
    for zone in zones.values():
        s = zone.status()
        if not s["online"]:
            parts.append(f"{s['name']}: camera offline")
        elif s.get("spot_mode"):
            parts.append(f"{s['name']}: {'occupied' if s['count'] > 0 else 'free'}")
        else:
            people = "person" if s["count"] == 1 else "people"
            parts.append(f"{s['name']}: {s['count']} {people}, {s['percent']}% full, {LEVEL_WORDS[s['level']]}")
            online.append(s)
    text = "Right now: " + ". ".join(parts) + "."
    if len(online) >= 2:
        quiet = min(online, key=lambda s: s["percent"])
        text += f" Quietest right now: the {quiet['name']}."
    return {"answer": text, "source": "live",
            "citations": [{"label": "Live camera count, " + time.strftime("%I:%M %p").lstrip("0"), "live": True}]}


def _crowd_intent(low):
    """(asks how busy now, asks the usual quiet/busy time, asks for a quiet alert) for a lower-case question."""
    asks_status = any(re.search(rf"\b{w}\b", low) for w in LIVE_STATUS_WORDS) or "how many people" in low
    usual_time = re.search(r"\b(quietest|busiest|least busy|least crowded)\b", low)
    asks_alert = (any(v in low for v in ALERT_VERBS) and any(q in low for q in QUIET_WORDS)) or \
                 ("when" in low and not usual_time and any(q in low for q in QUIET_WORDS))
    return asks_status, usual_time, asks_alert


def _named_places(low, places):
    """Names of the places (settings "zones" or "visit_places") the question mentions by id, name or alias."""
    named = []
    for z in places:
        zid, name = str(z.get("id", "")).lower(), str(z.get("name", ""))
        words = set(ZONE_ALIASES.get(zid, ())) | {zid, name.lower()}
        if any(re.search(rf"\b{re.escape(w)}\b", low) for w in words if w):
            named.append(name)
    return named


def _no_camera_answer(question, settings):
    """ "Is the canteen busy?" when the canteen has no camera (a visit place only): an honest fixed sentence.
    Sent to the small AI it said "not in the college documents" and put the question on the office's list."""
    low = (question or "").lower()
    asks_status, usual_time, asks_alert = _crowd_intent(low)
    if not (asks_status or asks_alert) or _named_places(low, settings.get("zones") or []):
        return None
    named = _named_places(low, settings.get("visit_places") or [])
    if len(named) != 1:
        return None
    cameras = [str(z.get("name", "")) for z in settings.get("zones") or [] if z.get("name")]
    live = f" Live counts are only for: {', '.join(cameras)}." if cameras else ""
    return {"answer": f"The {named[0]} has no camera, so I can't tell how busy it is.{live}",
            "source": "rules", "citations": []}


def _live_parked_answer(question, settings):
    """Live crowd PARKED ("live_crowd": false, no cameras): "Is the Library busy?" or "Tell me when the Library is
    quiet" must get an honest fixed sentence. Sent to the small AI, it answered with an exam rule."""
    low = (question or "").lower()
    asks_status, usual_time, asks_alert = _crowd_intent(low)
    if not (asks_status or asks_alert):
        return None
    named = _named_places(low, settings.get("zones") or [])
    if not named and asks_status and GENERAL_CROWD_RE.search(low):
        return {"answer": "I can't tell how busy places are right now: live crowd counting is switched off on this "
                          "dashboard, so no camera is counting.", "source": "rules", "citations": []}
    if len(named) != 1:
        return None
    name = named[0]
    what = (f"set a quiet alert for the {name}" if asks_alert else
            f"say when the {name} is usually quiet or busy" if usual_time else f"tell how busy the {name} is right now")
    return {"answer": f"I can't {what}: live crowd counting is switched off on this dashboard, so no camera is "
                      f"counting. Please check at the {name} itself.", "source": "rules", "citations": []}


def _room_answer(question, settings):
    """ "Where is Lab 208?" is answered straight from the room list (campus_map.json), in a fixed sentence, with a
    "Show on map" chip. No AI: it cannot invent a floor, and it works the same by voice and in both modes."""
    data = floor_map.load(settings)
    found = floor_map.find(question, data)
    if not found:
        return None
    name, floor = found["room"]["name"], data["floors"][found["floor"]]
    return {"answer": floor_map.answer_text(found, data), "source": "map",
            "citations": [{"label": f"Show on map · {name}, {floor['name']}", "map": True, "room": name}]}


def _place_answer(question, settings):
    """ "Where is the library / canteen / parking?" answered from the campus sketch (campus_map.json), in a fixed
    sentence, with a "Show on map" chip that opens the campus map with the route from the Main Gate. Same idea as
    rooms: the small AI wrote things like "park your bike in areas with purified drinking water" from the documents.
    Questions that ask more than where ("library timings") are not matched and still go to the documents."""
    data = floor_map.load(settings)
    place = floor_map.find_place(question, data) if data else None
    if not place:
        return None
    return {"answer": floor_map.place_text(place), "source": "map",
            "citations": [{"label": f"Show on map · {place['name']}, Campus", "map": True, "room": place["name"]}]}


def _desk(settings):
    return "reception" if "hospital" in settings.get("site_name", "").lower() else "front office"


# Said after "I could not find this...": the question really is on the office's Admin page (step 4), where staff can
# type the answer, and Bella uses it from the next question on
PASSED_ON = "I've passed your question to the office, so I can answer it next time."


def _not_found_answer(question, settings):
    low = re.sub(r"[^a-z ]", "", (question or "").lower()).strip()
    if low in GREETINGS:
        name = settings.get("assistant_name", "Bella")
        return {"answer": f"Hi! I'm {name}. Ask me about admissions, exams, fees, placements, "
                          f"or how busy a place is right now.", "source": "rules", "citations": []}
    rag.log_unanswered(settings, question)
    return {"answer": rag.NOT_FOUND.format(desk=_desk(settings)) + " " + PASSED_ON, "source": "documents",
            "citations": [], "not_found": True}


# ---------- Latest facts (typed by staff on the Admin page) ----------
# Words that only say "now / latest / the name of": a question made of these plus the fact's own words is fully
# answered by the fact ("Who is the CURRENT principal?" -> the Principal fact)
FACT_FILLER = {"current", "currently", "present", "presently", "now", "today", "latest", "new", "newest", "recent",
               "recently", "updated", "update", "still", "actually", "name", "institute", "total", "number",
               "right", "give", "show", "list", "all", "our"}


def _fact_question_words(question):
    """The question's real words, with student wording put in official words first ("head of the college" ->
    "Principal", the same list the document search uses), minus the "now / latest" filler words."""
    text, official = question or "", []
    for pattern, words in rag._STUDENT_WORDS:
        if pattern.search(text):
            text = pattern.sub(" ", text)
            official.append(words)
    return set(rag._words(text + " " + " ".join(official))) - FACT_FILLER


PERSON_RE = re.compile(r"\b(?:Dr|Prof|Mr|Mrs|Ms|Smt|Sri|Shri)\b\.?\s+[A-Z]")


def _fact_reply(hit, extra=""):
    cite = {"label": latest_facts.cite_label(hit["section"], hit["updated"], hit.get("answer")),
            "latest": True, "snippet": hit["fact_text"][:280]}
    return {"answer": (_ended(hit["fact_text"]) + extra) if extra else hit["fact_text"], "source": "latest",
            "citations": [cite]}


def _latest_fact_answer(question, hits, settings):
    """Staff "latest facts" are answered word for word, never by the AI, so an old document can't replace them:
    1. The fact covers every real word of the question -> the fact is the answer. When two facts cover it
       ("Principal" and "Office holders" both name the principal), the one whose TOPIC the question names wins.
    2. The question names the topic of a fact that names a PERSON ("principal"), but asks more ("...and his
       qualification?") -> the fact, plus "ask the front office" for the rest. The old pages describe the
       previous office holder: given both, the small AI put the new name next to the old principal's degrees.
    Anything else ("What is the principal's email?" with no person-fact topic named... or a timings fact asked
    about Sundays) goes the normal way, with the fact shown to the AI first and marked as the newest."""
    q_words = _fact_question_words(question)
    if not q_words:
        return None
    latest = [h for h in hits if h.get("latest")]
    covering = [h for h in latest if q_words <= set(rag._words(h["text"]))]
    if covering:
        return _fact_reply(max(covering, key=lambda h: (set(rag._words(h["section"])) <= q_words, h["score"])))
    for hit in latest:
        if set(rag._words(hit["section"])) <= q_words and PERSON_RE.search(hit["fact_text"]):
            return _fact_reply(hit, f" I don't have newer details than this, so for anything else please ask the "
                                    f"{_desk(settings)}.")
    return None


# "Bus 3", "Room 101", "Lab no. 4": a name plus a number names ONE thing (a time like "at 4:30 PM" is not one)
SUBJECT_RE = re.compile(r"\b([a-z]{2,})\s*(?:no\.?\s*|number\s*|#\s*)?(\d{1,4}[a-z]?)\b(?![:.]\d)(?!\s*[ap]\.?m\b)", re.I)
SAME_THING_SKIP = NOTICE_IGNORE_WORDS | {"today", "tomorrow", "tonight", "only", "morning", "afternoon", "evening",
                                         "am", "pm", "leave", "leaves", "go", "goes", "start", "starts", "will",
                                         "due", "every", "students", "student", "staff"}


def _subjects(text):
    return {f"{w.lower()} {n.lower()}" for w, n in SUBJECT_RE.findall(text or "") if w.lower() not in rag._STOP}


def _about_same_thing(notice_text, fact_text):
    """ "Bus 3 leaves at 5 PM today only" and "Bus 3 goes to Mulbagal at 4:30 PM" are about the same bus;
    "Bus 5 is cancelled today" is not. Without numbered names, one shared real word ("library") is enough."""
    a, b = _subjects(notice_text), _subjects(fact_text)
    if a and b:
        return bool(a & b)
    shared = _notice_tokens(notice_text) & _notice_tokens(fact_text)
    return any(len(w) >= 3 and not w.isdigit() and w not in SAME_THING_SKIP for w in shared)


def _today_notice_answer(question, hits):
    """A today-only staff notice about the same thing as a staff "latest fact" (notice "Bus 3 leaves at 5 PM today
    only", fact "Bus 3 goes to Mulbagal at 4:30 PM"): both are read out word for word, today's first. Given both,
    the small AI answered "Bus 3 goes to Mulbagal at 4:30 PM today", which is wrong today.
    A "normally / usually" question is not this: today-only notices are kept away from it."""
    if any(word in (question or "").lower() for word in NORMAL_WORDS):
        return None
    q_words, q_tokens, q_subjects = _fact_question_words(question), _notice_tokens(question), _subjects(question)
    today = [n for n in notices.list_notices() if n.get("text", "").strip() and _is_temporary_notice(n["text"])
             and any(len(w) >= 3 and w not in SAME_THING_SKIP and w in _notice_tokens(n["text"]) for w in q_tokens)]
    if not today:
        return None
    for fact in (h for h in hits if h.get("latest") and q_words & set(rag._words(h["text"]))):
        same = [n for n in today if _about_same_thing(n["text"], fact["fact_text"])]
        if q_subjects and not q_subjects & (_subjects(fact["fact_text"]) | {s for n in same for s in _subjects(n["text"])}):
            continue     # "When does bus 5 leave?" is not about the Bus 3 fact and notice
        if same:
            text = ("Today's notice: " + " ".join(_ended(n["text"].strip()) for n in same)
                    + " Normally: " + _ended(fact["fact_text"].strip()))
            cites = [{"label": "Staff notice, posted " + n.get("time", "today"), "notice": True,
                      "snippet": n["text"][:280]} for n in same[:3]]
            cites += _fact_reply(fact)["citations"]
            return {"answer": text, "source": "latest", "citations": cites}
    return None


ANNOUNCE_RE = re.compile(r"\b(announcements?|updates?|news|notices?|what'?s new|anything new)\b", re.I)
ANNOUNCE_FILLER = {"new", "latest", "recent", "recently", "announcement", "update", "updated", "notice", "today",
                   "week", "student", "staff", "important", "anything", "something", "everyone", "share",
                   "show", "give", "list", "all", "current"}


def _ended(text):
    return text if text.endswith((".", "!", "?")) else text + "."


def _announcements_answer(question):
    """ "Any new announcements?" / "What's new?": today's staff notices plus the facts staff changed in the last
    7 days, read straight from the lists (the small AI wrote one awkward sentence about a single notice).
    A question about one topic ("any update on the bus timings?") is NOT this: it goes the normal way."""
    if not ANNOUNCE_RE.search(question or "") or set(rag._words(question)) - ANNOUNCE_FILLER:
        return None
    posted = [n for n in notices.list_notices() if n.get("text", "").strip()]
    changed = latest_facts.recent(7)
    if not posted and not changed:
        return {"answer": "There are no new announcements right now. Staff notices and updated facts show up "
                          "here as soon as the office adds them.", "source": "latest", "citations": []}
    parts = []
    if posted:
        parts.append("Staff notices today: " + " ".join(_ended(n["text"].strip()) for n in posted))
    if changed:
        parts.append("Recently updated: " + " ".join(
            f"{f['topic']} (updated {latest_facts.nice_date(f['updated'])}): {_ended(f['text'])}" for f in changed))
    cites = [{"label": "Staff notice, posted " + n.get("time", "today"), "notice": True, "snippet": n["text"][:280]}
             for n in posted[:3]]
    cites += [{"label": f"Latest update · {f['topic']} · updated {latest_facts.nice_date(f['updated'])}",
               "latest": True, "snippet": f["text"][:280]} for f in changed[:3]]
    return {"answer": " ".join(parts), "source": "latest", "citations": cites}


# ---------- Kannada (Online mode only) ----------
# The documents are English, so a Kannada question is first turned into English (Gemini, text only), searched the
# normal way, and answered in Kannada with a hidden English copy. The English copy drives the citations, the number
# check and "could not find", so a Kannada question gets exactly the same safety checks and citations.
KANNADA_RE = re.compile(r"[ಀ-೿]")
KANNADA_NOT_FOUND = "ಕಾಲೇಜಿನ ದಾಖಲೆಗಳಲ್ಲಿ ಈ ಮಾಹಿತಿ ಸಿಗಲಿಲ್ಲ. ದಯವಿಟ್ಟು ಕಚೇರಿಯಲ್ಲಿ ವಿಚಾರಿಸಿ."
KANNADA_NEEDS_ONLINE = ("ಕನ್ನಡ ಉತ್ತರಗಳಿಗೆ ಆನ್‌ಲೈನ್ ಮೋಡ್ ಬೇಕು. Kannada answers need Online mode: the on-laptop AI "
                        "only reads English. Please ask in English, or switch Privacy mode off on the laptop.")


def is_kannada(text):
    return bool(KANNADA_RE.search(text or ""))


def _kannada_to_english(question, key, settings):
    """Gemini turns the typed Kannada question into English (only the question text is sent). None if it fails."""
    # Short forms are spelled out ("T&P" -> "training and placements"): the documents use the full words
    prompt = ("Translate this question from a college student into simple English. Keep names and numbers exactly. "
              "Write every short form in full words (for example T&P -> training and placements, HOD -> head of "
              "department). Reply with only the English question.\n\nQuestion: " + question)
    try:
        english = " ".join((ask_gemini(prompt, key, settings) or "").split())
    except Exception as error:
        print(f"[Ask] Kannada question could not be translated: {type(error).__name__}")
        if is_limit_error(error):
            pause_gemini()
        return None
    return english[:300] or None


def _kannada_rule(original_question):
    return (f'\n5. The student asked in Kannada: "{original_question}". Write the answer in simple Kannada (Kannada '
            f'script), keeping numbers and names as they are. Then add ONE last line that starts with "ENGLISH:" and '
            f'gives the same answer in English. If the answer is missing, the ENGLISH line must be exactly the '
            f'"I could not find this..." sentence.')


def _split_kannada_answer(text):
    """'<Kannada answer>\nENGLISH: <English answer>' -> (kannada, english). English is '' if the AI left it out."""
    parts = re.split(r"\n?\s*\**ENGLISH\**\s*:\s*", text or "", maxsplit=1, flags=re.I)
    kannada = parts[0].strip()
    english = parts[1].strip() if len(parts) > 1 else ""
    return kannada, english


def _status_cache_key(question, zones, settings):
    normalized_q = " ".join((question or "").lower().split())
    privacy_mode = bool(settings.get("privacy_mode", True))
    site_key = (settings.get("site_name", ""), settings.get("info_file", ""), privacy_mode, rag.version())
    notices_sig = tuple((n.get("id"), n.get("text")) for n in notices.list_notices())
    counts_sig = tuple(
        (zid, bool(s.get("online")), int(s.get("count", 0)))
        for zid, z in sorted((zones or {}).items())
        for s in (z.status(),)
    )
    return (normalized_q, site_key, notices_sig, counts_sig)


def answer(question, zones, settings):
    question = question.strip()[:300]
    if not question:
        return {"answer": "Please type a question.", "source": "none"}

    privacy_mode = bool(settings.get("privacy_mode", True))
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    detected_watch = detect_watch_intent(question, zones)
    matched_places = match_visit_places(question, settings)
    if not (detected_watch and len(matched_places) <= 1) and is_plan_request(question, matched_places):
        return _answer_plan(question, zones, settings, matched_places, privacy_mode, key)
    live_answer = (_watch_answer(detected_watch, zones) or _live_status_answer(question, zones, detected_watch)
                   or (None if zones else _live_parked_answer(question, settings))
                   or _no_camera_answer(question, settings))
    if live_answer:
        return live_answer
    room_answer = (_room_answer(question, settings) or _place_answer(question, settings)
                   or _announcements_answer(question))
    if room_answer:
        return room_answer

    cache_key = _status_cache_key(question, zones, settings)
    leader_event = None
    wait_event = None
    with _cache_lock:
        now_m = time.monotonic()
        entry = _answer_cache.get(cache_key)
        if entry and now_m < entry[0]:
            return dict(entry[1])
        if entry:
            _answer_cache.pop(cache_key, None)
        wait_event = _inflight_requests.get(cache_key)
        if wait_event is None:
            leader_event = threading.Event()
            _inflight_requests[cache_key] = leader_event

    if wait_event is not None:
        wait_event.wait(timeout=26.0)
        with _cache_lock:
            entry = _answer_cache.get(cache_key)
            if entry and time.monotonic() < entry[0]:
                return dict(entry[1])
        # Leader failed without caching cleanly; compute directly below.
        with _cache_lock:
            leader_event = threading.Event()
            _inflight_requests.setdefault(cache_key, leader_event)
            if _inflight_requests[cache_key] is not leader_event:
                leader_event = None

    try:
        asked_in_kannada = None
        if is_kannada(question):
            usable = not privacy_mode and key and not is_gemini_paused()
            english = _kannada_to_english(question, key, settings) if usable else None
            if not english:
                return {"answer": KANNADA_NEEDS_ONLINE, "source": "rules", "citations": [], "lang": "kn"}
            asked_in_kannada, question = question, english
            detected_watch = detect_watch_intent(question, zones)
        # "Is the Library busy right now?" is a live-camera question, not a question about today's notices
        notice_first = _asks_about_today_notice(question) and not (
            _mentions_zone(question, zones) and _asks_about_crowd(question))
        # "Library timing" names a camera place but asks about opening hours, not the crowd
        hours_only = bool(HOURS_RE.search(question)) and not _asks_about_crowd(question)
        crowd_question = bool(detected_watch) or (_mentions_zone(question, zones) and not hours_only) or _asks_about_crowd(question)
        notice_in_prompt = notice_first or _notice_overlaps(question)
        found, hits = rag.search(question, settings)   # always: a notice and a document can both matter
        if not found or hits[0]["score"] < REWRITE_BELOW:
            # Loose or spoken wording ("who is the boss here", "where can I eat") found nothing good:
            # let the laptop AI put it in official words and search again with both wordings.
            meaning = understand_question(question, settings)
            if meaning:
                found, hits = rag.search(question, settings, meaning=meaning)
        latest = found and not crowd_question and not asked_in_kannada and (
            _today_notice_answer(question, hits) or (not notice_first and _latest_fact_answer(question, hits, settings)))
        if latest:
            with _cache_lock:
                _answer_cache[cache_key] = (time.monotonic() + ANSWER_CACHE_TTL_SECONDS, dict(latest))
            return latest
        if notice_first and hits and hits[0]["score"] < NOTICE_DOC_MIN:
            hits = []   # a "today" question: the notice is the answer, weak document matches only confuse the small AI

        if not found and not notice_first and not crowd_question:
            # Nothing in the documents matches: say so instead of letting the AI guess.
            out = _not_found_answer(question, settings)
            if asked_in_kannada:
                out.update(answer=KANNADA_NOT_FOUND, english=out["answer"], lang="kn", understood_as=question,
                           note=f'Searched the English documents for: "{question}"')
            with _cache_lock:
                _answer_cache[cache_key] = (time.monotonic() + ANSWER_CACHE_TTL_SECONDS, dict(out))
            return out

        # A staff "latest fact" that matched always reaches the small AI, first (it may score a little below an old
        # page, and the AI must see the newer one to prefer it). Only a fact that shares a real word with the
        # question: "Any update on the exam timetable?" must not get the Principal fact.
        q_fact_words = _fact_question_words(question)
        newest = [h for h in hits if h.get("latest") and q_fact_words & set(rag._words(h["text"]))]
        older = [h for h in hits if not h.get("latest")]
        hits = newest + older
        local_hits = newest + rag.best_hits(older)[:max(1, 3 - len(newest))]
        doc_facts = rag.facts_text(hits) if hits else "(no matching document passages)"
        local_info = rag.facts_text(local_hits) if local_hits else ("" if notice_first else doc_facts)
        use_crowd = crowd_question or not hits
        online_prompt = _build_prompt(question, zones, settings, doc_facts, detected_watch, False, is_local=False,
                                      crowd=use_crowd)
        local_prompt = _build_prompt(question, zones, settings, local_info, detected_watch, notice_first, is_local=True,
                                     crowd=use_crowd)
        # The rewrite is used ONLY to search. The AI never sees it: shown to the AI, "official PIN code" made it
        # pick a student's home PIN from a scanned form instead of the college's.
        if asked_in_kannada:
            online_prompt = online_prompt.replace("\n\nQuestion: ", _kannada_rule(asked_in_kannada) + "\n\nQuestion: ", 1)
        text, source, note = _run_ai_prompt(online_prompt, local_prompt, privacy_mode, key, settings)
        given = (online_prompt if source == "gemini" else local_prompt) or ""
        kannada_text = None
        if asked_in_kannada and source == "gemini" and text:
            kannada_text, english_text = _split_kannada_answer(text)
            text = english_text or kannada_text       # every check below reads the English copy

        text, watch_zone = _extract_watch_zone(text, detected_watch, zones)
        if not text and watch_zone:
            zname = zones[watch_zone].status()["name"]
            text = f"Okay, I will alert you when {zname} stays quiet (below 30%) for 15 seconds."
        if not text:
            reason = "the on-laptop AI isn't running" if privacy_mode else "Gemini and the on-laptop AI aren't reachable"
            text = f"Sorry, {reason}. Live crowd right now:\n" + live_crowd_text(zones)
            source = "offline"

        cites = []
        if source in ("local", "gemini") and hits and not watch_zone:
            text = rag.drop_hedge(question, text)   # keep a right answer that ends with "...not given in the facts"
        if source in ("local", "gemini") and rag.is_not_found(text) and not watch_zone:
            text = rag.NOT_FOUND.format(desk=_desk(settings)) + " " + PASSED_ON
            rag.log_unanswered(settings, question)
        elif source in ("local", "gemini"):
            if hits and rag.unsupported_numbers(text, given):
                # The AI wrote a number or time that is not in the documents: quote the document instead.
                print(f"[Bella] Number check failed, quoting the document instead: {rag.unsupported_numbers(text, given)}")
                text = rag.quoted_answer(question, hits, text)
                note = "Quoted word for word from the document, so no detail is made up."
            cites = rag.citations(hits, text) if hits else []
            if notice_in_prompt:
                cites = _with_notice_citation(text, cites, question)
            if crowd_question and _mentions_zone(text, zones):
                cites.append({"label": "Live camera count, " + time.strftime("%I:%M %p").lstrip("0"), "live": True})
        out = {"answer": text, "source": source, "citations": cites}
        if asked_in_kannada:
            out.update(lang="kn", english=text)
            if text.startswith(rag.NOT_FOUND.format(desk=_desk(settings))):
                out["answer"] = KANNADA_NOT_FOUND
            elif kannada_text and not note:
                out["answer"] = kannada_text
            elif source != "gemini":
                note = (note + " " if note else "") + "Answered in English (Kannada needs Gemini online)."
            out["understood_as"] = question
            note = (note + " " if note else "") + f'Searched the English documents for: "{question}"'
        if note:
            out["note"] = note
        if watch_zone:
            out["watch_zone"] = watch_zone
            out["watch_zone_name"] = zones[watch_zone].status()["name"]

        with _cache_lock:
            now_m = time.monotonic()
            if len(_answer_cache) >= 128:
                expired = [k for k, (exp, _) in _answer_cache.items() if now_m >= exp]
                for k in expired:
                    _answer_cache.pop(k, None)
                if len(_answer_cache) >= 128:
                    _answer_cache.clear()
            if source in ("local", "gemini", "offline"):
                _answer_cache[cache_key] = (now_m + ANSWER_CACHE_TTL_SECONDS, dict(out))
        return out
    finally:
        if leader_event is not None:
            with _cache_lock:
                if _inflight_requests.get(cache_key) is leader_event:
                    _inflight_requests.pop(cache_key, None)
            leader_event.set()
