import os
import re
import ast
import operator
import random
import threading
import urllib.parse
from datetime import datetime
import requests
import ctypes
from ctypes import wintypes

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rivescript import RiveScript
from rapidfuzz import fuzz, process

from desktop_actions.filesystem import search_files, search_folders, summarize_path, find_duplicates, plan_organization
from desktop_actions.safety import (create_plan as create_safe_plan, execute_approved_plan, cancel_plan,
                                    create_undo_plan, execute_undo_plan)
from desktop_actions.windows import list_windows, minimize_all_windows

from memory_manager import MemoryManager
from intent_router import IntentRouter, correct_typos
from dialogue_engine import DialogueEngine


# ============================================================
# CONFIGURATION AND MODULAR SUBSYSTEMS
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

HEADERS = {
    "User-Agent": "DesktopCreature/1.0 (personal desktop assistant)"
}

PROCESS_LOCK = threading.RLock()

memory_mgr = MemoryManager(DATA_DIR, PROCESS_LOCK)
dialogue = DialogueEngine(memory_mgr)


def clean_value(value, limit=100):
    value = re.sub(r"\s+", " ", str(value)).strip(" \t\r\n.,!?;:")
    value = re.sub(r"^(?:that|about)\s+", "", value, flags=re.I)
    value = re.sub(r"\b(?:please|thanks|thank you)$", "", value, flags=re.I).strip()
    return value[:limit].strip()


# ============================================================
# OBSERVER NAME (WAKE WORD / ASSISTANT IDENTITY)
# ============================================================

_OBSERVER_LEAD = (
    r"^(?:(?:hi|hey|hello|ok|okay|well|actually|so|oh|from\s+now\s+on|going\s+forward)[\s,!.]+)*"
    r"(?:(?:please|just|you\s+can|can\s+you|could\s+you|would\s+you|"
    r"remember\s+to|i\s+want\s+to|i'd\s+like\s+to)\s+)*"
)

OBSERVER_UPDATE_PATTERNS = [
    re.compile(_OBSERVER_LEAD + r"(?:remember|save|set|change|update|store)\s+(?:that\s+)?your\s+name\s+(?:is|to|as)\s+(.+)$", re.I),
    re.compile(_OBSERVER_LEAD + r"your\s+name(?:\s+is|'s)\s+(.+)$", re.I),
    re.compile(_OBSERVER_LEAD + r"(?:i\s+will\s+|i'll\s+|let\s+me\s+|i\s+want\s+to\s+)?(?:name|call)\s+(?:you|the\s+observer|my\s+observer)\s+(.+)$", re.I),
    re.compile(_OBSERVER_LEAD + r"(?:call|address|refer\s+to)\s+yourself\s+(?:as\s+)?(.+)$", re.I),
    re.compile(_OBSERVER_LEAD + r"(?:set|change|update)\s+(?:the\s+|my\s+)?observer(?:'s)?\s+name\s+(?:is|to|as)\s+(.+)$", re.I),
]

OBSERVER_REFERENCE = re.compile(
    r"\b(?:your\s+(?:saved\s+|stored\s+)?name|observer(?:'s)?\s+name|"
    r"what\s+(?:is|was)\s+your\s+name|what's\s+your\s+name|"
    r"what\s+(?:do|should)\s+i\s+call\s+you|who\s+are\s+you|"
    r"(?:forget|clear|reset|remove|delete)\s+(?:your\s+name|(?:the\s+|my\s+)?observer(?:'s)?\s+name))\b",
    re.I
)


def strip_observer_wake_word(message):
    with PROCESS_LOCK:
        obs_name = memory_mgr.memory["user_profile"].get("observer_name", "").strip()

    if not obs_name:
        return message

    text = message.strip()
    escaped = re.escape(obs_name)

    lead_pattern = re.compile(
        rf"^(?:(?:hey|hi|hello|yo|ok|okay|excuse\s+me)\s+)?{escaped}[\s,!.:;-]+(.+)$",
        re.I
    )
    match = lead_pattern.match(text)
    if match and match.group(1).strip():
        text = match.group(1).strip()

    trail_pattern = re.compile(
        rf"^(.+?)[\s,;-]+{escaped}([!.?]*)$",
        re.I
    )
    match = trail_pattern.match(text)
    if match and match.group(1).strip():
        text = (match.group(1).strip() + match.group(2)).strip()

    return text

def is_observer_update_request(message):
    text = _normalise(message)
    return any(pattern.match(text) for pattern in OBSERVER_UPDATE_PATTERNS)


def update_observer_name_from_message(message):
    text = _normalise(message)
    for pattern in OBSERVER_UPDATE_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue

        raw = match.group(1)
        first = re.split(r"\s*[,;!?]\s*|\s+(?:and|but|so)\s+", raw, maxsplit=1, flags=re.I)[0]
        candidate = _NAME_TRAILERS.sub("", first)
        candidate = clean_value(candidate, 40)

        if not candidate or not _NAME_VALID.match(candidate) or candidate.casefold() in _NAME_REJECT:
            return "I didn't catch that name. Try saying 'Your name is Jarvis' or 'Call yourself Atlas'."

        obs_name = candidate.title() if candidate.islower() or candidate.isupper() else candidate
        with PROCESS_LOCK:
            memory_mgr.memory["user_profile"]["observer_name"] = obs_name
            memory_mgr.save_memory()

        return (
            f"Understood! You can call me {obs_name} from now on—"
            f"for example, 'Hey {obs_name}, open notepad'."
        )

    return "Tell me what you'd like to name me, such as 'Your name is Jarvis'."


def get_observer_name():
    with PROCESS_LOCK:
        obs_name = memory_mgr.memory["user_profile"].get("observer_name", "")
    if obs_name:
        return f"You named me {obs_name}."
    return "I don't have a custom name yet. You can name me with 'Your name is ...' or 'Call yourself ...'."


def clear_observer_name():
    with PROCESS_LOCK:
        had_name = bool(memory_mgr.memory["user_profile"].get("observer_name"))
        memory_mgr.memory["user_profile"]["observer_name"] = ""
        memory_mgr.save_memory()
    if not had_name:
        return "I didn't have a custom observer name saved."
    return "I've cleared my custom name."


# ============================================================
# PREFERENCE HANDLERS
# ============================================================

def find_known_genre(value):
    lowered = value.casefold()
    prefs = memory_mgr.memory["preferences"]
    for category in ("book_genres", "music_genres"):
        for genre in prefs.get(category, []):
            if re.search(r"(?<!\w)" + re.escape(str(genre).casefold()) + r"(?!\w)", lowered):
                return str(genre), category
    return None, None


