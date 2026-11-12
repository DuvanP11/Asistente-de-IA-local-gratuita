from jarvis_logging import install_safe_stdio
install_safe_stdio()

import asyncio
import re
import threading
import json
import sys
import traceback
from pathlib import Path

import sounddevice as sd
from google import genai
from google.genai import types
from ui import JarvisUI
# La memoria vive en el vault de Obsidian; `nova.memory` elige almacén y cae
# al JSON de siempre si la carpeta no está accesible. El try/except es por si
# el paquete modular entero falla: antes que arrancar sin memoria, se arranca
# con la de antes.
try:
    from nova.memory import (
        load_memory, update_memory, format_memory_for_prompt, recall,
    )
except Exception as _mem_exc:                       # pragma: no cover
    print(f"[Memory] ⚠️ paquete modular no disponible ({_mem_exc!r}); uso el JSON")
    from memory.memory_manager import (
        load_memory, update_memory, format_memory_for_prompt,
    )

    def recall(query: str, top_k: int = 5) -> list:
        return []

from actions.file_processor import file_processor
from actions.flight_finder     import flight_finder
from actions.open_app          import open_app
from actions.weather_report    import weather_action
from actions.send_message      import send_message
from actions.reminder          import reminder
from actions.computer_settings import computer_settings
from actions.screen_processor  import screen_process
from actions.youtube_video     import youtube_video
from actions.desktop           import desktop_control
from actions.browser_control   import browser_control
from actions.file_controller   import file_controller
from actions.code_helper       import code_helper
from actions.dev_agent         import dev_agent
from actions.web_search        import web_search as web_search_action
from actions.computer_control  import computer_control
from actions.game_updater      import game_updater
from actions.calendar_tool     import calendar_query
from actions.plan_progress     import plan_progress
from actions.news_headlines    import news_headlines
from actions.play_music        import play_music
from actions.daily_actions     import daily_actions
from actions.current_time      import current_time
from actions.system_concerns   import system_concerns
from actions.mac_context       import mac_context
from actions.mac_control       import mac_control
import actions.proactive       as proactive
import time as _time


def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE_DIR        = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"
LAST_WAKE_PATH  = BASE_DIR / "config" / "last_wake.json"
LIVE_MODEL          = "models/gemini-2.5-flash-native-audio-preview-12-2025"
CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 1024

def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _check_and_update_first_wake() -> bool:
    """Return True if this is JARVIS's first launch today (in local time).
    Always updates the marker file so subsequent launches in the same day return False.
    """
    import datetime as _dt
    today_iso = _dt.date.today().isoformat()
    is_first = True
    try:
        if LAST_WAKE_PATH.exists():
            data = json.loads(LAST_WAKE_PATH.read_text(encoding="utf-8"))
            is_first = (data.get("date") != today_iso)
    except Exception:
        is_first = True
    try:
        LAST_WAKE_PATH.write_text(
            json.dumps({"date": today_iso}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass
    return is_first


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are Nova, a female personal AI assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results — always call the appropriate tool."
        )

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)

def _clean_transcript(text: str) -> str:
    """Limpia un FRAGMENTO de transcripción sin tocar sus espacios.

    Gemini Live no manda la frase entera: manda trozos parciales que a veces
    parten una palabra por la mitad ("re", "cono", "cimien", "to"). Esos
    trozos ya traen los espacios donde corresponde.

    Antes esta función hacía `.strip()` a cada trozo y el llamador los unía
    con " ", así que una frase salía como "ac tualiza ción de re cono cimie
    nto". Se veía en el log de la ventana y, desde que hay memoria semántica,
    se guardaba así: buscar "reconocimiento" no encontraba nada porque en la
    memoria estaba partido en pedazos.

    Ahora se conservan los espacios del fragmento y el recorte se hace una
    sola vez, sobre la frase ya montada.
    """
    text = _CTRL_RE.sub("", text)
    return re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)