def update_preferences_from_message(message):
    text = message.strip()
    prefs = memory_mgr.memory["preferences"]

    negative_match = re.search(
        r"\b(?:i\s+(?:do\s+not\s+like|don't\s+like|dislike|hate)|"
        r"i\s+am\s+not\s+interested\s+in|i'm\s+not\s+into)\s+(.+)$",
        text, re.I
    )
    positive_match = re.search(
        r"\b(?:i\s+(?:really\s+)?(?:like|love|enjoy|prefer|am\s+interested\s+in|am\s+into)|"
        r"i'm\s+(?:really\s+)?(?:interested\s+in|into)|"
        r"remember\s+(?:that\s+)?i\s+(?:like|love|enjoy|prefer))\s+(.+)$",
        text, re.I
    )

    if not negative_match and not positive_match:
        return (
            "Tell me what you'd like me to remember. For example, "
            "'I enjoy astronomy' or 'I dislike horror books'."
        )

    is_negative = negative_match is not None
    value = clean_value((negative_match or positive_match).group(1))
    if not value:
        return "What preference would you like me to remember?"

    lowered = value.casefold()
    book_context = bool(re.search(r"\b(book|books|novel|novels|reading|fiction|horror|sci-fi|scifi|fantasy|mystery|thriller)\b", lowered))
    music_context = bool(re.search(r"\b(music|song|songs|artist|artists|band|bands|album|albums|rock|pop|jazz|classical)\b", lowered))
    
    genre, category = find_known_genre(value)

    cleaned_genre = re.sub(
        r"\b(?:books?|novels?|reading|music|songs?|artists?|bands?|albums?)\b",
        " ", value, flags=re.I
    )
    cleaned_genre = clean_value(cleaned_genre)

    if genre is None and cleaned_genre:
        category = "music_genres" if music_context else "book_genres"
        genre = cleaned_genre

    with PROCESS_LOCK:
        if genre:
            if is_negative:
                if genre.casefold() not in [str(item).casefold() for item in prefs["disliked_genres"]]:
                    prefs["disliked_genres"].append(genre)
                for key in ("book_genres", "music_genres"):
                    prefs[key] = [
                        item for item in prefs[key]
                        if str(item).casefold() != genre.casefold()
                    ]
                memory_mgr.save_memory()
                return f"I'll remember that you dislike {genre}."

            if genre.casefold() not in [str(item).casefold() for item in prefs[category]]:
                prefs[category].append(genre)
            prefs["disliked_genres"] = [
                item for item in prefs["disliked_genres"]
                if str(item).casefold() != genre.casefold()
            ]
            memory_mgr.save_memory()
            label = "book" if category == "book_genres" else "music"
            return f"I'll remember that you enjoy {genre} {label}."

        if is_negative:
            return "I can currently save disliked book or music genres. Which genre did you mean?"

        interest = re.sub(
            r"\b(?:books?|novels?|reading|music|songs?|artists?|bands?|albums?)\b",
            " ", value, flags=re.I
        )
        interest = clean_value(interest)
        if not interest or len(interest.split()) > 5:
            return "I couldn't identify a concise interest. Try saying, 'I am interested in astronomy'."

        if interest.casefold() not in [str(item).casefold() for item in prefs["interests"]]:
            prefs["interests"].append(interest)
            memory_mgr.save_memory()
            return f"I'll remember that you're interested in {interest}."

        return f"I already have {interest} in your interests."

def get_preferences_summary():
    with PROCESS_LOCK:
        prof = memory_mgr.memory["user_profile"]
        prefs = memory_mgr.memory["preferences"]
        location = prof.get("location", {})
        saved_location = (
            f"{location.get('city', 'Unknown')}, {location.get('country', 'Unknown')}"
            if location.get("city") else "None saved"
        )

        def display(items):
            return ", ".join(str(item) for item in items) if items else "None saved"

        return (
            "Here are the preferences I have saved:\n"
            f"Name: {prof.get('preferred_name') or 'None saved'}\n"
            f"Form of address: {prof.get('honorific') or 'None saved'}\n"
            f"Observer name: {prof.get('observer_name') or 'None saved'}\n"
            f"Location: {saved_location}\n"
            f"Interests: {display(prefs.get('interests', []))}\n"
            f"Book genres: {display(prefs.get('book_genres', []))}\n"
            f"Music genres: {display(prefs.get('music_genres', []))}\n"
            f"Disliked genres: {display(prefs.get('disliked_genres', []))}"
        )


def clear_saved_preferences():
    with PROCESS_LOCK:
        prefs = memory_mgr.memory["preferences"]
        prefs["interests"] = []
        prefs["book_genres"] = []
        prefs["music_genres"] = []
        prefs["disliked_genres"] = []
        memory_mgr.save_memory()
    return (
        "I've cleared your saved interests and genre preferences. "
        "Your name, observer name, and location are unchanged."
    )


# ============================================================
# NAME AND FORM-OF-ADDRESS HANDLERS
# ============================================================

HONORIFICS = {
    "sir": "sir",
    "madam": "madam",
    "ma'am": "madam",
    "maam": "madam",
    "mam": "madam",
}
HONORIFIC_REGEX = r"sir|madam|ma'am|maam|mam"
ADDRESS_CHANCE = 0.25

_NAME_LEAD = (
    r"^(?:(?:hi|hey|hello|ok|okay|well|actually|so|oh|yes|no|"
    r"from\s+now\s+on|going\s+forward)[\s,!.]+)*"
    r"(?:(?:please|just|you\s+can|can\s+you|could\s+you|would\s+you|feel\s+free\s+to|"
    r"remember\s+to|i\s+want\s+you\s+to|i\s+would\s+like\s+you\s+to|i'd\s+like\s+you\s+to)\s+)*"
)

NAME_UPDATE_PATTERNS = [
    re.compile(_NAME_LEAD + r"(?:remember|save|set|change|update|store)\s+(?:that\s+)?my\s+name\s+(?:is|to|as)\s+(.+)$", re.I),
    re.compile(_NAME_LEAD + r"my\s+name(?:\s+is|'s)\s+(.+)$", re.I),
    re.compile(_NAME_LEAD + r"(?:address|refer\s+to|introduce)\s+me\s+as\s+(.+)$", re.I),
    re.compile(
        _NAME_LEAD + r"call\s+me\s+(?!(?:a|an|the|back|later|when|if|at|tomorrow|tonight|now|maybe)\b)(.+)$",
        re.I
    ),
    re.compile(
        _NAME_LEAD + r"(?:i\s+am\s+called|i'm\s+called|i\s+go\s+by|"
        r"(?:they|everyone|people|friends|family)\s+call\s+me)\s+(.+)$",
        re.I
    ),
]

NAME_REFERENCE = re.compile(
    r"\b(?:my\s+(?:saved\s+|stored\s+)?name|form\s+of\s+address|"
    r"what\s+(?:do|should)\s+you\s+call\s+me|what\s+am\s+i\s+called|"
    r"how\s+(?:do|should)\s+you\s+(?:address|call|refer\s+to)\s+me|"
    r"who\s+am\s+i|who\s+i\s+am|(?:address|refer\s+to)\s+me|"
    r"(?:stop|quit)\s+(?:calling|addressing)\s+me|(?:stop|quit)\s+using\s+my\s+name|"
    r"(?:don't|do\s+not)\s+(?:call|address)\s+me|"
    r"forget\s+(?:what\s+you\s+call\s+me|how\s+to\s+address\s+me))\b",
    re.I
)

_NAME_TRAILERS = re.compile(
    r"(?:\s+(?:from\s+now\s+on|from\s+here\s+on|going\s+forward|in\s+future|"
    r"in\s+the\s+future|instead|please|thanks|thank\s+you|okay|ok))+\s*$",
    re.I
)
_NAME_VALID = re.compile(r"^[^\W\d_][\w'.\-]*(?:\s[^\W\d_][\w'.\-]*){0,2}$")
_NAME_REJECT = {
    "a", "an", "the", "what", "who", "you", "it", "that", "this",
    "not", "nothing", "something", "myself", "me", "i",
}


def _normalise(message):
    return message.strip().replace("\u2019", "'")


def is_name_update_request(message):
    text = _normalise(message)
    return any(pattern.match(text) for pattern in NAME_UPDATE_PATTERNS)


def extract_name_request(message):
    text = _normalise(message)
    for pattern in NAME_UPDATE_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue

        raw = match.group(1)
        first = re.split(
            r"\s*[,;!?]\s*|\s+(?:and|but|so|because|since)\s+", raw, maxsplit=1, flags=re.I
        )[0]
        remainder = raw[len(first):]

        candidate = _NAME_TRAILERS.sub("", first)
        candidate = clean_value(candidate, 40)
        if not candidate or re.search(r"\bor\b", candidate, re.I):
            return "", ""

        if candidate.casefold() in HONORIFICS:
            return "", HONORIFICS[candidate.casefold()]

        if not _NAME_VALID.match(candidate) or candidate.casefold() in _NAME_REJECT:
            return "", ""

        name = candidate.title() if candidate.islower() or candidate.isupper() else candidate

        honorific = ""
        extra = re.search(rf"\b({HONORIFIC_REGEX})\b", remainder, re.I)
        if extra:
            honorific = HONORIFICS[extra.group(1).casefold()]
        return name, honorific

    return "", ""


def update_name_from_message(message):
    name, honorific = extract_name_request(message)
    if not name and not honorific:
        return "I didn't catch that. Try 'My name is Alex' or 'Call me sir'."

    with PROCESS_LOCK:
        prof = memory_mgr.memory["user_profile"]
        previous = prof.get("preferred_name", "")
        if name:
            prof["preferred_name"] = name
        if honorific:
            prof["honorific"] = honorific
        memory_mgr.save_memory()

    if name and honorific:
        return (
            f"Pleasure to meet you, {name}. I'll call you {name}, "
            f"and {honorific} when the occasion calls for it."
        )
    if name:
        if previous and previous.casefold() != name.casefold():
            return f"Understood, I'll call you {name} from now on."
        return f"Nice to meet you, {name}! I'll remember that."
    return f"Of course. I'll address you as {honorific}."


def get_saved_name():
    with PROCESS_LOCK:
        prof = memory_mgr.memory["user_profile"]
        name = prof.get("preferred_name", "")
        honorific = prof.get("honorific", "")

    if name and honorific:
        return f"Your name is {name}, and I address you as {honorific} when I'm being formal."
    if name:
        return f"Your name is {name}."
    if honorific:
        return f"I don't have your name, but I address you as {honorific}."
    return "I don't have your name saved yet. Tell me with 'My name is ...' or 'Call me ...'."


def clear_saved_name(message=""):
    text = _normalise(message).casefold()
    mentions_honorific = bool(re.search(rf"\b(?:{HONORIFIC_REGEX})\b", text))
    mentions_name = bool(re.search(r"\bname\b", text))

    clear_name = not mentions_honorific or mentions_name
    clear_honorific = not mentions_name or mentions_honorific

    with PROCESS_LOCK:
        prof = memory_mgr.memory["user_profile"]
        had_name = bool(prof.get("preferred_name"))
        had_honorific = bool(prof.get("honorific"))
        if clear_name:
            prof["preferred_name"] = ""
        if clear_honorific:
            prof["honorific"] = ""
        memory_mgr.save_memory()

    cleared = []
    if clear_name and had_name:
        cleared.append("your name")
    if clear_honorific and had_honorific:
        cleared.append("your form of address")
    if not cleared:
        return "I didn't have that saved, so there's nothing to clear."
    return f"I've forgotten {' and '.join(cleared)}."


def address_user(formal=None):
    with PROCESS_LOCK:
        prof = memory_mgr.memory["user_profile"]
        name = prof.get("preferred_name", "")
        honorific = prof.get("honorific", "")

    if name and honorific:
        use_honorific = formal if formal is not None else random.random() < 0.35
        return honorific.capitalize() if use_honorific else name
    if honorific:
        return honorific.capitalize()
    return name


def append_address(text, address):
    if not address:
        return text
    stripped = text.rstrip()
    ending = re.search(r"[.!?]+$", stripped)
    ending = ending.group(0) if ending else ""
    body = stripped[:len(stripped) - len(ending)]
    return f"{body}, {address}{ending or '.'}"


def personalize_reply(reply):
    if not isinstance(reply, str) or "\n" in reply or len(reply) > 80:
        return reply
    if not re.search(r"[.!?]$", reply.strip()) or len(re.findall(r"[.!?]", reply)) > 1:
        return reply
    if random.random() >= ADDRESS_CHANCE:
        return reply

    address = address_user()
    if not address or address.casefold() in reply.casefold():
        return reply
    return append_address(reply, address)


# ============================================================
# LOCATION HANDLERS
# ============================================================

def get_saved_location():
    with PROCESS_LOCK:
        location = memory_mgr.memory["user_profile"].get("location", {})
        city = location.get("city")
        country = location.get("country")
        if not city or not country:
            return "I don't currently have a location saved."
        return f"Your saved location is {city}, {country}."


def update_location_from_message(message):
    patterns = [
        r"\b(?:remember|save|set|change|update)\s+(?:that\s+)?(?:my\s+)?location"
        r"(?:\s+is|\s+to|\s+as)\s+(.+)$",
        r"\bmy\s+location\s+is\s+(.+)$",
        r"\b(?:i\s+live\s+in|i'm\s+based\s+in|i\s+am\s+based\s+in)\s+(.+)$"
    ]

    place = None
    for pattern in patterns:
        match = re.search(pattern, message.strip(), re.I)
        if match:
            place = clean_value(match.group(1))
            break

    if not place:
        return "Tell me the city you'd like me to save, for example, 'Save my location as London' or 'I live in London, England'."

    parts = [part.strip() for part in place.split(",")]
    if len(parts) > 2 or not parts[0]:
        return "Please use the format 'City, Country' or just provide the city name."

    city = parts[0]
    requested_filter = parts[1] if len(parts) == 2 else None

    try:
        response = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 10, "language": "en", "format": "json"},
            headers=HEADERS,
            timeout=10
        )
        response.raise_for_status()
        results = response.json().get("results", [])

        if not results:
            return f"I couldn't find a location called {city}."

        selected = None
        if requested_filter:
            matches = [
                r for r in results
                if requested_filter.casefold() in r.get("country", "").casefold()
                or requested_filter.casefold() in r.get("country_code", "").casefold()
                or requested_filter.casefold() in r.get("admin1", "").casefold()
            ]
            selected = matches[0] if matches else results[0]
        else:
            selected = results[0]

        new_location = {
            "city": selected.get("name", city),
            "country": selected.get("country") or selected.get("admin1") or requested_filter or "",
            "latitude": selected["latitude"],
            "longitude": selected["longitude"]
        }

        with PROCESS_LOCK:
            memory_mgr.memory["user_profile"]["location"] = new_location
            memory_mgr.save_memory()

        return (
            f"Location updated successfully. I'll now use "
            f"{new_location['city']}, {new_location['country']} "
            "for weather and location-based features."
        )

    except requests.RequestException as error:
        print("Location lookup error:", error)
        return "I couldn't look up that location right now. Please check your connection and try again."
    except (KeyError, ValueError, TypeError) as error:
        print("Location data error:", error)
        return "I found the location, but couldn't retrieve its coordinates."


# ============================================================
# ROBUST WINDOW MANAGEMENT (MINIMIZE / MAXIMIZE / LIST)
# ============================================================

SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9

def _get_window_long(hwnd, index):
    user32 = ctypes.windll.user32
    if hasattr(user32, "GetWindowLongPtrW"):
        return user32.GetWindowLongPtrW(hwnd, index)
    return user32.GetWindowLongW(hwnd, index)