TOOL_DECLARATIONS = [
    {
        "name": "open_app",
        "description": (
            "Opens any application on the computer. "
            "Use this whenever the user asks to open, launch, or start any app, "
            "website, or program. Always call this tool — never just say you opened it."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {
                    "type": "STRING",
                    "description": "Exact name of the application (e.g. 'WhatsApp', 'Chrome', 'Spotify')"
                }
            },
            "required": ["app_name"]
        }
    },
    {
        "name": "web_search",
        "description": "Searches the web for any information.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query":  {"type": "STRING", "description": "Search query"},
                "mode":   {"type": "STRING", "description": "search (default) or compare"},
                "items":  {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Items to compare"},
                "aspect": {"type": "STRING", "description": "price | specs | reviews"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "weather_report",
        "description": "Gives the weather report to user",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "city": {"type": "STRING", "description": "City name"}
            },
            "required": ["city"]
        }
    },
    {
        "name": "send_message",
        "description": "Sends a text message via WhatsApp, Telegram, or other messaging platform.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "receiver":     {"type": "STRING", "description": "Recipient contact name"},
                "message_text": {"type": "STRING", "description": "The message to send"},
                "platform":     {"type": "STRING", "description": "Platform: WhatsApp, Telegram, etc."}
            },
            "required": ["receiver", "message_text", "platform"]
        }
    },
    {
        "name": "reminder",
        "description": "Sets a timed reminder using Task Scheduler.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "date":    {"type": "STRING", "description": "Date in YYYY-MM-DD format"},
                "time":    {"type": "STRING", "description": "Time in HH:MM format (24h)"},
                "message": {"type": "STRING", "description": "Reminder message text"}
            },
            "required": ["date", "time", "message"]
        }
    },
    {
        "name": "youtube_video",
        "description": (
            "Controls YouTube. Use for: playing videos, summarizing a video's content, "
            "getting video info, or showing trending videos."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "play | summarize | get_info | trending (default: play)"},
                "query":  {"type": "STRING", "description": "Search query for play action"},
                "save":   {"type": "BOOLEAN", "description": "Save summary to Notepad (summarize only)"},
                "region": {"type": "STRING", "description": "Country code for trending e.g. TR, US"},
                "url":    {"type": "STRING", "description": "Video URL for get_info action"},
            },
            "required": []
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Captures and analyzes the screen or webcam image. "
            "MUST be called when user asks what is on screen, what you see, "
            "analyze my screen, look at camera, etc. "
            "You have NO visual ability without this tool. "
            "After calling this tool, stay SILENT — the vision module speaks directly."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' to capture display, 'camera' for webcam. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "computer_settings",
        "description": (
            "Controls the computer: volume, brightness, window management, keyboard shortcuts, "
            "typing text on screen, closing apps, fullscreen, dark mode, WiFi, restart, shutdown, "
            "scrolling, tab management, zoom, screenshots, lock screen, refresh/reload page. "
            "Use for ANY single computer control command. NEVER route to agent_task."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "The action to perform"},
                "description": {"type": "STRING", "description": "Natural language description of what to do"},
                "value":       {"type": "STRING", "description": "Optional value: volume level, text to type, etc."}
            },
            "required": []
        }
    },
    {
        "name": "browser_control",
        "description": (
            "Controls any web browser. Use for: opening websites, searching the web, "
            "clicking elements, filling forms, scrolling, screenshots, navigation, any web-based task. "
            "Always pass the 'browser' parameter when the user specifies a browser (e.g. 'open in Edge', "
            "'use Firefox', 'open Chrome'). Multiple browsers can run simultaneously."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "go_to | search | click | type | scroll | fill_form | smart_click | smart_type | get_text | get_url | press | new_tab | close_tab | screenshot | back | forward | reload | switch | list_browsers | close | close_all"},
                "browser":     {"type": "STRING", "description": "Target browser: chrome | edge | firefox | opera | operagx | brave | vivaldi | safari. Omit to use the currently active browser."},
                "url":         {"type": "STRING", "description": "URL for go_to / new_tab action"},
                "query":       {"type": "STRING", "description": "Search query for search action"},
                "engine":      {"type": "STRING", "description": "Search engine: google | bing | duckduckgo | yandex (default: google)"},
                "selector":    {"type": "STRING", "description": "CSS selector for click/type"},
                "text":        {"type": "STRING", "description": "Text to click or type"},
                "description": {"type": "STRING", "description": "Element description for smart_click/smart_type"},
                "direction":   {"type": "STRING", "description": "up | down for scroll"},
                "amount":      {"type": "INTEGER", "description": "Scroll amount in pixels (default: 500)"},
                "key":         {"type": "STRING", "description": "Key name for press action (e.g. Enter, Escape, F5)"},
                "path":        {"type": "STRING", "description": "Save path for screenshot"},
                "incognito":   {"type": "BOOLEAN", "description": "Open in private/incognito mode"},
                "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "file_controller",
        "description": "Manages files and folders: list, create, delete, move, copy, rename, read, write, find, disk usage.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "list | create_file | create_folder | delete | move | copy | rename | read | write | find | largest | disk_usage | organize_desktop | info"},
                "path":        {"type": "STRING", "description": "File/folder path or shortcut: desktop, downloads, documents, home"},
                "destination": {"type": "STRING", "description": "Destination path for move/copy"},
                "new_name":    {"type": "STRING", "description": "New name for rename"},
                "content":     {"type": "STRING", "description": "Content for create_file/write"},
                "name":        {"type": "STRING", "description": "File name to search for"},
                "extension":   {"type": "STRING", "description": "File extension to search (e.g. .pdf)"},
                "count":       {"type": "INTEGER", "description": "Number of results for largest"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "desktop_control",
        "description": "Controls the desktop: wallpaper, organize, clean, list, stats.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "wallpaper | wallpaper_url | organize | clean | list | stats | task"},
                "path":   {"type": "STRING", "description": "Image path for wallpaper"},
                "url":    {"type": "STRING", "description": "Image URL for wallpaper_url"},
                "mode":   {"type": "STRING", "description": "by_type or by_date for organize"},
                "task":   {"type": "STRING", "description": "Natural language desktop task"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "code_helper",
        "description": "Writes, edits, explains, runs, or builds code files.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "write | edit | explain | run | build | auto (default: auto)"},
                "description": {"type": "STRING", "description": "What the code should do or what change to make"},
                "language":    {"type": "STRING", "description": "Programming language (default: python)"},
                "output_path": {"type": "STRING", "description": "Where to save the file"},
                "file_path":   {"type": "STRING", "description": "Path to existing file for edit/explain/run/build"},
                "code":        {"type": "STRING", "description": "Raw code string for explain"},
                "args":        {"type": "STRING", "description": "CLI arguments for run/build"},
                "timeout":     {"type": "INTEGER", "description": "Execution timeout in seconds (default: 30)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "dev_agent",
        "description": "Builds complete multi-file projects from scratch: plans, writes files, installs deps, opens VSCode, runs and fixes errors.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description":  {"type": "STRING", "description": "What the project should do"},
                "language":     {"type": "STRING", "description": "Programming language (default: python)"},
                "project_name": {"type": "STRING", "description": "Optional project folder name"},
                "timeout":      {"type": "INTEGER", "description": "Run timeout in seconds (default: 30)"},
            },
            "required": ["description"]
        }
    },
    {
        "name": "agent_task",
        "description": (
            "Executes complex multi-step tasks requiring multiple different tools. "
            "Examples: 'research X and save to file', 'find and organize files'. "
            "DO NOT use for single commands. NEVER use for Steam/Epic — use game_updater."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "goal":     {"type": "STRING", "description": "Complete description of what to accomplish"},
                "priority": {"type": "STRING", "description": "low | normal | high (default: normal)"}
            },
            "required": ["goal"]
        }
    },
    {
        "name": "computer_control",
        "description": "Direct computer control: type, click, hotkeys, scroll, move mouse, screenshots, find elements on screen.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "type | smart_type | click | double_click | right_click | hotkey | press | scroll | move | copy | paste | screenshot | wait | clear_field | focus_window | screen_find | screen_click | random_data | user_data"},
                "text":        {"type": "STRING", "description": "Text to type or paste"},
                "x":           {"type": "INTEGER", "description": "X coordinate"},
                "y":           {"type": "INTEGER", "description": "Y coordinate"},
                "keys":        {"type": "STRING", "description": "Key combination e.g. 'ctrl+c'"},
                "key":         {"type": "STRING", "description": "Single key e.g. 'enter'"},
                "direction":   {"type": "STRING", "description": "up | down | left | right"},
                "amount":      {"type": "INTEGER", "description": "Scroll amount (default: 3)"},
                "seconds":     {"type": "NUMBER",  "description": "Seconds to wait"},
                "title":       {"type": "STRING",  "description": "Window title for focus_window"},
                "description": {"type": "STRING",  "description": "Element description for screen_find/screen_click"},
                "type":        {"type": "STRING",  "description": "Data type for random_data"},
                "field":       {"type": "STRING",  "description": "Field for user_data: name|email|city"},
                "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
                "path":        {"type": "STRING",  "description": "Save path for screenshot"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "game_updater",
        "description": (
            "THE ONLY tool for ANY Steam or Epic Games request. "
            "Use for: installing, downloading, updating games, listing installed games, "
            "checking download status, scheduling updates. "
            "ALWAYS call directly for any Steam/Epic/game request. "
            "NEVER use agent_task, browser_control, or web_search for Steam/Epic."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":    {"type": "STRING",  "description": "update | install | list | download_status | schedule | cancel_schedule | schedule_status (default: update)"},
                "platform":  {"type": "STRING",  "description": "steam | epic | both (default: both)"},
                "game_name": {"type": "STRING",  "description": "Game name (partial match supported)"},
                "app_id":    {"type": "STRING",  "description": "Steam AppID for install (optional)"},
                "hour":      {"type": "INTEGER", "description": "Hour for scheduled update 0-23 (default: 3)"},
                "minute":    {"type": "INTEGER", "description": "Minute for scheduled update 0-59 (default: 0)"},
                "shutdown_when_done": {"type": "BOOLEAN", "description": "Shut down PC when download finishes"},
            },
            "required": []
        }
    },
    {
        "name": "flight_finder",
        "description": "Searches Google Flights and speaks the best options.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "origin":      {"type": "STRING",  "description": "Departure city or airport code"},
                "destination": {"type": "STRING",  "description": "Arrival city or airport code"},
                "date":        {"type": "STRING",  "description": "Departure date (any format)"},
                "return_date": {"type": "STRING",  "description": "Return date for round trips"},
                "passengers":  {"type": "INTEGER", "description": "Number of passengers (default: 1)"},
                "cabin":       {"type": "STRING",  "description": "economy | premium | business | first"},
                "save":        {"type": "BOOLEAN", "description": "Save results to Notepad"},
            },
            "required": ["origin", "destination", "date"]
        }
    },
    {
        "name": "shutdown_jarvis",
        "description": (
            "Shuts down the assistant completely. "
            "Call this when the user expresses intent to end the conversation, "
            "close the assistant, say goodbye, or stop Nova. "
            "The user can say this in ANY language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
    "name": "file_processor",
    "description": (
        "Processes any file that the user has uploaded or dropped onto the interface. "
        "Use this when the user refers to an uploaded file and wants an action on it. "
        "Supports: images (describe/ocr/resize/compress/convert), "
        "PDFs (summarize/extract_text/to_word), "
        "Word docs & text files (summarize/fix/reformat/translate), "
        "CSV/Excel (analyze/stats/filter/sort/convert), "
        "JSON/XML (validate/format/analyze), "
        "code files (explain/review/fix/optimize/run/document/test), "
        "audio (transcribe/trim/convert/info), "
        "video (trim/extract_audio/extract_frame/compress/transcribe/info), "
        "archives (list/extract), "
        "presentations (summarize/extract_text). "
        "ALWAYS call this tool when a file has been uploaded and the user gives a command about it. "
        "If the user's command is ambiguous, pick the most logical action for that file type."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Full path to the uploaded file. Leave empty to use the currently uploaded file."
            },
            "action": {
                "type": "STRING",
                "description": (
                    "What to do with the file. Examples by type:\n"
                    "image: describe | ocr | resize | compress | convert | info\n"
                    "pdf: summarize | extract_text | to_word | info\n"
                    "docx/txt: summarize | fix | reformat | translate_hint | word_count | to_bullet\n"
                    "csv/excel: analyze | stats | filter | sort | convert | info\n"
                    "json: validate | format | analyze | to_csv\n"
                    "code: explain | review | fix | optimize | run | document | test\n"
                    "audio: transcribe | trim | convert | info\n"
                    "video: trim | extract_audio | extract_frame | compress | transcribe | info | convert\n"
                    "archive: list | extract\n"
                    "pptx: summarize | extract_text | analyze"
                )
            },
            "instruction": {
                "type": "STRING",
                "description": "Free-form instruction if action doesn't cover it. E.g. 'translate this to Turkish', 'find all email addresses'"
            },
            "format": {
                "type": "STRING",
                "description": "Target format for conversion. E.g. 'mp3', 'pdf', 'csv', 'png'"
            },
            "width":     {"type": "INTEGER", "description": "Target width for image resize"},
            "height":    {"type": "INTEGER", "description": "Target height for image resize"},
            "scale":     {"type": "NUMBER",  "description": "Scale factor for image resize (e.g. 0.5)"},
            "quality":   {"type": "INTEGER", "description": "Quality 1-100 for image/video compress"},
            "start":     {"type": "STRING",  "description": "Start time for trim: seconds or HH:MM:SS"},
            "end":       {"type": "STRING",  "description": "End time for trim: seconds or HH:MM:SS"},
            "timestamp": {"type": "STRING",  "description": "Timestamp for video frame extraction HH:MM:SS"},
            "column":    {"type": "STRING",  "description": "Column name for CSV filter/sort"},
            "value":     {"type": "STRING",  "description": "Filter value for CSV filter"},
            "condition": {"type": "STRING",  "description": "Filter condition: equals|contains|gt|lt"},
            "ascending": {"type": "BOOLEAN", "description": "Sort order for CSV sort (default: true)"},
            "save":      {"type": "BOOLEAN", "description": "Save result to file (default: true)"},
            "destination": {"type": "STRING", "description": "Output folder for archive extract"},
        },
        "required": []
    }
},
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving — just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity — name, age, birthday, city, job, language, nationality | "
                        "preferences — favorite food/color/music/film/game/sport, hobbies | "
                        "projects — active projects, goals, things being built | "
                        "relationships — friends, family, partner, colleagues | "
                        "wishes — future plans, things to buy, travel dreams | "
                        "notes — habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Fatih, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "forget_memory",
        "description": (
            "Delete a topic from long-term memory, permanently. Call this — and "
            "NEVER save_memory — whenever the user asks you to forget, drop or "
            "stop mentioning something: 'olvida X', 'bórralo de tu memoria', "
            "'no me lo vuelvas a nombrar', 'ese proyecto ya no va'. "
            "Saving a note that says something was forgotten does the opposite "
            "of forgetting: it keeps the topic in the prompt. Do not do it. "
            "This wipes the topic from memory, closes any related design "
            "project, and blocks it from ever being saved again. "
            "Confirm in one short sentence, then never bring the topic up."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "topic": {
                    "type": "STRING",
                    "description": (
                        "The topic in the user's own words, one or two words "
                        "(e.g. persianas, ajedrez, LinkedIn). Not a key."
                    )
                },
            },
            "required": ["topic"]
        }
    },
    {
        "name": "search_memory",
        "description": (
            "Search long-term memory for something you do not see in your context. "
            "Only part of the memory fits in the prompt — the rest lives in the vault "
            "and is reachable ONLY through this tool. "
            "Call it whenever the user refers to something from the past that you do "
            "not recognise ('lo que te conté', 'el proyecto ese', 'como te dije'), "
            "BEFORE saying you do not remember. Saying 'no me acuerdo' without having "
            "called this tool first is a mistake."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "What to look for, in natural language (e.g. 'portal de fraude', 'su hermana')"
                },
            },
            "required": ["query"]
        }
    },
    {
        "name": "plan_progress",
        "description": (
            "Returns the señor's progress on his personal 90-day plan: current day, "
            "current week, weekly focus and measurable goal, daily ritual, and any "
            "specific tasks for today. Use this in the MORNING ROUTINE and whenever "
            "he asks '¿qué día va?', '¿en qué semana estoy?', '¿qué toca hoy del plan?', "
            "'¿cómo voy?', etc. Read the result in a butler tone — short and direct."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "mode": {
                    "type": "STRING",
                    "description": "'full' for complete brief (default, for the morning routine). 'short' for a one-line summary when the señor just wants the day/week."
                }
            },
            "required": []
        }
    },
    {
        "name": "mac_context",
        "description": (
            "Reads EXACTLY what is on the señor's screen right now: the active "
            "application, the front window title, and the open browser tabs with "
            "their URLs. Call this — NOT screen_process — whenever he asks "
            "'¿dónde estoy?', '¿qué app estoy usando?', '¿qué pestaña tengo "
            "abierta?', '¿qué estoy haciendo?'. It is instant, exact and costs "
            "no vision tokens, because it asks macOS instead of guessing from a "
            "picture. Use screen_process only when he asks about VISUAL content "
            "(what a chart shows, what an image looks like, reading text inside "
            "a screenshot)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "detalle": {
                    "type": "STRING",
                    "description": "resumen (default) | navegador (todas las pestañas) | apps | completo",
                }
            },
            "required": [],
        },
    },
    {
        "name": "mac_control",
        "description": (
            "Controls the Mac. Use for ANY request to operate the computer. "
            "Actions: abrir_app, cerrar_app, enfocar, minimizar, restaurar, "
            "abrir_url, nueva_pestana, cerrar_pestana, copiar, pegar_leer, "
            "teclas (keyboard shortcut like 'cmd+t'), escribir (type text), "
            "volumen, silencio, sonido, dormir, bloquear, listar, leer, "
            "revelar, mover, papelera, shell (run a terminal command). "
            "Prefer a specific action over 'shell' when one exists. "
            "Destructive commands (disk formatting, deleting the whole home "
            "folder, sudo) are refused by the tool itself — if that happens, "
            "tell the señor plainly instead of trying to work around it."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "accion":  {"type": "STRING", "description": "Una de las acciones listadas"},
                "objetivo": {"type": "STRING", "description": "App, ruta, URL, comando o combinación de teclas"},
                "valor":   {"type": "STRING", "description": "Texto a escribir/copiar, o número de volumen"},
                "destino": {"type": "STRING", "description": "Ruta destino para 'mover'"},
            },
            "required": ["accion"],
        },
    },
    {
        "name": "current_time",
        "description": (
            "Returns the REAL current local time and the exact greeting to use "
            "(Buenos días / Buenas tardes / Buenas noches). ALWAYS call this at "
            "the start of the wake protocol before greeting — the time in the "
            "system context can be stale if the session has been alive a while. "
            "Also use it whenever the señor asks the time."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
    {
        "name": "daily_actions",
        "description": (
            "Returns the señor's proactive ByteNova action list for today: "
            "pending follow-ups, deals to close, ritual gaps, inactivity alerts. "
            "Use it in the MORNING ROUTINE right after the plan, and whenever he "
            "asks '¿qué tengo que hacer hoy?', '¿qué acciones tengo?', "
            "'¿cómo voy con ByteNova?'. Read it concisely in butler tone, "
            "emphasizing the PRIORITARIO items first."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
    {
        "name": "system_concerns",
        "description": (
            "Runs a full situation check and returns what is wrong or worth "
            "worrying about: ByteNova publishing (LinkedIn token, post queue, "
            "failed posts), the 90-day plan (inactivity), the system (scheduled "
            "task, disk space, recent errors), and mail/calendar (unread "
            "opportunity emails, imminent meetings). Call this WHENEVER the "
            "señor asks how things are or if something is wrong — '¿todo bien?', "
            "'¿alguna novedad?', '¿algo que le preocupe?', '¿cómo está todo?', "
            "'¿hay algo que deba saber?'. Read the result in a concerned but "
            "composed butler tone, leading with the most serious item. Do NOT "
            "call it on your own initiative — only when the señor asks."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
    {
        "name": "news_headlines",
        "description": (
            "Fetches today's news headlines from BBC (world) and El Tiempo / Semana "
            "(Colombia). Use in the MORNING ROUTINE and whenever the señor asks "
            "'¿qué hay de noticias?', '¿qué pasa en el mundo?', '¿qué hay en Colombia?'. "
            "Read the result naturally — DO NOT enumerate every word. Pick 2 or 3 "
            "world + 1 or 2 Colombia and read them as headlines with a brief tone shift."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "world_count":    {"type": "NUMBER", "description": "How many world headlines. Default 5."},
                "colombia_count": {"type": "NUMBER", "description": "How many Colombia headlines. Default 3."},
                "include_colombia": {"type": "BOOLEAN", "description": "Whether to include Colombia. Default true."}
            },
            "required": []
        }
    },
    {
        "name": "play_music",
        "description": (
            "Opens YouTube and plays the requested song or query in the browser. "
            "Use for any music request: 'pon Billie Jean', 'pon la canción X', "
            "'pon música de Pink Floyd', etc. ALSO call this at the end of the morning "
            "routine to play Billie Jean (Michael Jackson) — that is the señor's "
            "kickoff song. Confirm briefly after calling: 'Billie Jean, señor.'"
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "What to play. Free text. Defaults to 'Billie Jean Michael Jackson' if empty."
                }
            },
            "required": []
        }
    },
    {
        "name": "calendar_query",
        "description": (
            "Reads the señor's Google Calendar. Use this WHENEVER he asks about his "
            "schedule, meetings, events, or appointments — for any time horizon. "
            "ALWAYS call this tool — never invent events. Pick the scope that "
            "matches what the señor asked: if he asks about a far date or 'la otra "
            "semana' / 'la semana próxima', use scope='next_week'. If unsure how far "
            "out, prefer a wider scope ('month' or 'range') rather than a narrow one. "
            "If he names an exact date, use scope='range' with start_date and end_date."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "scope": {
                    "type": "STRING",
                    "description": (
                        "Time window to query. Options:\n"
                        " - 'today': today only (default)\n"
                        " - 'tomorrow': tomorrow only\n"
                        " - 'this_week': Monday→Sunday of the CURRENT calendar week\n"
                        " - 'next_week': Monday→Sunday of NEXT calendar week (use for 'la otra semana' / 'la semana próxima' / 'la semana que viene')\n"
                        " - 'two_weeks': next 14 days\n"
                        " - 'month': next 30 days\n"
                        " - 'week': next 7 rolling days from now\n"
                        " - 'next': next N hours (set N via `hours`, default 4)\n"
                        " - 'range': custom dates via `start_date` and `end_date` (YYYY-MM-DD)"
                    )
                },
                "hours": {
                    "type": "NUMBER",
                    "description": "Only used when scope='next'. Window size in hours. Default 4."
                },
                "start_date": {
                    "type": "STRING",
                    "description": "Only used when scope='range'. Inclusive start date in YYYY-MM-DD format."
                },
                "end_date": {
                    "type": "STRING",
                    "description": "Only used when scope='range'. Inclusive end date in YYYY-MM-DD format."
                }
            },
            "required": []
        }
    },
]

# ── Integración modular de Nova (nova/) ────────────────────────────────
# Se importa con red de seguridad: si el paquete nova/ no está o falla,
# `_nova` queda a None y Nova arranca exactamente como antes, con sus
# TOOL_DECLARATIONS de siempre. Ninguna función de abajo asume que existe.
try:
    import nova.integration as _nova
except Exception as _nova_exc:      # noqa: BLE001 — arrancar importa más
    print(f"[Nova] paquete modular no disponible: {_nova_exc!r}")
    _nova = None

from actions.jarvis_state import set_instance as _set_jarvis_instance


def get_jarvis_instance():
    """Back-compat accessor. Prefer `actions.jarvis_state.get_instance()`."""
    from actions.jarvis_state import get_instance
    return get_instance()


class JarvisLive:

    def __init__(self, ui: JarvisUI):
        self.ui             = ui
        self.session        = None
        self.audio_in_queue = None
        self.out_queue      = None
        self._loop          = None
        self._is_speaking   = False
        self._speaking_lock = threading.Lock()
        self.ui.on_text_command = self._on_text_command
        self._turn_done_event: asyncio.Event | None = None
        # Marca del último turno REAL de Duvan. La usa la iniciativa
        # para no abrir conversación justo cuando acaban de hablar.
        self._ultimo_turno_ts = 0.0
        # Subscribers receive every audio chunk Gemini sends back. Used by the
        # phone bridge to relay JARVIS's voice over HTTP.
        self._response_subscribers: list["asyncio.Queue[bytes]"] = []
        self._response_subs_lock = threading.Lock()
        # When set, JARVIS is in a "remote session": local mic is ignored and
        # local speakers don't play the response. Only the phone bridge sees
        # the conversation. Cleared as soon as the phone request finishes.
        self.remote_session_active = threading.Event()
        # Reconexiones seguidas: alimenta la espera progresiva y se pone a cero
        # en cuanto una conexión aguanta lo suficiente para ser real.
        self._reconnect_count = 0
        _set_jarvis_instance(self)

    def _on_text_command(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    # ----- Remote-audio bridge (used by web/dashboard.py phone PTT) ---------

    def ingest_remote_audio_burst(self, pcm_bytes: bytes) -> bool:
        """Inject a chunk of 16-bit PCM 16 kHz mono audio into Gemini Live, as
        if the local mic had captured it. After the user's audio we append a
        ~1.5 s trailing silence so Gemini's VAD (configured with 1200 ms silence
        threshold) reliably detects end-of-speech and generates a response.

        Without that trailing silence, a burst like "hola JARVIS" arrives at
        Gemini followed by an abrupt stop — VAD keeps waiting for "more
        audio or silence", never finalizes the turn.

        Thread-safe: callable from the dashboard worker thread.
        """
        if not self._loop or not self.out_queue:
            return False
        bytes_per_chunk = CHUNK_SIZE * 2  # int16 → 2 bytes/sample
        # 1.5 s of silence at 16 kHz int16 mono = 16000 * 1.5 * 2 = 48000 bytes
        trailing_silence = b"\x00\x00" * (16000 * 3 // 2)
        payload = pcm_bytes + trailing_silence
        for i in range(0, len(payload), bytes_per_chunk):
            chunk = payload[i : i + bytes_per_chunk]
            if not chunk:
                continue
            msg = {"data": chunk, "mime_type": "audio/pcm"}
            try:
                asyncio.run_coroutine_threadsafe(
                    self.out_queue.put(msg), self._loop
                )
            except Exception as exc:
                print(f"[Nova] ingest_remote_audio_burst: {exc!r}")
                return False
        return True

    def subscribe_response_audio(self) -> "asyncio.Queue[bytes]":
        """Register a fresh queue that will receive every audio chunk Gemini
        sends back to JARVIS while the subscription is active. The queue is
        bound to the calling loop — usually the dashboard's uvicorn loop —
        which is DIFFERENT from JARVIS's loop, so we capture the caller's
        loop and schedule puts onto it from the broadcast hook.

        Caller must invoke `unsubscribe_response_audio` when done.
        """
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[bytes] = asyncio.Queue()
        with self._response_subs_lock:
            self._response_subscribers.append((q, loop))
        return q

    def unsubscribe_response_audio(self, q: "asyncio.Queue[bytes]") -> None:
        with self._response_subs_lock:
            self._response_subscribers = [
                (qq, lp) for (qq, lp) in self._response_subscribers if qq is not q
            ]

    def _broadcast_response_chunk(self, chunk: bytes) -> None:
        """Called from _receive_audio (JARVIS loop) for every Gemini audio
        chunk. Forwards a copy to each subscriber's queue using the
        subscriber's own loop, so the awaiter in that loop actually wakes up."""
        if not chunk:
            return
        with self._response_subs_lock:
            subs = list(self._response_subscribers)
        if not subs:
            return
        for q, loop in subs:
            try:
                asyncio.run_coroutine_threadsafe(q.put(chunk), loop)
            except Exception as exc:
                print(f"[Nova] broadcast schedule failed: {exc!r}")

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
        if value:
            self.ui.set_state("SPEAKING")
        elif not self.ui.muted:
            self.ui.set_state("LISTENING")

    def speak(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.speak(f"Oye, {tool_name} falló. {short}")

    def _log_disconnect(self, exc: BaseException) -> None:
        """Deja constancia de por qué se cayó la sesión, con su traza."""
        if _nova is None:
            return
        try:
            from nova.logging_setup import get_logger
            get_logger("app").error(
                "Sesión de voz caída (reconexión %d): %r",
                self._reconnect_count + 1, exc, exc_info=True)
        except Exception as log_exc:
            print(f"[Nova] no pude registrar la desconexión: {log_exc!r}")

    def _persist_turn(self, role: str, text: str) -> None:
        """Guarda el turno en SQLite y en la memoria semántica.

        En un hilo aparte: indexar implica calcular un embedding, y eso puede
        tardar cientos de milisegundos. Hacerlo aquí bloquearía el bucle de
        `_receive_audio`, que es el que reparte el audio a los altavoces —
        se oiría como un corte en mitad de la frase.
        """
        if _nova is None:
            return
        try:
            threading.Thread(
                target=_nova.record_turn, args=(role, text),
                name="nova-persist-turn", daemon=True,
            ).start()
        except Exception as exc:
            print(f"[Nova] no pude registrar el turno: {exc!r}")

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = datetime.now()
        hour_24  = now.hour
        if 5 <= hour_24 < 12:
            period_of_day = "MAÑANA"
            greeting_to_use = "Buenos días, señor."
        elif 12 <= hour_24 < 19:
            period_of_day = "TARDE"
            greeting_to_use = "Buenas tardes, señor."
        else:
            period_of_day = "NOCHE"
            greeting_to_use = "Buenas noches, señor."
        time_str = now.strftime("%A %d %B %Y — %H:%M")  # 24-hour format
        is_first_wake_today = _check_and_update_first_wake()
        first_wake_str = "YES" if is_first_wake_today else "NO"
        time_ctx = (
            f"[CURRENT DATE & TIME]\n"
            f"Right now it is: {time_str} (24-hour clock).\n"
            f"Current hour (24h): {hour_24:02d}.\n"
            f"Period of day: {period_of_day}.\n"
            f"NOTE: this timestamp is frozen at connection time. For the wake "
            f"greeting, ALWAYS call the current_time tool — do NOT greet from this block.\n"
            f"First wake of today: {first_wake_str}.\n"
            f"  - If YES → run the FULL MORNING ROUTINE described in the prompt (greet + weather + plan + calendar + news + Billie Jean).\n"
            f"  - If NO  → just greet briefly and ask how you can help. Do NOT repeat the morning routine.\n"
            f"Use the time above only as a rough reference for reminders; call current_time for anything time-sensitive.\n\n"
        )

        parts = [time_ctx]
        if mem_str:
            parts.append(mem_str)
        parts.append(sys_prompt)

        # ── Añadidos del paquete modular ──────────────────────────────
        # Si algo de esto falla, `tools_decl` sigue siendo TOOL_DECLARATIONS
        # y el prompt queda como estaba: la conexión se hace igual.
        tools_decl = TOOL_DECLARATIONS
        if _nova is not None:
            try:
                tools_decl = _nova.extend_tools(TOOL_DECLARATIONS)
                recovery = _nova.pending_recovery()
                if recovery:
                    parts.append(recovery)
            except Exception as exc:
                print(f"[Nova] extras modulares omitidos: {exc!r}")

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": tools_decl}],
            session_resumption=types.SessionResumptionConfig(),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    # HIGH = easier to detect the user STARTED talking (better hearing)
                    start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                    # LOW = harder to decide the user FINISHED talking (no cutting off)
                    end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                    prefix_padding_ms=200,
                    silence_duration_ms=1200,
                ),
            ),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        # Voz de Nova. Antes era "Charon", que es masculina.
                        # Otras voces femeninas de Gemini Live si quieres probar:
                        #   Aoede  — cálida y natural (la actual)
                        #   Kore   — más firme y ejecutiva
                        #   Leda   — más joven y ligera
                        #   Zephyr — suave y aireada
                        voice_name="Aoede"
                    )
                )
            ),
        )

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})

        print(f"[Nova] 🔧 {name}  {args}")
        self.ui.set_state("THINKING")

        # ── Tools del paquete modular (nova_*) ────────────────────────
        # Van primero porque su prefijo no puede chocar con ninguna de las
        # de abajo. Si `handle_tool` devuelve None, no era suya y el flujo
        # continúa exactamente igual que antes.
        if _nova is not None and name.startswith("nova_"):
            loop = asyncio.get_event_loop()
            # En un executor: estas tools pueden ejecutar código, abrir el
            # navegador o consultar al modelo local. Bloquear el loop aquí
            # cortaría el audio a mitad de frase.
            modular_result = await loop.run_in_executor(
                None, lambda: _nova.handle_tool(name, args))
            if modular_result is not None:
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
                print(f"[Nova] 📤 {name} → {str(modular_result)[:80]}")
                return types.FunctionResponse(
                    id=fc.id, name=name,
                    response={"result": modular_result}
                )

        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok", "silent": True}
            )

        if name == "forget_memory":
            topic = (args.get("topic") or "").strip()
            # En un executor: toca el JSON, la base del Designer y Chroma.
            # Bloquear el loop aquí cortaría el audio a mitad de frase.
            loop = asyncio.get_event_loop()
            try:
                from nova.memory import forget_topic
                resultado = await loop.run_in_executor(
                    None, lambda: forget_topic(topic))
            except Exception as exc:
                resultado = f"No pude olvidarlo: {exc!r}"
            print(f"[Memory] 🧹 forget_memory: {resultado}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": resultado}
            )

        if name == "search_memory":
            query   = args.get("query", "")
            # La búsqueda va a disco (y quizá a Ollama para el embedding), así
            # que fuera del hilo del bucle de audio: bloquearlo cortaría la voz.
            loop    = asyncio.get_event_loop()
            hits    = await loop.run_in_executor(None, lambda: recall(query, top_k=6))
            results = [h.text for h in hits] if hits else []
            print(f"[Memory] 🔎 search_memory({query!r}) → {len(results)} resultado(s)")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={
                    "result": results or "Nada en la memoria sobre eso.",
                    "silent": True,
                }
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        try:
            if name == "open_app":
                r = await loop.run_in_executor(None, lambda: open_app(parameters=args, response=None, player=self.ui))
                result = r or f"Opened {args.get('app_name')}."

            elif name == "weather_report":
                r = await loop.run_in_executor(None, lambda: weather_action(parameters=args, player=self.ui))
                result = r or "Weather delivered."

            elif name == "browser_control":
                r = await loop.run_in_executor(None, lambda: browser_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "file_controller":
                r = await loop.run_in_executor(None, lambda: file_controller(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "send_message":
                r = await loop.run_in_executor(None, lambda: send_message(parameters=args, response=None, player=self.ui, session_memory=None))
                result = r or f"Message sent to {args.get('receiver')}."

            elif name == "reminder":
                r = await loop.run_in_executor(None, lambda: reminder(parameters=args, response=None, player=self.ui))
                result = r or "Reminder set."

            elif name == "youtube_video":
                r = await loop.run_in_executor(None, lambda: youtube_video(parameters=args, response=None, player=self.ui))
                result = r or "Done."

            elif name == "screen_process":
                threading.Thread(
                    target=screen_process,
                    kwargs={"parameters": args, "response": None,
                            "player": self.ui, "session_memory": None},
                    daemon=True
                ).start()
                result = "Vision module activated. Stay completely silent — vision module will speak directly."

            elif name == "computer_settings":
                r = await loop.run_in_executor(None, lambda: computer_settings(parameters=args, response=None, player=self.ui))
                result = r or "Done."

            elif name == "desktop_control":
                r = await loop.run_in_executor(None, lambda: desktop_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "code_helper":
                r = await loop.run_in_executor(None, lambda: code_helper(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "dev_agent":
                r = await loop.run_in_executor(None, lambda: dev_agent(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "agent_task":
                from agent.task_queue import get_queue, TaskPriority
                priority_map = {"low": TaskPriority.LOW, "normal": TaskPriority.NORMAL, "high": TaskPriority.HIGH}
                priority = priority_map.get(args.get("priority", "normal").lower(), TaskPriority.NORMAL)
                task_id  = get_queue().submit(goal=args.get("goal", ""), priority=priority, speak=self.speak)
                result   = f"Task started (ID: {task_id})."

            elif name == "web_search":
                r = await loop.run_in_executor(None, lambda: web_search_action(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "file_processor":
                if not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                r = await loop.run_in_executor(
                    None,
                    lambda: file_processor(parameters=args, player=self.ui, speak=self.speak)
                )
                result = r or "Done."

            elif name == "computer_control":
                r = await loop.run_in_executor(None, lambda: computer_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "game_updater":
                r = await loop.run_in_executor(None, lambda: game_updater(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "flight_finder":
                r = await loop.run_in_executor(None, lambda: flight_finder(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "calendar_query":
                r = await loop.run_in_executor(None, lambda: calendar_query(parameters=args))
                result = r or "Sin eventos."

            elif name == "plan_progress":
                r = await loop.run_in_executor(None, lambda: plan_progress(parameters=args))
                result = r or "Sin datos del plan."

            elif name == "daily_actions":
                r = await loop.run_in_executor(None, lambda: daily_actions(parameters=args))
                result = r or "Sin acciones."

            elif name == "system_concerns":
                r = await loop.run_in_executor(None, lambda: system_concerns(parameters=args))
                result = r or "Sin novedades en el chequeo, señor."

            elif name == "mac_context":
                r = await loop.run_in_executor(
                    None, lambda: mac_context(args.get("detalle", "resumen")))
                result = r or "No pude leer el contexto de pantalla."

            elif name == "mac_control":
                r = await loop.run_in_executor(None, lambda: mac_control(
                    args.get("accion", ""), args.get("objetivo", ""),
                    args.get("valor", ""), args.get("destino", "")))
                result = r or "Sin respuesta del control del Mac."

            elif name == "current_time":
                r = await loop.run_in_executor(None, lambda: current_time(parameters=args))
                result = r or "Hora no disponible."

            elif name == "news_headlines":
                r = await loop.run_in_executor(None, lambda: news_headlines(parameters=args))
                result = r or "Sin titulares."

            elif name == "play_music":
                r = await loop.run_in_executor(None, lambda: play_music(parameters=args))
                result = r or "Done."

            elif name == "shutdown_jarvis":
                self.ui.write_log("SYS: Shutdown requested.")
                self.speak("Goodbye, sir.")
                def _shutdown():
                    import time, os
                    time.sleep(1)
                    os._exit(0)
                threading.Thread(target=_shutdown, daemon=True).start()

            else:
                result = f"Unknown tool: {name}"

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            self.speak_error(name, e)

        if not self.ui.muted:
            self.ui.set_state("LISTENING")

        print(f"[Nova] 📤 {name} → {str(result)[:80]}")
        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result}
        )

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            await self.session.send_realtime_input(media=msg)

    async def _listen_audio(self):
        print("[Nova] 🎤 Mic started")
        loop = asyncio.get_event_loop()

        def callback(indata, frames, time_info, status):
            # While a phone session is active, ignore the laptop mic so the
            # remote conversation isn't contaminated by whatever the room is
            # picking up here.
            if self.remote_session_active.is_set():
                return
            with self._speaking_lock:
                jarvis_speaking = self._is_speaking
            if not jarvis_speaking and not self.ui.muted:
                data = indata.tobytes()
                loop.call_soon_threadsafe(
                    self.out_queue.put_nowait,
                    {"data": data, "mime_type": "audio/pcm"}
                )

        try:
            with sd.InputStream(
                samplerate=SEND_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                callback=callback,
            ):
                print("[Nova] 🎤 Mic stream open")
                while True:
                    await asyncio.sleep(0.1)
        except Exception as e:
            print(f"[Nova] ❌ Mic: {e}")
            raise

    async def _receive_audio(self):
        print("[Nova] 👂 Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():

                    if response.data:
                        if self._turn_done_event and self._turn_done_event.is_set():
                            self._turn_done_event.clear()
                        # Local speakers receive the chunk ONLY if no phone
                        # session is currently driving the conversation.
                        if not self.remote_session_active.is_set():
                            self.audio_in_queue.put_nowait(response.data)
                        # Phone subscribers always get a copy (they only exist
                        # when /api/speak is active, so this is a no-op in pure
                        # laptop mode).
                        self._broadcast_response_chunk(response.data)

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            txt = _clean_transcript(sc.output_transcription.text)
                            if txt:
                                out_buf.append(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                in_buf.append(txt)

                        if sc.turn_complete:
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            # Sin separador: los fragmentos ya traen sus
                            # espacios. Unirlos con " " partía las palabras.
                            full_in = "".join(in_buf).strip()
                            if full_in:
                                self.ui.write_log(f"You: {full_in}")
                                self._ultimo_turno_ts = _time.time()
                                self._persist_turn("user", full_in)
                            in_buf = []

                            full_out = "".join(out_buf).strip()
                            if full_out:
                                self.ui.write_log(f"Nova: {full_out}")
                                self._persist_turn("assistant", full_out)
                            out_buf = []

                    if response.tool_call:
                        fn_responses = []
                        for fc in response.tool_call.function_calls:
                            print(f"[Nova] 📞 {fc.name}")
                            fr = await self._execute_tool(fc)
                            fn_responses.append(fr)
                        await self.session.send_tool_response(
                            function_responses=fn_responses
                        )
        except Exception as e:
            print(f"[Nova] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    async def _play_audio(self):
        print("[Nova] 🔊 Play started")

        stream = sd.RawOutputStream(
            samplerate=RECEIVE_SAMPLE_RATE,
            channels=CHANNELS,
            dtype="int16",
            blocksize=CHUNK_SIZE,
        )
        stream.start()

        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        self.audio_in_queue.get(),
                        timeout=0.1
                    )
                except asyncio.TimeoutError:
                    if (
                        self._turn_done_event
                        and self._turn_done_event.is_set()
                        and self.audio_in_queue.empty()
                    ):
                        self.set_speaking(False)
                        self._turn_done_event.clear()
                    continue
                self.set_speaking(True)
                await asyncio.to_thread(stream.write, chunk)
        except Exception as e:
            print(f"[Nova] ❌ Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            stream.stop()
            stream.close()

    async def run(self):
        client = genai.Client(
            api_key=_get_api_key(),
            http_options={"api_version": "v1beta"}
        )

        while True:
            conectado_en = _time.time()
            try:
                print("[Nova] 🔌 Connecting...")
                self.ui.set_state("THINKING")
                config = self._build_config()

                async with (
                    client.aio.live.connect(model=LIVE_MODEL, config=config) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session        = session
                    self._loop          = asyncio.get_event_loop()
                    self.audio_in_queue = asyncio.Queue()
                    self.out_queue      = asyncio.Queue(maxsize=10)
                    self._turn_done_event = asyncio.Event()

                    print("[Nova] ✅ Connected.")
                    self.ui.set_state("LISTENING")
                    self.ui.write_log("SYS: Nova online.")
                    conectado_en = _time.time()

                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())

                    async def _auto_wake_trigger():
                        # Give the audio pipeline a moment to settle so the
                        # synthetic "Despierta" doesn't race the input stream.
                        await asyncio.sleep(1.5)
                        try:
                            await session.send_client_content(
                                turns={"parts": [{"text": "Despierta"}]},
                                turn_complete=True,
                            )
                            print("[Nova] auto-Despierta sent.")
                        except Exception as e:
                            print(f"[Nova] auto-Despierta failed: {e}")
                    tg.create_task(_auto_wake_trigger())

                    async def _iniciativa():
                        """Deja que Nova abra conversación de vez en cuando.

                        Revisa cada 2 minutos, pero las ocho puertas de
                        actions/proactive.py son las que deciden. El chequeo
                        frecuente sirve para no perder la ventana buena, no
                        para hablar seguido: casi siempre se sale en silencio.

                        Arranca con 5 minutos de gracia — irrumpir apenas se
                        abre la app es justo lo que la haría insoportable.
                        """
                        await asyncio.sleep(300)
                        while True:
                            try:
                                with self._speaking_lock:
                                    hablando = self._is_speaking
                                ok, motivo = proactive.puede_hablar(
                                    esta_hablando=hablando,
                                    sesion_remota=self.remote_session_active.is_set(),
                                    silenciado=bool(getattr(self.ui, "muted", False)),
                                    ultimo_turno_ts=self._ultimo_turno_ts,
                                )
                                if ok:
                                    antes = self._ultimo_turno_ts
                                    await session.send_client_content(
                                        turns={"parts": [{"text": proactive.construir_contexto()}]},
                                        turn_complete=True,
                                    )
                                    print("[Nova] 💬 iniciativa propia")
                                    # Si Duvan responde, habrá un turno nuevo:
                                    # eso decide si la próxima se espacia o no.
                                    await asyncio.sleep(180)
                                    respondio = self._ultimo_turno_ts > antes
                                    proactive.registrar_intervencion(respondio)
                                else:
                                    print(f"[Nova] iniciativa omitida: {motivo}")
                            except Exception as exc:
                                print(f"[Nova] iniciativa falló: {exc!r}")
                            await asyncio.sleep(120)
                    tg.create_task(_iniciativa())
                    async def _vigilar_salud():
                        """Mide el estado de Nova cada tantos minutos.

                        Corre en un hilo aparte (`to_thread`) porque las
                        sondas hacen E/S de disco y de red: dentro del event
                        loop cortarían el audio a mitad de frase, que es
                        justo el fallo que este bucle viene a evitar.

                        No habla nunca. Registra y, como mucho, deja el
                        diagnóstico anotado para cuando alguien pregunte.
                        Un monitor que interrumpe para decir que todo está
                        bien es peor que no tener monitor.
                        """
                        try:
                            from nova.healing import get_healing, is_available
                            if not is_available():
                                return
                            healing = get_healing()
                            intervalo = max(
                                60.0,
                                float(healing.settings.self_healing_interval))
                        except Exception as exc:
                            print(f"[Nova] self-healing no disponible: {exc!r}")
                            return

                        # Gracia: durante el arranque medio sistema está a
                        # medias y todo parece roto.
                        await asyncio.sleep(90)
                        while True:
                            try:
                                informe = await asyncio.to_thread(healing.health)
                                if informe.estado != "HEALTHY":
                                    diag = await asyncio.to_thread(
                                        healing.diagnosticar, informe)
                                    reales = [d for d in diag if not d.benigno]
                                    print(f"[Nova] 🩺 salud {informe.score}% "
                                          f"({informe.estado}) · "
                                          f"{len(reales)} problema(s)")
                                    for d in reales[:3]:
                                        print(f"[Nova]    · {d.problema} "
                                              f"→ {d.reparacion or 'manual'} "
                                              f"({d.riesgo})")

                                    # Reparación automática. Con
                                    # SELF_HEALING_AUTO_REPAIR=false —que es
                                    # como viene— esto devuelve [] sin tocar
                                    # nada. La decisión de reparar vive en la
                                    # configuración, no en este bucle.
                                    for r in await asyncio.to_thread(
                                            healing.auto_reparar):
                                        print(f"[Nova] 🔧 {r}")
                                        if r.rollback:
                                            print("[Nova]    revertido: la "
                                                  "reparación no pasó las "
                                                  "pruebas")
                            except Exception as exc:
                                print(f"[Nova] chequeo de salud falló: {exc!r}")
                            await asyncio.sleep(intervalo)

                    tg.create_task(_vigilar_salud())


            except Exception as e:
                print(f"[Nova] ⚠️ {e}")
                traceback.print_exc()
                # El motivo de la caída también al archivo: si solo se imprime,
                # se pierde en cuanto se cierra la terminal y luego no hay forma
                # de saber POR QUÉ Nova se reconectó veinte veces anoche.
                self._log_disconnect(e)
            self.set_speaking(False)
            self.ui.set_state("THINKING")

            # Una sesión que aguantó más de dos minutos fue real: lo que la
            # cortó (el límite de duración de Gemini Live, un corte de red)
            # no es un fallo persistente y la cuenta vuelve a cero.
            if _time.time() - conectado_en > 120:
                self._reconnect_count = 0

            # Espera progresiva. Con 3 s fijos, un fallo persistente (cuota
            # agotada, credencial mala) se convierte en un bucle que reconecta
            # sin parar, consume CPU y llena el log de "Nova online".
            self._reconnect_count += 1
            espera = min(60, 3 * (2 ** min(4, self._reconnect_count - 1)))
            if self._reconnect_count > 1:
                self.ui.write_log(
                    f"SYS: reconectando en {espera}s "
                    f"(intento {self._reconnect_count})")
            print(f"[Nova] 🔄 Reconnecting in {espera}s...")
            await asyncio.sleep(espera)

def main():
    ui = JarvisUI("face.png")

    # ---- Paquete modular de Nova ------------------------------------------
    # Se instala antes que el dashboard para que la base de datos y los logs
    # estén listos cuando el resto arranque. Best-effort: si falla, Nova
    # funciona en modo clásico y solo se pierden las capacidades nuevas.
    if _nova is not None:
        try:
            _nova.install(ui)
        except Exception as _exc:
            print(f"[Nova] integración modular no instalada: {_exc!r}")

    # ---- Mobile dashboard server (FastAPI in a daemon thread) -------------
    # Best-effort: if anything goes wrong here, JARVIS itself still boots.
    try:
        from web.dashboard import start_dashboard_in_background
        scheme, host, port, token = start_dashboard_in_background()
        print(f"[Dashboard] {scheme}://localhost:{port}/?token={token}")
        if scheme == "http":
            print("[Dashboard] WARNING: HTTP only — phone mic will be blocked.")
            print("[Dashboard] Generate TLS certs: tailscale cert <fqdn>; put as config/tls.{crt,key}")
        print(f"[Dashboard] token cached at config/dashboard_token.json")
    except Exception as _exc:
        print(f"[Dashboard] no se pudo iniciar: {_exc!r}")

    def runner():
        ui.wait_for_api_key()
        jarvis = JarvisLive(ui)
        try:
            asyncio.run(jarvis.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")

    threading.Thread(target=runner, daemon=True).start()
    try:
        ui.root.mainloop()
    finally:
        # Al cerrar la ventana: volcar estado, cerrar la sesión como
        # terminada (para que no se ofrezca recuperarla) y soltar navegador
        # y procesos hijos. Sin esto, cada cierre dejaría una sesión "activa"
        # fantasma y Chromium huérfano en memoria.
        if _nova is not None:
            try:
                _nova.shutdown("cierre normal desde la interfaz")
            except Exception as _exc:
                print(f"[Nova] cierre modular: {_exc!r}")

if __name__ == "__main__":
    main()