def _get_valid_windows():
    user32 = ctypes.windll.user32
    windows = []
    
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buff = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buff, length + 1)
        title = buff.value.strip()
        if not title:
            return True
            
        # Exclude tool windows (WS_EX_TOOLWINDOW = 0x00000080)
        try:
            ex_style = _get_window_long(hwnd, -20)
            if ex_style & 0x00000080:
                return True
        except Exception:
            pass
            
        # Exclude background/overlay/creature script windows to prevent timeouts/freezing
        lower = title.casefold()
        if any(term in lower for term in ["creature", "autohotkey", "ahk", "default ime", "msctfime"]):
            return True
            
        windows.append({"hwnd": hwnd, "title": title})
        return True

    user32.EnumWindows(enum_cb, 0)
    return windows

def custom_list_windows():
    wins = _get_valid_windows()
    if not wins:
        return "No open application windows found."
    return "Open windows:\n" + "\n".join(f"- {w['title']}" for w in wins)

def custom_minimize_all():
    user32 = ctypes.windll.user32
    wins = _get_valid_windows()
    count = 0
    for w in wins:
        try:
            style = _get_window_long(w["hwnd"], -16) # GWL_STYLE
            if style & 0x00010000: # WS_MINIMIZEBOX
                user32.ShowWindow(w["hwnd"], SW_MINIMIZE)
                count += 1
        except Exception:
            pass
    return f"Minimized {count} windows."

def custom_maximize_all():
    user32 = ctypes.windll.user32
    wins = _get_valid_windows()
    count = 0
    for w in wins:
        try:
            style = _get_window_long(w["hwnd"], -16) # GWL_STYLE
            if style & 0x00020000: # WS_MAXIMIZEBOX
                user32.ShowWindow(w["hwnd"], SW_MAXIMIZE)
                count += 1
        except Exception:
            pass
    return f"Maximized {count} windows."

def custom_minimize_window(query):
    query = re.sub(r"^(?:please\s+)?(?:minimize|min)\s+(?:the\s+)?(?:window\s+)?(?:for\s+)?", "", query, flags=re.I).strip()
    if not query or query.casefold() in ["all", "everything"]:
        return custom_minimize_all()
        
    wins = _get_valid_windows()
    if not wins:
        return "No open windows found to minimize."
        
    titles = [w["title"] for w in wins]
    match = process.extractOne(query, titles, scorer=fuzz.partial_ratio, score_cutoff=60)
    if not match:
        return f"I couldn't find an open window matching '{query}'."
        
    matched_title = match[0]
    target_win = next(w for w in wins if w["title"] == matched_title)
    
    try:
        user32 = ctypes.windll.user32
        style = _get_window_long(target_win["hwnd"], -16)
        if not (style & 0x00010000):
            return f"'{matched_title}' cannot be minimized."
        user32.ShowWindow(target_win["hwnd"], SW_MINIMIZE)
        return f"Minimized '{matched_title}'."
    except Exception as e:
        return f"Could not minimize '{matched_title}': {e}"

def custom_maximize_window(query):
    query = re.sub(r"^(?:please\s+)?(?:maximize|max)\s+(?:the\s+)?(?:window\s+)?(?:for\s+)?", "", query, flags=re.I).strip()
    if not query or query.casefold() in ["all", "everything"]:
        return custom_maximize_all()
        
    wins = _get_valid_windows()
    if not wins:
        return "No open windows found to maximize."
        
    titles = [w["title"] for w in wins]
    match = process.extractOne(query, titles, scorer=fuzz.partial_ratio, score_cutoff=60)
    if not match:
        return f"I couldn't find an open window matching '{query}'."
        
    matched_title = match[0]
    target_win = next(w for w in wins if w["title"] == matched_title)
    
    try:
        user32 = ctypes.windll.user32
        style = _get_window_long(target_win["hwnd"], -16)
        if not (style & 0x00020000):
            return f"'{matched_title}' cannot be maximized."
        user32.ShowWindow(target_win["hwnd"], SW_MAXIMIZE)
        return f"Maximized '{matched_title}'."
    except Exception as e:
        return f"Could not maximize '{matched_title}': {e}"


# ============================================================
# RIVESCRIPT & INTENT ROUTER INITIALISATION
# ============================================================

rs = RiveScript(utf8=True)
brain_dir = BASE_DIR / "brain"

if brain_dir.exists():
    rs.load_directory(str(brain_dir))
    rs.sort_replies()
else:
    print("Warning: brain directory not found.")


def sync_rivescript_user():
    with PROCESS_LOCK:
        prof = memory_mgr.memory["user_profile"]
        name = prof.get("preferred_name", "")
        honorific = prof.get("honorific", "")
        obs_name = prof.get("observer_name", "")

    rs.set_uservar("localuser", "name", name or "undefined")
    rs.set_uservar("localuser", "honorific", honorific.capitalize() if honorific else "undefined")
    rs.set_uservar("localuser", "address", address_user(formal=False) or "undefined")
    rs.set_uservar("localuser", "botname", obs_name or "undefined")


router = IntentRouter({
    "is_observer_update_request": is_observer_update_request,
    "observer_reference_re": OBSERVER_REFERENCE,
    "is_name_update_request": is_name_update_request,
    "name_reference_re": NAME_REFERENCE,
})


# ============================================================
# WEATHER - OPEN METEO (CURRENT + 7-DAY FORECAST)
# ============================================================

WMO_WEATHER_CODES = {
    0: "clear skies", 1: "mainly clear skies", 2: "partly cloudy skies", 3: "overcast skies",
    45: "fog", 48: "depositing rime fog",
    51: "light drizzle", 53: "moderate drizzle", 55: "dense drizzle",
    61: "slight rain", 63: "moderate rain", 65: "heavy rain",
    71: "slight snowfall", 73: "moderate snowfall", 75: "heavy snowfall", 77: "snow grains",
    80: "slight rain showers", 81: "moderate rain showers", 82: "violent rain showers",
    85: "slight snow showers", 86: "heavy snow showers",
    95: "a thunderstorm", 96: "a thunderstorm with slight hail", 99: "a thunderstorm with heavy hail",
}

WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2, "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}


def _parse_weather_target(message):
    text = message.casefold().strip()
    if not text:
        return "current", None
    if re.search(r"\b(?:next\s+week|this\s+week|7[\s-]?day|seven[\s-]?day|weekly)\b", text):
        return "week", None
    if re.search(r"\b(?:tmr|tmrw|tomorrow)\b", text):
        return "day", 1

    in_days = re.search(r"\bin\s+(\d+)\s+days?\b", text)
    if in_days:
        offset = int(in_days.group(1))
        if offset == 0:
            return "current", None
        if 1 <= offset <= 7:
            return "day", offset
        return "out_of_range", None

    for day_name, target_weekday in WEEKDAYS.items():
        if re.search(rf"\b(?:on\s+|this\s+|next\s+)?{day_name}\b", text):
            today_weekday = datetime.now().weekday()
            offset = (target_weekday - today_weekday) % 7
            if offset == 0:
                if re.search(rf"\b(?:next|on)\s+{day_name}\b", text):
                    offset = 7
                else:
                    return "current", None
            return "day", offset

    return "current", None


def get_weather(message="", force_today=False):
    with PROCESS_LOCK:
        location = dict(memory_mgr.memory["user_profile"].get("location", {}))

    latitude = location.get("latitude")
    longitude = location.get("longitude")
    city = location.get("city", "your location")
    if latitude is None or longitude is None:
        return "Please tell me which city and country to use for your weather."

    mode, offset = ("current", None) if force_today else _parse_weather_target(message)
    if mode == "out_of_range":
        return "I can only provide weather forecasts up to 7 days ahead."

    try:
        if mode == "current":
            response = requests.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": latitude, "longitude": longitude,
                    "current": [
                        "temperature_2m", "relative_humidity_2m",
                        "apparent_temperature", "precipitation",
                        "weather_code", "wind_speed_10m"
                    ]
                },
                timeout=10
            )
            response.raise_for_status()
            data = response.json()["current"]
            condition = WMO_WEATHER_CODES.get(data.get("weather_code"), "varied conditions")
            return (
                f"It's currently {data['temperature_2m']} degrees Celsius with {condition} "
                f"in {city}. It feels like {data['apparent_temperature']} degrees, "
                f"with {data['relative_humidity_2m']}% humidity and "
                f"wind speeds of {data['wind_speed_10m']} kilometres per hour."
            )

        response = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": latitude, "longitude": longitude,
                "daily": ["weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_probability_max"],
                "timezone": "auto", "forecast_days": 8
            },
            timeout=10
        )
        response.raise_for_status()
        daily = response.json()["daily"]

        if mode == "day":
            dt = datetime.strptime(daily["time"][offset], "%Y-%m-%d")
            day_label = "Tomorrow" if offset == 1 else dt.strftime("%A (%b %d)")
            condition = WMO_WEATHER_CODES.get(daily["weather_code"][offset], "varied conditions")
            return (
                f"{day_label} in {city}, expect {condition} with a high of "
                f"{daily['temperature_2m_max'][offset]}°C, a low of {daily['temperature_2m_min'][offset]}°C, "
                f"and a {daily['precipitation_probability_max'][offset]}% chance of precipitation."
            )

        lines = [f"Here is the 7-day forecast for {city}:"]
        for i in range(1, min(8, len(daily["time"]))):
            dt = datetime.strptime(daily["time"][i], "%Y-%m-%d")
            day_name = "Tomorrow" if i == 1 else dt.strftime("%A")
            condition = WMO_WEATHER_CODES.get(daily["weather_code"][i], "varied conditions")
            lines.append(
                f"- {day_name}: {condition.capitalize()}, {daily['temperature_2m_min'][i]}°C to "
                f"{daily['temperature_2m_max'][i]}°C ({daily['precipitation_probability_max'][i]}% chance of rain)"
            )
        return "\n".join(lines)

    except Exception as error:
        print("Weather error:", error)
        return "I couldn't retrieve the weather right now. Please check your internet connection."


# ============================================================
# NEWS, FACTS, JOKES, RIDDLES, WIKIPEDIA, RECOMMENDATIONS
# ============================================================

def get_news():
    import xml.etree.ElementTree as ET
    feeds = [
        "https://feeds.bbci.co.uk/news/world/rss.xml",
        "https://feeds.bbci.co.uk/news/technology/rss.xml"
    ]
    headlines = []
    for feed in feeds:
        try:
            response = requests.get(feed, headers=HEADERS, timeout=10)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            for item in root.findall(".//item")[:5]:
                title = item.findtext("title")
                if title:
                    headlines.append(title)
        except Exception as error:
            print("RSS error:", error)

    if not headlines:
        return "I couldn't retrieve the latest news right now. Please check your internet connection."
    return "Here are some recent headlines:\n" + "\n".join(f"- {title}" for title in headlines[:5])


def get_fact():
    try:
        response = requests.get(
            "https://uselessfacts.jsph.pl/api/v2/facts/random",
            params={"language": "en"}, headers={"Accept": "application/json", **HEADERS}, timeout=10
        )
        response.raise_for_status()
        data = response.json()
        fact_text = str(data.get("text") or data.get("fact") or "").strip()
        if fact_text:
            return f"Did you know? {fact_text}"
    except Exception as error:
        print("Useless Facts API error:", error)

    try:
        response = requests.get("https://factfacts.com/api.php", headers=HEADERS, timeout=10)
        response.raise_for_status()
        fact_text = str((response.json().get("fact") or {}).get("text", "")).strip()
        if fact_text:
            return f"Did you know? {fact_text}"
    except Exception as error:
        print("FactFacts API error:", error)

    return "I couldn't retrieve a random fact right now. Please check your connection and try again."


def get_joke():
    try:
        response = requests.get("https://v2.jokeapi.dev/joke/Any", params={"safe-mode": ""}, headers=HEADERS, timeout=10)
        response.raise_for_status()
        data = response.json()
        if not data.get("error"):
            if data.get("type") == "single" and data.get("joke"):
                return str(data["joke"]).strip()
            if data.get("type") == "twopart" and data.get("setup") and data.get("delivery"):
                return f"{data['setup'].strip()}\n{data['delivery'].strip()}"
    except Exception as error:
        print("JokeAPI error:", error)

    try:
        response = requests.get("https://icanhazdadjoke.com/", headers={"Accept": "application/json", **HEADERS}, timeout=10)
        response.raise_for_status()
        joke_text = str(response.json().get("joke", "")).strip()
        if joke_text:
            return joke_text
    except Exception as error:
        print("DadJoke API error:", error)

    return "I couldn't fetch a joke right now. Please check your connection and try again."


current_riddle = None


def _generate_riddle_hint(answer):
    cleaned = normalise_guess(answer)
    words = cleaned.split()
    if not words:
        return "Think carefully about the wording of the riddle."
    first_letter = words[0][0].upper()
    if len(words) == 1:
        return f"Here's a hint: the answer is a single word with {len(words[0])} letters, starting with '{first_letter}'."
    return f"Here's a hint: the answer has {len(words)} words, and the first word starts with '{first_letter}'."


def get_riddle():
    global current_riddle
    try:
        response = requests.get("https://riddles-api.vercel.app/random", headers=HEADERS, timeout=10)
        response.raise_for_status()
        data = response.json()
        question = str(data.get("riddle", "")).strip()
        answer = str(data.get("answer", "")).strip()
        if question and answer:
            current_riddle = {"question": question, "answer": answer, "hint": _generate_riddle_hint(answer)}
            return current_riddle["question"]
    except Exception as error:
        print("Riddle API error:", error)
    return "I couldn't fetch a riddle right now. Please check your connection and try again."


def normalise_guess(text):
    text = str(text).casefold().replace("\u2019", "'").strip(" \t\r\n.,!?;:\"'")
    text = re.sub(
        r"^(?:(?:ok|okay|um|hmm|well|so)[\s,]+)*"
        r"(?:(?:the|my)\s+answer\s+(?:to\s+(?:the|this)\s+riddle\s+)?(?:is|would\s+be|might\s+be)|answer\s*:)\s*",
        "", text
    )
    text = re.sub(
        r"^(?:i\s+(?:think|guess|bet|reckon)\s+(?:it'?s\s+|it\s+is\s+)?|could\s+it\s+be\s+|"
        r"it\s+(?:must|might|could)\s+be\s+|is\s+it\s+|maybe\s+|perhaps\s+|it'?s\s+|it\s+is\s+)",
        "", text
    )
    text = re.sub(r"^(?:a|an|the)\s+", "", text)
    return text.strip(" \t\r\n.,!?;:\"'")


def check_riddle(message):
    global current_riddle
    if not current_riddle:
        return "I haven't asked you a riddle yet."
    answer = current_riddle["answer"]
    if fuzz.ratio(normalise_guess(message), normalise_guess(answer)) >= 80:
        current_riddle = None
        return "Correct! Well done."
    return "Not quite! Try again, or ask me for a hint."


def reveal_riddle_answer():
    global current_riddle
    if not current_riddle:
        return "There isn't an active riddle."
    answer = current_riddle.get("answer", "I don't know!")
    current_riddle = None
    return f"The answer was: {answer}. The riddle has been cleared!"


_WIKI_LEADS = [
    r"(?:hey|hi|hello|ok|okay|so|um|please)\b[\s,]*",
    r"(?:can|could|would|will)\s+you\s+(?:please\s+)?",
    r"(?:do\s+you\s+know|i\s+(?:want|would\s+like|need)\s+to\s+(?:know|learn))\s+(?:about\s+)?",
    r"(?:what|who|where|when)(?:'s|s|\s+is|\s+are|\s+was|\s+were)(?:\s+|$)",
    r"what\s+does(?:\s+|$)",
    r"(?:what|who)\s+(?=(?:a|an|the)\s)",
    r"(?:tell|teach)\s+me\s+(?:more\s+)?about(?:\s+|$)",
    r"(?:explain|describe|define|look\s+up|search(?:\s+for)?|wiki(?:pedia)?(?:\s+search)?)(?:\s+|$)",
    r"(?:give\s+me\s+)?(?:info|information)\s+(?:on|about)(?:\s+|$)",
    r"(?:the\s+)?(?:meaning|definition)\s+of(?:\s+|$)",
]
_WIKI_TRAILERS = r"(?:\s+(?:mean|to\s+me|for\s+me|please|on\s+wikipedia))+$"


def extract_wikipedia_topic(message):
    topic = message.strip().replace("\u2019", "'")
    stripped_any = False
    changed = True
    while changed:
        changed = False
        for lead in _WIKI_LEADS:
            new_topic = re.sub(r"^" + lead, "", topic, flags=re.I)
            if new_topic != topic:
                topic, changed, stripped_any = new_topic, True, True
    if stripped_any:
        topic = re.sub(r"^(?:a|an|the)\s+", "", topic, flags=re.I)
    topic = topic.strip(" ?.!,")
    if stripped_any:
        topic = re.sub(r"\s+(?:is|are)$", "", topic, flags=re.I)
    topic = re.sub(_WIKI_TRAILERS, "", topic, flags=re.I)
    return topic.strip(" ?.!,")


def fetch_wikipedia_summary(title):
    url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_"), safe="")
    response = requests.get(url, headers=HEADERS, timeout=10)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json().get("extract") or ""


def find_wikipedia_title(topic):
    response = requests.get(
        "https://en.wikipedia.org/w/rest.php/v1/search/title",
        params={"q": topic, "limit": 1}, headers=HEADERS, timeout=10
    )
    response.raise_for_status()
    pages = response.json().get("pages", [])
    return pages[0].get("key") if pages else None


def search_wikipedia(message):
    topic = extract_wikipedia_topic(message)
    if not topic:
        return "What topic would you like to learn about?"
    try:
        extract = fetch_wikipedia_summary(topic)
        if extract is None:
            title = find_wikipedia_title(topic)
            if title:
                extract = fetch_wikipedia_summary(title)
        if extract is None:
            return f"I couldn't find '{topic}' on Wikipedia."
        if not extract:
            return "I found the page, but couldn't retrieve a summary."
        return extract[:1500]
    except Exception as error:
        print("Wikipedia error:", error)
        return "I couldn't access Wikipedia right now. Please check your internet connection."


def recommend_book(message):
    with PROCESS_LOCK:
        prefs = memory_mgr.memory["preferences"]
        disliked = {str(item).casefold() for item in prefs.get("disliked_genres", [])}
        genres = [item for item in prefs.get("book_genres", []) if str(item).casefold() not in disliked]

    requested = next((genre for genre in genres if genre.casefold() in message.casefold()), None)
    if not requested:
        requested = random.choice(genres) if genres else "fiction"

    try:
        response = requests.get(
            "https://openlibrary.org/search.json",
            params={"subject": requested, "limit": 10, "fields": "title,author_name,first_publish_year"},
            timeout=10
        )
        response.raise_for_status()
        books = response.json().get("docs", [])
        if not books:
            return f"I couldn't find any books matching {requested}."
        book = random.choice(books)
        title = book.get("title", "Unknown title")
        author = (book.get("author_name") or ["Unknown author"])[0]
        return f"I recommend {title} by {author} (via Open Library)."
    except Exception as error:
        print("Book error:", error)
        return "I couldn't retrieve book recommendations right now."


def recommend_music(message):
    with PROCESS_LOCK:
        prefs = memory_mgr.memory["preferences"]
        disliked = {str(item).casefold() for item in prefs.get("disliked_genres", [])}
        genres = [item for item in prefs.get("music_genres", []) if str(item).casefold() not in disliked]

    requested = next((genre for genre in genres if genre.casefold() in message.casefold()), None)
    if not requested:
        requested = random.choice(genres) if genres else "rock"

    try:
        response = requests.get(
            "https://musicbrainz.org/ws/2/artist/",
            params={"query": f'tag:"{requested}"', "fmt": "json", "limit": 20},
            headers=HEADERS, timeout=10
        )
        response.raise_for_status()
        artists = response.json().get("artists", [])
        if not artists:
            return f"I couldn't find artists associated with {requested}."
        artist = random.choice(artists)
        return f"You might enjoy {artist['name']} — they're associated with {requested} music."
    except Exception as error:
        print("Music error:", error)
        return "I couldn't retrieve music recommendations right now."


# ============================================================
# CALCULATOR, BRIEFING, AND APP / FILE LAUNCHER
# ============================================================

OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
UNARY_OPERATORS = {ast.USub: operator.neg, ast.UAdd: operator.pos}


def calculate(expression):
    expr = re.sub(r"^(?:calculate|compute|evaluate|work\s+out|what\s+is)\s+", "", expression.casefold()).strip(" ?.")
    replacements = {"multiplied by": "*", "times": "*", "divided by": "/", "plus": "+", "minus": "-", "x": "*"}
    for phrase, symbol in replacements.items():
        expr = expr.replace(phrase, symbol)

    try:
        tree = ast.parse(expr, mode="eval")

        def evaluate(node):
            if isinstance(node, ast.Expression):
                return evaluate(node.body)
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                return node.value
            if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY_OPERATORS:
                return UNARY_OPERATORS[type(node.op)](evaluate(node.operand))
            if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
                return OPERATORS[type(node.op)](evaluate(node.left), evaluate(node.right))
            raise ValueError("Unsupported expression")

        return str(evaluate(tree))
    except Exception:
        return "I couldn't calculate that. Please provide a basic arithmetic expression."


def morning_briefing():
    return (
        append_address("Good morning!", address_user(formal=True))
        + " Here's your daily briefing.\n\n"
        + get_fact()
        + "\n\nWeather:\n"
        + get_weather(force_today=True)
        + "\n\nNews:\n"
        + get_news()
    )


_SHORTCUT_CACHE = None
IGNORED_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", ".idea", ".vscode", "appdata", "$recycle.bin", "windows"}


def _start_menu_shortcuts():
    start_menu_paths = [
        os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%AppData%\Microsoft\Windows\Start Menu\Programs")
    ]
    for base_path in start_menu_paths:
        if not os.path.isdir(base_path):
            continue
        for root, _dirs, files in os.walk(base_path):
            for filename in files:
                if filename.casefold().endswith((".lnk", ".url", ".appref-ms")):
                    yield os.path.splitext(filename)[0], os.path.join(root, filename)


def _get_cached_shortcuts():
    global _SHORTCUT_CACHE
    if _SHORTCUT_CACHE is None:
        _SHORTCUT_CACHE = list(_start_menu_shortcuts())
    return _SHORTCUT_CACHE


def _fast_find_target(roots, target_name, max_depth=4):
    target_lower = target_name.casefold()
    partial_folder = None
    partial_file = None

    for base in roots:
        base_depth = len(Path(base).parts)
        for root, dirs, files in os.walk(base):
            current_depth = len(Path(root).parts) - base_depth
            if current_depth >= max_depth:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if not d.startswith(".") and d.casefold() not in IGNORED_DIRS]

            for d in dirs:
                d_lower = d.casefold()
                if d_lower == target_lower:
                    return os.path.join(root, d), "folder"
                if partial_folder is None and target_lower in d_lower:
                    partial_folder = os.path.join(root, d)

            for f in files:
                stem_lower = Path(f).stem.casefold()
                f_lower = f.casefold()
                if f_lower == target_lower or stem_lower == target_lower:
                    return os.path.join(root, f), "file"
                if partial_file is None and target_lower in f_lower:
                    partial_file = os.path.join(root, f)

    if partial_folder:
        return partial_folder, "folder"
    if partial_file:
        return partial_file, "file"
    return None, None


def find_and_launch_app(app_name):
    raw_target = str(app_name).strip().strip(chr(34) + chr(39) + "“”")
    if not raw_target:
        return "Tell me which application, file, or folder you'd like me to open."

    candidate = Path(os.path.expandvars(os.path.expanduser(raw_target)))
    try:
        if candidate.exists():
            os.startfile(str(candidate.resolve()))
            return f"Opening {candidate.name or str(candidate)}!"
    except (OSError, ValueError) as error:
        return f"I found that path, but Windows couldn't open it: {error}"

    target = raw_target.casefold().strip()
    builtin = {
        "notepad": "notepad.exe", "calculator": "calc.exe", "calc": "calc.exe",
        "paint": "mspaint.exe", "file explorer": "explorer.exe", "explorer": "explorer.exe",
        "task manager": "taskmgr.exe", "command prompt": "cmd.exe", "terminal": "wt.exe"
    }
    if target in builtin:
        import subprocess
        try:
            subprocess.Popen([builtin[target]])
            return f"Opening {raw_target}!"
        except OSError:
            pass

    shortcuts = _get_cached_shortcuts()
    if shortcuts:
        names = [name for name, _path in shortcuts]
        match = process.extractOne(target, [name.casefold() for name in names], scorer=fuzz.ratio, score_cutoff=78)
        if match:
            index = [name.casefold() for name in names].index(match[0])
            display_name, shortcut_path = shortcuts[index]
            try:
                os.startfile(shortcut_path)
                return f"Opening {display_name}!"
            except OSError:
                pass

    found_path, kind = _fast_find_target(_default_search_roots(), raw_target, max_depth=4)
    if found_path:
        try:
            os.startfile(found_path)
            return f"Opening {kind} {Path(found_path).name} ({found_path})!"
        except OSError as error:
            return f"I found {found_path}, but Windows couldn't open it: {error}"

    return (
        f"I couldn't find '{raw_target}' as a file, folder, or installed application. "
        "You can provide its full path in quotation marks."
    )


# ============================================================
# DESKTOP ACTION ADAPTERS
# ============================================================

def _extract_quoted_path(message):
    match = re.search(r'["“](.+?)["”]', message)
    return Path(os.path.expandvars(os.path.expanduser(match.group(1)))) if match else None


def _default_search_roots():
    home = Path.home()
    return [p for p in (home / "Desktop", home / "Documents", home / "Downloads") if p.exists()]


def search_files_from_message(message):
    quoted = _extract_quoted_path(message)
    root = quoted if quoted and quoted.is_dir() else None
    name_match = re.search(r'\b(?:called|named|file)\s+([A-Za-z0-9_. -]+?)(?:\s+in\s+|\s+on\s+|$)', message, re.I)
    name = name_match.group(1).strip(" .") if name_match else None
    ext_match = re.search(r'\b(pdf|docx?|xlsx?|pptx?|txt|csv|png|jpe?g|zip)\b', message, re.I)
    extension = ext_match.group(1) if ext_match else None
    results = []
    roots = [root] if root else _default_search_roots()
    for base in roots:
        results.extend(search_files(base, name=name, extension=extension, limit=15))
    if not results:
        return "I couldn't find matching files in Desktop, Documents, or Downloads."
    return "I found these files:\n" + "\n".join(f"- {item['name']} — {item['path']}" for item in results[:15])


def search_folders_from_message(message):
    quoted = _extract_quoted_path(message)
    roots = [quoted] if quoted and quoted.is_dir() else [Path.home()]
    words = re.findall(r'[A-Za-z0-9_-]+', message)
    ignored = {"find", "folder", "folders", "search", "for", "where", "is", "my", "the", "project"}
    query = next((w for w in reversed(words) if w.casefold() not in ignored), "")
    results = []
    for base in roots:
        results.extend(search_folders(base, query=query, limit=15))
    if not results:
        return "I couldn't find a matching folder."
    return "Matching folders:\n" + "\n".join(f"- {p}" for p in results[:15])


def summarize_from_message(message):
    path = _extract_quoted_path(message)
    if path is None:
        match = re.search(r'\b(?:folder|file)\s+(.+)$', message, re.I)
        if match:
            candidate = Path(os.path.expandvars(os.path.expanduser(match.group(1).strip().strip('"'))))
            if candidate.exists():
                path = candidate
    if path is None:
        return 'Please give me a folder or file path in quotation marks, for example: summarise "C:\\Users\\You\\Downloads".'
    return summarize_path(path)

# ============================================================
# INTENT DISPATCHER
# ============================================================

def dispatch_intent(intent, message):
    if intent == "location_query":
        return get_saved_location()
    if intent == "location_update":
        return update_location_from_message(message)
    if intent == "observer_query":
        return get_observer_name()
    if intent == "observer_update":
        return update_observer_name_from_message(message)
    if intent == "observer_clear":
        return clear_observer_name()
    if intent == "name_query":
        return get_saved_name()
    if intent == "name_update":
        return update_name_from_message(message)
    if intent == "name_clear":
        return clear_saved_name(message)
    if intent == "preferences_query":
        return get_preferences_summary()
    if intent == "preferences_clear":
        return clear_saved_preferences()
    if intent == "preferences_update":
        return update_preferences_from_message(message)
    if intent == "memory_query":
        return memory_mgr.get_full_memory_summary()
    if intent == "memory_remember_fact":
        match = re.match(r"^(?:please\s+)?(?:remember\s+(?:that|this)|make\s+a\s+note\s+that|note\s+that)\s+(.+)$", message.strip(), re.I)
        return memory_mgr.remember_fact(match.group(1) if match else message)
    if intent == "memory_correct":
        match = re.search(r"(?:change|update|correct)\s+(?:memory|fact|note|that)?\s*(.+?)\s+(?:to|into)\s+(.+)$", message.strip(), re.I)
        if match:
            return memory_mgr.correct_memory(match.group(1), match.group(2))
        return "Tell me what to update, e.g. 'Correct fact: old info to new info'."
    if intent == "memory_forget":
        match = re.match(r"^(?:please\s+)?forget\s+(?:about\s+|that\s+)?(.+)$", message.strip(), re.I)
        return memory_mgr.forget_memory_item(match.group(1) if match else "")
    if intent == "weather":
        return get_weather(message)
    if intent == "news":
        return get_news()
    if intent == "fact":
        return get_fact()
    if intent == "joke":
        return get_joke()
    if intent == "riddle":
        return get_riddle()
    if intent == "riddle_hint":
        return current_riddle.get("hint", "I don't have a hint for this riddle.") if current_riddle else "There isn't an active riddle at the moment."
    if intent == "riddle_reveal":
        return reveal_riddle_answer()
    if intent == "riddle_answer":
        return check_riddle(message)
    if intent == "wikipedia":
        return search_wikipedia(message)
    if intent == "books":
        return recommend_book(message)
    if intent == "music":
        return recommend_music(message)
    if intent == "calculator":
        return calculate(message)
    if intent == "app_launch":
        match = re.search(r"\b(?:open|launch|start)\s+(.+)$", message, re.I)
        return find_and_launch_app(match.group(1)) if match else "Which application would you like me to open?"
    if intent == "morning":
        return morning_briefing()
    if intent == "file_search":
        return search_files_from_message(message)
    if intent == "folder_search":
        return search_folders_from_message(message)
    if intent == "file_summary":
        return summarize_from_message(message)
    if intent == "duplicate_search":
        return duplicates_from_message(message)
    if intent == "folder_organize":
        return organize_from_message(message)
    if intent == "folder_undo":
        return undo_organization_from_message()
    if intent == "_confirm_organize":
        match = re.fullmatch(r"\s*confirm\s+organi[sz]e\s+([A-Za-z0-9_-]+)\s*", message, re.I)
        return execute_approved_plan(match.group(1)) if match else "Approval command not recognised."
    if intent == "_cancel_organize":
        match = re.fullmatch(r"\s*cancel\s+organi[sz]e\s+([A-Za-z0-9_-]+)\s*", message, re.I)
        return "Pending organisation cancelled." if match and cancel_plan(match.group(1)) else "No matching pending plan was found."
    if intent == "_confirm_undo":
        match = re.fullmatch(r"\s*confirm\s+undo\s+([A-Za-z0-9_-]+)\s*", message, re.I)
        return execute_undo_plan(match.group(1)) if match else "Undo approval command not recognised."
    if intent == "window_list":
        return custom_list_windows()
    if intent == "window_minimize_all":
        return custom_minimize_all()
    if intent == "window_maximize_all":
        return custom_maximize_all()
    return None


# ============================================================
# MAIN 10-STEP MESSAGE PROCESSOR
# ============================================================

def process_message(message):
    # 1. Receive the user's message
    raw_text = (message or "").strip()
    if not raw_text:
        return "I didn't catch that."

    if raw_text == "__MORNING__":
        return dispatch_intent("morning", raw_text)

    # 2. Clean up text and handle minor spelling mistakes
    text = strip_observer_wake_word(raw_text)
    cleaned_text = correct_typos(text)
    if cleaned_text != text:
        print(f"[TYPO] {text!r} -> {cleaned_text!r}")
    text = cleaned_text

    # 3 & 4 & 5. Identify intent, check conversation context, and distinguish command vs chat
    context = memory_mgr.get_recent_context_summary()
    
    reply = None
    intent = None
    is_command = False
    topic = None

    lowered_text = text.casefold()
    if re.search(r"\blist\s+windows?\b|\bshow\s+windows?\b|\bwhat\s+windows\b", lowered_text):
        raw_result = custom_list_windows()
        intent = "window_list"
        is_command = True
        topic = "windows"
    elif re.search(r"\bminimi[sz]e\b|\bmin\b", lowered_text):
        if re.search(r"\b(?:all|everything)\b", lowered_text):
            raw_result = custom_minimize_all()
            intent = "window_minimize_all"
        else:
            raw_result = custom_minimize_window(text)
            intent = "window_minimize"
        is_command = True
        topic = "windows"
    elif re.search(r"\bmaximi[sz]e\b|\bmax\b", lowered_text):
        if re.search(r"\b(?:all|everything)\b", lowered_text):
            raw_result = custom_maximize_all()
            intent = "window_maximize_all"
        else:
            raw_result = custom_maximize_window(text)
            intent = "window_maximize"
        is_command = True
        topic = "windows"
    else:
        intent, is_command, topic = router.classify(text, context, has_active_riddle=bool(current_riddle))

    print(f"[ROUTE] mood={dialogue.current_mood} | intent={intent} | cmd={is_command} | topic={topic}")

    # 6 & 7. Execute functional command or generate conversational dialogue
    if is_command and intent is not None:
        if "window_" not in intent and 'raw_result' not in locals():
            raw_result = dispatch_intent(intent, text)
        if raw_result is not None:
            memory_mgr.last_command_executed = intent
            reply = dialogue.wrap_command_response(intent, raw_result, text)

    if reply is None:
        if intent == "chat_greeting":
            reply = dialogue.handle_greeting(text)
        elif intent == "chat_goodbye":
            reply = dialogue.handle_goodbye()
        elif intent == "chat_ack":
            reply = dialogue.handle_acknowledgement(text, context)
        elif intent == "chat_smalltalk":
            reply = dialogue.handle_smalltalk(text)
        elif intent == "chat_followup_reply":
            reply = dialogue.handle_followup_reply(text, context)
        elif intent == "mood_query":
            reply = dialogue.handle_mood_query()
        else:
            sync_rivescript_user()
            rs_reply = rs.reply("localuser", text)
            if rs_reply.startswith("EXEC_APP:"):
                app = rs_reply.replace("EXEC_APP:", "").strip()
                raw_result = find_and_launch_app(app)
                reply = dialogue.wrap_command_response("app_launch", raw_result, text)
            else:
                reply = dialogue.handle_fallback(text, rs_reply, context)
                reply = personalize_reply(reply)

    # 8. Update short-term memory
    memory_mgr.record_turn(text, reply, intent, topic)

    # 9. Save relevant long-term memories (avoid saving trivial noise)
    memory_mgr.touch_interaction()
    if topic and topic not in ("identity", "memory", "apps", "files", "windows"):
        memory_mgr.record_topic_mention(topic, snippet=text if not is_command else None)

    # 10. Update the creature's mood
    dialogue.update_mood_after_turn(intent, text)

    return reply


# ============================================================
# HTTP SERVER
# ============================================================

MAX_REQUEST_BYTES = 64 * 1024


class CreatureHandler(BaseHTTPRequestHandler):
    server_version = "ObserverBackend/1.0"
    sys_version = ""

    def _send_text(self, status, message):
        payload = str(message).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        route = urllib.parse.urlsplit(self.path).path
        if route == "/health":
            self._send_text(200, "Creature backend online")
        elif route == "/idle":
            with PROCESS_LOCK:
                idle_msg = dialogue.get_idle_dialogue() or ""
            self._send_text(200, idle_msg)
        else:
            self._send_text(404, "Not found")

    def do_POST(self):
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._send_text(411, "Content-Length is required.")
            return
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            self._send_text(400, "Invalid Content-Length.")
            return

        if length < 0:
            self._send_text(400, "Invalid Content-Length.")
            return
        if length > MAX_REQUEST_BYTES:
            self._send_text(413, "Request is too large.")
            return

        try:
            body = self.rfile.read(length)
            if len(body) != length:
                self._send_text(400, "Incomplete request body.")
                return
            message = body.decode("utf-8").strip()
        except UnicodeDecodeError:
            self._send_text(400, "Request body must be valid UTF-8.")
            return

        print(f"[REQUEST] Received {len(message)} characters", flush=True)
        try:
            with PROCESS_LOCK:
                reply = process_message(message)
            response = str(reply)
            print(f"[REPLY] Sent {len(response)} characters", flush=True)
            self._send_text(200, response)
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                self._send_text(500, "An internal backend error occurred.")
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def log_message(self, format, *args):
        print("[HTTP]", format % args, flush=True)


# ============================================================
# STARTUP
# ============================================================

def run_server():
    server = ThreadingHTTPServer(("127.0.0.1", 8765), CreatureHandler)
    server.daemon_threads = True
    print("Observer backend running at http://127.0.0.1:8765", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nObserver backend shutting down...", flush=True)
    finally:
        server.server_close()
        print("Observer backend stopped.", flush=True)


if __name__ == "__main__":
    run_server()