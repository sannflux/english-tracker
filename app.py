import streamlit as st
import pandas as pd
from github import Github, Auth, GithubException, UnknownObjectException
from datetime import datetime, timedelta, timezone, date
import io
import copy
import hmac
import plotly.express as px
import plotly.graph_objects as go
import numpy as np
from google import genai
from google.genai import types as genai_types
import json
import os
import re
import base64
import time
import hashlib
import uuid
import html
from collections import defaultdict

# ═══════════════════════════════════════════════════════════════
# 🌏 TIMEZONE — WIB (UTC+7)
# ═══════════════════════════════════════════════════════════════
_WIB = timezone(timedelta(hours=7))

def now_wib() -> datetime:
    return datetime.now(_WIB)

def today_wib() -> date:
    return now_wib().date()

# ═══════════════════════════════════════════════════════════════
# ⚡ PERF INSTRUMENTATION
# ═══════════════════════════════════════════════════════════════
_APP_T0 = time.perf_counter()

def perf_log(label: str, t0: float) -> float:
    elapsed_ms = (time.perf_counter() - t0) * 1000
    if st.session_state.get("debug_perf", False):
        print(f"[perf] {label}: {elapsed_ms:.1f}ms")
        try:
            st.sidebar.caption(f"⏱ {label}: {elapsed_ms:.1f}ms")
        except Exception:
            pass  # fragments/dialogs may not write to the sidebar
    return elapsed_ms

# ═══════════════════════════════════════════════════════════════
# CONFIG & CONSTANTS
# ═══════════════════════════════════════════════════════════════
st.set_page_config(page_title="English Pro Elite", layout="wide", page_icon="🇬🇧")

CRED_FILE       = "credentials.json"
AI_MIN_INTERVAL = 12
SCHEMA_VERSION  = "v1"
DATA_FILE       = "data.csv"
GEMINI_MODEL    = "gemini-3.5-flash-lite"
RECENT_DAYS     = 30            # the AI coach judges skills by this many days
BASE_SKILLS     = ["Listening", "Speaking", "Reading", "Writing", "Grammar", "Vocabulary"]
MIN_PLAN, MAX_PLAN = 5, 300   # minutes per scheduled session

THEMES = {
    "Emerald City":  "#00CC96",
    "Ocean Deep":    "#0099FF",
    "Sunset Orange": "#FF5733",
    "Royal Purple":  "#8E44AD",
}

# config.json key → session_state key
CONFIG_MAP = {
    "weekly_goal":            "weekly_goal",
    "daily_goal_mins":        "daily_goal_mins",
    "theme":                  "theme_selector",
    "ask_ai_auto":            "ask_ai_auto",
    "light_mode":             "light_mode",
    "milestone_reward":       "milestone_reward",
    "milestone_claimed_date": "milestone_claimed_date",
    "last_monthly_review":    "last_monthly_review",
    "custom_skills":          "custom_skills",
    "mobile_mode":            "mobile_mode",
    "study_schedule":         "study_schedule",
}

SCHEDULE_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

SKILL_EMOJI = {
    "Listening":  "🎧",
    "Speaking":   "🗣️",
    "Reading":    "📖",
    "Writing":    "✍️",
    "Grammar":    "📝",
    "Vocabulary": "💬",
}

def chart_font_color() -> str:
    return "#0d0d0d" if st.session_state.get("light_mode") else "white"

def add_emoji(skill: str) -> str:
    return f"{SKILL_EMOJI.get(skill, '📚')} {skill}"

ACHIEVEMENTS = [
    {"id": "first_hour",    "emoji": "⭐", "title": "First Hour",     "desc": "Log your first hour",         "check": lambda h, s, sk: h >= 1},
    {"id": "ten_hours",     "emoji": "🔟", "title": "Ten Hours",      "desc": "Accumulate 10 total hours",    "check": lambda h, s, sk: h >= 10},
    {"id": "fifty_hours",   "emoji": "🥈", "title": "Half Century",   "desc": "Reach 50 total hours",         "check": lambda h, s, sk: h >= 50},
    {"id": "hundred_hours", "emoji": "💯", "title": "Century Club",   "desc": "Reach 100 total hours",        "check": lambda h, s, sk: h >= 100},
    {"id": "streak_3",      "emoji": "🔥", "title": "On Fire",        "desc": "3-day streak",                 "check": lambda h, s, sk: s >= 3},
    {"id": "streak_7",      "emoji": "🗓️", "title": "Week Warrior",   "desc": "7-day streak",                 "check": lambda h, s, sk: s >= 7},
    {"id": "streak_30",     "emoji": "🏆", "title": "Monthly Master", "desc": "30-day streak",                "check": lambda h, s, sk: s >= 30},
    {"id": "polymath",      "emoji": "🎓", "title": "Polymath",       "desc": "Study 4+ different skills",    "check": lambda h, s, sk: sk >= 4},
    {"id": "level_5",       "emoji": "🚀", "title": "Level 5",        "desc": "Reach Level 5 (200h total)",   "check": lambda h, s, sk: h >= 200},
    {"id": "dedicated",     "emoji": "🦉", "title": "Dedicated",      "desc": "Study 500+ total minutes",     "check": lambda h, s, sk: h >= 500 / 60},
]

# ═══════════════════════════════════════════════════════════════
# PASSWORD — set APP_PASSWORD in Secrets to lock the app
# ═══════════════════════════════════════════════════════════════
def app_password() -> str:
    try:
        return str(st.secrets.get("APP_PASSWORD", ""))
    except Exception:  # no secrets file
        return ""

def require_password():
    """Stop here, before any data is loaded, until the password is typed."""
    password = app_password()
    if not password or st.session_state.get("unlocked"):
        return
    st.title("🇬🇧 English Pro Elite")
    with st.form("login"):
        typed = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Open", type="primary")
    if submitted:
        if hmac.compare_digest(typed.encode(), password.encode()):
            st.session_state.unlocked = True
            st.rerun()
        time.sleep(2)  # slows down guessing
        st.error("Wrong password.")
    st.stop()

require_password()

# ═══════════════════════════════════════════════════════════════
# CREDENTIALS
# ═══════════════════════════════════════════════════════════════
@st.cache_resource(show_spinner=False)
def load_credentials():
    try:
        if "GITHUB_TOKEN" in st.secrets:
            return {
                "saved_token": st.secrets["GITHUB_TOKEN"],
                "saved_repo":  st.secrets.get("GITHUB_REPO", ""),
                "gemini_key":  st.secrets.get("GEMINI_API_KEY", ""),
            }, True
    except Exception:
        pass
    if os.path.exists(CRED_FILE):
        try:
            with open(CRED_FILE, "r") as f:
                return json.load(f), False
        except Exception:
            pass
    return {}, False

local_creds, using_secrets = load_credentials()

# ═══════════════════════════════════════════════════════════════
# BACKGROUND
# ═══════════════════════════════════════════════════════════════
@st.cache_resource(show_spinner=False)
def _load_bg_base64(path: str) -> str:
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()

def set_background(png_file: str, light_mode: bool = False):
    bg           = _load_bg_base64(png_file)
    sidebar_bg   = "rgba(245,245,250,0.88)" if light_mode else "rgba(0,0,0,0.70)"
    tab_bg       = "rgba(255,255,255,0.85)" if light_mode else "rgba(20,20,20,0.60)"
    text_color   = "#0d0d0d"               if light_mode else "white"
    alert_bg     = "rgba(255,255,255,0.5)" if light_mode else "rgba(0,0,0,0.40)"
    alert_border = "rgba(0,0,0,0.15)"      if light_mode else "rgba(255,255,255,0.20)"

    light_extra = """
    /* ── Buttons: dark text on light bg ── */
    .stButton > button {
        color: #0d0d0d !important;
        background-color: rgba(255,255,255,0.90) !important;
        border: 1px solid rgba(0,0,0,0.18) !important;
    }
    .stButton > button:hover {
        background-color: rgba(220,220,230,0.95) !important;
        border-color: rgba(0,0,0,0.30) !important;
    }
    .stButton > button[kind="primary"] {
        color: #ffffff !important;
    }
    [data-testid="stChatInput"] textarea,
    [data-testid="stChatInput"] {
        background-color: rgba(255,255,255,0.92) !important;
        color: #0d0d0d !important;
        border: 1px solid rgba(0,0,0,0.20) !important;
    }
    [data-testid="stChatMessage"] {
        background-color: rgba(255,255,255,0.88) !important;
        border: 1px solid rgba(0,0,0,0.10) !important;
        border-radius: 12px !important;
    }
    [data-testid="stChatMessage"] p,
    [data-testid="stChatMessage"] span,
    [data-testid="stChatMessage"] div {
        color: #0d0d0d !important;
    }
    [data-testid="stHorizontalBlock"] .stButton > button,
    .stColumn .stButton > button {
        color: #0d0d0d !important;
        background-color: rgba(255,255,255,0.92) !important;
        border: 1px solid rgba(0,0,0,0.20) !important;
    }
    [data-testid="stSelectbox"] > div > div {
        background-color: rgba(255,255,255,0.92) !important;
        color: #0d0d0d !important;
        border: 1px solid rgba(0,0,0,0.20) !important;
    }
    [data-testid="stNumberInput"] input {
        background-color: rgba(255,255,255,0.92) !important;
        color: #0d0d0d !important;
    }
    [data-testid="stTextInput"] input {
        background-color: rgba(255,255,255,0.92) !important;
        color: #0d0d0d !important;
        border: 1px solid rgba(0,0,0,0.20) !important;
    }
    [data-testid="stExpander"] {
        background-color: rgba(255,255,255,0.80) !important;
        border: 1px solid rgba(0,0,0,0.12) !important;
    }
    [data-testid="stExpander"] summary span,
    [data-testid="stExpander"] p {
        color: #0d0d0d !important;
    }
    [data-testid="stMetric"] {
        background-color: rgba(255,255,255,0.75) !important;
        border-radius: 10px !important;
        padding: 8px !important;
    }
    .stTabs [data-baseweb="tab"] span {
        color: #0d0d0d !important;
    }
    .stCaption, small, caption {
        color: #444444 !important;
    }
    .ai-card {
        background: rgba(0,0,0,0.05) !important;
        color: #0d0d0d !important;
    }
    .xp-bar-outer {
        background: rgba(0,0,0,0.10) !important;
        border: 1px solid rgba(0,0,0,0.15) !important;
    }
    """ if light_mode else ""

    bg_css = (
        f'.stApp {{background-image:url("data:image/png;base64,{bg}");'
        f'background-size:cover;background-attachment:fixed;}}'
        if bg else
        f'.stApp {{background-color:{"#f0f2f6" if light_mode else "#0d1117"};}}'
    )
    st.markdown(f"""
    <style>
    {bg_css}
    [data-testid="stSidebar"]{{background-color:{sidebar_bg}!important;backdrop-filter:blur(10px);}}
    .stTabs [data-baseweb="tab-panel"]{{background-color:{tab_bg}!important;padding:20px;
        border-radius:15px;backdrop-filter:blur(5px);border:1px solid rgba(0,0,0,0.08);}}
    [data-testid="stMetricValue"]{{color:{text_color}!important;}}
    h1,h2,h3,h4,p,span,label,.stMarkdown div p{{color:{text_color}!important;}}
    .stAlert{{background-color:{alert_bg}!important;color:{text_color}!important;
        border:1px solid {alert_border}!important;}}
    .badge-card{{background:rgba(255,255,255,0.10);border-radius:12px;padding:12px 8px;
        text-align:center;border:1px solid rgba(255,255,255,0.18);margin-bottom:8px;
        transition:transform 0.15s ease;}}
    .badge-card:hover{{transform:translateY(-2px);}}
    .badge-locked{{opacity:0.32;filter:grayscale(100%);}}
    .onboarding-card{{background:rgba(0,0,0,0.48);border-radius:16px;padding:28px 24px;
        border:1px solid rgba(255,255,255,0.14);margin:16px 0;}}
    .onboarding-step{{margin-bottom:14px;font-size:1.02rem;}}
    @keyframes xp-fill{{from{{width:0%;}}to{{width:var(--xp-target);}}}}
    .xp-bar-outer{{background:rgba(255,255,255,0.12);border-radius:999px;height:18px;
        overflow:hidden;margin:6px 0 2px 0;border:1px solid rgba(255,255,255,0.18);}}
    .xp-bar-inner{{height:100%;border-radius:999px;
        animation:xp-fill 1.1s cubic-bezier(.4,0,.2,1) forwards;}}
    .ai-card{{background:rgba(255,255,255,0.07);border-radius:10px;padding:10px 14px;
        margin:6px 0;border-left:3px solid var(--accent-col,#00CC96);}}
    .cooldown-label{{font-size:0.82rem;opacity:0.85;margin-bottom:2px;}}
    .sched-card{{
        background:rgba(255,255,255,0.06);
        border-radius:12px;padding:14px 18px;
        border:1px solid rgba(255,255,255,0.14);
        margin-bottom:6px;
    }}
    .sched-done{{
        background:rgba(0,204,150,0.12);
        border-color:rgba(0,204,150,0.35);
        opacity:0.65;
    }}
    .sched-header{{
        font-size:0.78rem;font-weight:600;letter-spacing:0.07em;
        text-transform:uppercase;opacity:0.6;margin-bottom:6px;
    }}
    {light_extra}
    </style>
    """, unsafe_allow_html=True)

# ═══════════════════════════════════════════════════════════════
# SESSION STATE DEFAULTS
# ═══════════════════════════════════════════════════════════════
_DEFAULTS = {
    "df": None, "file_sha": None, "prev_level": 0,
    "zen_mode": False, "theme_selector": "Emerald City",
    "weekly_goal": 5, "daily_goal_mins": 60,
    "ask_ai_auto": False, "light_mode": False,
    "saved_token": local_creds.get("saved_token", ""),
    "saved_repo":  local_creds.get("saved_repo",  ""),
    "gemini_key":  local_creds.get("gemini_key",  ""),
    "milestone_reward": "Treat myself to coffee",
    "milestone_claimed_date": "",
    "last_ai_rec": "", "last_ai_response": {}, "last_ai_time": None,
    "ai_history": [], "last_diet_hash": "",
    "ai_target_skill": "All Skills", "last_monthly_review": "",
    "debug_perf": False, "accent_color": "#00CC96",
    "custom_skills": [],
    "mobile_mode": False, "prev_achievements": None,
    "loaded_source": None, "config_loaded": False, "load_error": "",
    "editor_version": 0,
    "study_schedule": [],
    "config_base": {},          # settings as last read/saved, to tell what this tab changed
    "log_rows": None,
    "ai_chat_history": [],
    "edit_schedule_id": None,
}
# Streamlit drops a widget's state when the widget isn't drawn (e.g. the Settings
# tab in Zen Mode). Re-assigning it keeps the value.
if "mobile_mode" in st.session_state:
    st.session_state.mobile_mode = st.session_state.mobile_mode

for k, v in _DEFAULTS.items():
    if k not in st.session_state:
        st.session_state[k] = v

# ═══════════════════════════════════════════════════════════════
# DATE NORMALIZATION HELPERS
# ═══════════════════════════════════════════════════════════════
def _naive_dates(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        try:
            if series.dt.tz is not None:
                return series.dt.tz_localize(None)
        except Exception:
            pass
    return series

def _naive_ts(d) -> pd.Timestamp:
    ts = pd.Timestamp(d)
    if ts.tzinfo is not None:
        ts = ts.tz_localize(None)
    return ts

# ═══════════════════════════════════════════════════════════════
# GITHUB
# ═══════════════════════════════════════════════════════════════
@st.cache_resource(show_spinner=False)
def get_gh_client(token):
    return Github(auth=Auth.Token(token))

def _empty_log() -> pd.DataFrame:
    return pd.DataFrame({
        "Date":       pd.Series(dtype="datetime64[ns]"),
        "Skill":      pd.Series(dtype="object"),
        "Time Spent": pd.Series(dtype="int64"),
        "Notes":      pd.Series(dtype="object"),
    })

def _normalise_log(df: pd.DataFrame) -> pd.DataFrame:
    df.columns = df.columns.str.strip()
    for col, default in (("Date", None), ("Skill", "General"), ("Time Spent", 0), ("Notes", "")):
        if col not in df.columns:
            df[col] = default
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce", format="mixed")
    df["Date"] = _naive_dates(df["Date"]).ffill().bfill()
    df["Time Spent"] = pd.to_numeric(df["Time Spent"], errors="coerce").fillna(0)
    # An all-empty column is read as float NaN, which breaks .str and the table editor
    df["Skill"] = df["Skill"].fillna("General").astype(str)
    df["Notes"] = df["Notes"].fillna("").astype(str)
    return df.sort_values("Date", ascending=False).reset_index(drop=True)

def _read_log(repo, file_path):
    """Read the log from GitHub → (df, sha). sha is None if the file doesn't exist yet."""
    try:
        cont = repo.get_contents(file_path)
    except UnknownObjectException:
        return _empty_log(), None
    text = cont.decoded_content.decode("utf-8-sig")
    if not text.strip():
        return _empty_log(), cont.sha
    return _normalise_log(pd.read_csv(io.StringIO(text))), cont.sha

def _log_to_csv(df: pd.DataFrame) -> str:
    if pd.api.types.is_datetime64_any_dtype(df["Date"]):
        df = df.assign(Date=df["Date"].dt.strftime("%Y-%m-%d"))
    return df.to_csv(index=False)

# Errors are raised (not returned), so a failed load is never cached.
@st.cache_data(ttl=300, show_spinner="Fetching data...")
def load_data_from_github(token, repo_name, file_path, schema_ver=SCHEMA_VERSION):
    t0 = time.perf_counter()
    repo = get_gh_client(token).get_repo(repo_name)
    df, sha = _read_log(repo, file_path)
    perf_log("load_data_from_github", t0)
    return df, sha

@st.cache_data(ttl=300, show_spinner=False)
def load_config_from_github(token, repo_name, file_path="config.json"):
    repo = get_gh_client(token).get_repo(repo_name)
    try:
        cont = repo.get_contents(file_path)
    except UnknownObjectException:
        return {}
    return json.loads(cont.decoded_content.decode("utf-8-sig"))

def _current_source() -> tuple:
    return (st.session_state.saved_repo.strip(), st.session_state.saved_token.strip())

def _current_config() -> dict:
    return {cfg: copy.deepcopy(st.session_state[key]) for cfg, key in CONFIG_MAP.items()}

def _merge_sessions(base: list, local: list, remote: list) -> list:
    """Three-way merge of the schedule, session by session (matched on id)."""
    before = {s["id"]: s for s in base}
    mine   = {s["id"]: s for s in local}
    merged = []
    for item in remote:
        sid = item["id"]
        if sid in before and sid not in mine:
            continue                                  # deleted in this tab
        changed_here = sid in mine and mine[sid] != before.get(sid)
        merged.append(mine[sid] if changed_here else item)
    remote_ids = {s["id"] for s in remote}
    merged += [s for s in local if s["id"] not in remote_ids and s != before.get(s["id"])]
    return merged

def _merge_config(base: dict, local: dict, remote: dict) -> dict:
    merged = dict(remote)
    for key, value in local.items():
        if key == "study_schedule":
            merged[key] = _merge_sessions(base.get(key) or [], value,
                                          _clean_schedule(remote.get(key)))
        elif key == "custom_skills":
            before, theirs = base.get(key) or [], remote.get(key) or []
            merged[key] = ([x for x in theirs if x in value or x not in before]
                           + [x for x in value if x not in before and x not in theirs])
        elif value != base.get(key) or key not in remote:
            merged[key] = value
    for retired in ("eco_mode", "ai_daily_cap_setting"):
        merged.pop(retired, None)
    return merged

def sync_config_to_github():
    """Save what this tab changed; settings changed on other devices are kept."""
    # Never write before the remote config has been read: defaults would erase it.
    if not st.session_state.config_loaded or st.session_state.loaded_source != _current_source():
        return
    repo_name, token = _current_source()
    base, local = st.session_state.config_base, _current_config()
    try:
        repo = get_gh_client(token).get_repo(repo_name)
        for attempt in range(3):
            try:
                cont = repo.get_contents("config.json")
            except UnknownObjectException:
                cont = None
            remote = json.loads(cont.decoded_content.decode("utf-8-sig")) if cont else {}
            merged = _merge_config(base, local, remote)
            text   = json.dumps(merged, indent=4)
            try:
                if cont is None:
                    repo.create_file("config.json", "Init Settings", text)
                else:
                    repo.update_file("config.json", "Update Settings", text, cont.sha)
                break
            except GithubException as e:
                if e.status not in (409, 422) or attempt == 2:
                    raise
                time.sleep(0.5)
    except Exception as e:
        st.toast(f"Config Save Error: {e}", icon="⚠️")
        return
    load_config_from_github.clear()   # otherwise a new session reads the old settings
    # Show other devices' changes. Only keys without a widget can be set at this point.
    for key in ("study_schedule", "custom_skills", "milestone_reward",
                "milestone_claimed_date", "last_monthly_review"):
        if key in merged:
            st.session_state[CONFIG_MAP[key]] = copy.deepcopy(merged[key])
    st.session_state.config_base = _current_config()

def _write_log(df: pd.DataFrame, sha):
    repo_name, token = _current_source()
    repo = get_gh_client(token).get_repo(repo_name)
    if sha is None:
        res = repo.create_file(DATA_FILE, "Init Elite Tracker", _log_to_csv(df))
    else:
        res = repo.update_file(DATA_FILE, "Sync Elite Tracker", _log_to_csv(df), sha)
    return res["content"].sha

def _adopt_log(df: pd.DataFrame, sha):
    st.session_state.df             = df
    st.session_state.file_sha       = sha
    st.session_state.editor_version += 1   # discard table edits made against the old rows
    load_data_from_github.clear()

def append_to_log(new_rows: pd.DataFrame, skip_logged: bool = False):
    """
    Add rows on top of the NEWEST data.csv, so entries saved from another
    device or tab are never overwritten. Returns None, or an error message.
    skip_logged: leave out rows whose Date + Notes are already in the file.
    """
    t0 = time.perf_counter()
    try:
        repo_name, token = _current_source()
        repo = get_gh_client(token).get_repo(repo_name)
        for attempt in range(3):
            latest, sha = _read_log(repo, DATA_FILE)
            rows = new_rows
            if skip_logged:
                seen = set(zip(latest["Date"], latest["Notes"]))
                rows = new_rows[[key not in seen
                                 for key in zip(new_rows["Date"], new_rows["Notes"])]]
                if rows.empty:
                    updated, new_sha = latest, sha   # nothing to write
                    break
            updated = pd.concat([latest, rows], ignore_index=True)
            updated = updated.sort_values("Date", ascending=False).reset_index(drop=True)
            try:
                new_sha = _write_log(updated, sha)
                break
            except GithubException as e:
                if e.status not in (409, 422) or attempt == 2:
                    raise
                time.sleep(0.5)
        _adopt_log(updated, new_sha)
        perf_log("append_to_log", t0)
        return None
    except Exception as e:
        return str(e)

def replace_log(df: pd.DataFrame):
    """Overwrite data.csv (table edits). Refuses if the file changed since it was loaded."""
    try:
        new_sha = _write_log(df, st.session_state.file_sha)
    except GithubException as e:
        if e.status in (409, 422):
            return ("data.csv changed on GitHub since this table was loaded. "
                    "Click 🔄 Refresh Application, then redo your edit.")
        return str(e)
    except Exception as e:
        return str(e)
    _adopt_log(df, new_sha)
    return None

# ═══════════════════════════════════════════════════════════════
# AUTO-LOAD
# ═══════════════════════════════════════════════════════════════
def _clean_schedule(items) -> list:
    """Make hand-edited or older config.json entries safe to use."""
    clean = []
    for item in items or []:
        try:
            clean.append({
                **item,
                "id":      str(item.get("id") or hashlib.md5(
                               json.dumps(item, sort_keys=True).encode()).hexdigest()[:8]),
                "day":     int(item.get("day", 0)) % 7,
                "skill":   str(item.get("skill") or "Listening"),
                "minutes": max(1, min(600, int(item.get("minutes", 30)))),
            })
        except (AttributeError, TypeError, ValueError):
            continue
    return clean

def _apply_remote_config(cfg: dict):
    for cfg_key, ss_key in CONFIG_MAP.items():
        st.session_state[ss_key] = cfg.get(cfg_key, _DEFAULTS[ss_key])
    ss = st.session_state
    ss.weekly_goal          = max(1,  min(40,  int(ss.weekly_goal)))
    ss.daily_goal_mins      = max(10, min(300, int(ss.daily_goal_mins)))
    if ss.theme_selector not in THEMES:
        ss.theme_selector = "Emerald City"
    ss.study_schedule = _clean_schedule(ss.study_schedule)
    ss.pop("reward_input", None)

# A different repo/token means the data in memory belongs to someone else
if st.session_state.loaded_source not in (None, _current_source()):
    st.session_state.update(df=None, file_sha=None, loaded_source=None,
                            config_loaded=False, prev_level=0, prev_achievements=None)

if st.session_state.df is None and all(_current_source()):
    _repo_name, _token = _current_source()
    try:
        _df, _sha = load_data_from_github(_token, _repo_name, DATA_FILE)
    except Exception as e:
        st.session_state.load_error = str(e)
    else:
        st.session_state.update(df=_df, file_sha=_sha, load_error="",
                                loaded_source=_current_source())
        st.session_state.editor_version += 1
        try:
            _apply_remote_config(load_config_from_github(_token, _repo_name))
            st.session_state.config_base   = _current_config()
            st.session_state.config_loaded = True
        except Exception as e:
            st.session_state.config_loaded = False
            st.session_state.load_error = f"config.json: {e}"

# Streamlit's own theme must follow the Light Mode toggle. Otherwise buttons,
# dialogs and menus follow the device theme and can become white-on-white.
# (st._config is internal API; the theme is shared by all sessions of this server.)
_base = "light" if st.session_state.light_mode else "dark"
if st._config.get_option("theme.base") != _base:
    st._config.set_option("theme.base", _base)
    st.rerun()

# After the config load, so a saved Light Mode applies on the very first run
set_background("background.jpg", light_mode=st.session_state.light_mode)

# ═══════════════════════════════════════════════════════════════
# STREAK (vectorized)
# ═══════════════════════════════════════════════════════════════
def _compute_streak_vectorized(date_series: pd.Series) -> int:
    today = today_wib()
    dates = [d for d in _naive_dates(date_series).dropna().dt.date.unique() if d <= today]
    if not dates:
        return 0
    dates_sorted = sorted(dates, reverse=True)
    if dates_sorted[0] not in (today, today - timedelta(days=1)):
        return 0
    ordinals = np.array([d.toordinal() for d in dates_sorted])
    diffs    = np.diff(ordinals)
    breaks   = np.where(diffs != -1)[0]
    return int(breaks[0]) + 1 if len(breaks) > 0 else len(dates_sorted)

# ═══════════════════════════════════════════════════════════════
# DASHBOARD STATS
# ═══════════════════════════════════════════════════════════════
# Not cached: the streak depends on today's date, not only on the data
def get_dashboard_stats(df: pd.DataFrame):
    t0 = time.perf_counter()
    if df is None or df.empty:
        return 0.0, 1, 0.0, 0
    total_hrs = df["Time Spent"].sum() / 60
    level     = int(total_hrs // 50) + 1
    xp        = (total_hrs % 50) / 50
    streak    = _compute_streak_vectorized(df["Date"])
    perf_log("get_dashboard_stats", t0)
    return total_hrs, level, xp, streak

# ═══════════════════════════════════════════════════════════════
# DERIVED STATE
# ═══════════════════════════════════════════════════════════════
def compute_derived(df: pd.DataFrame):
    extra       = pd.unique(df["Skill"].dropna().values).tolist()
    custom      = st.session_state.get("custom_skills", [])
    all_skills  = list(dict.fromkeys(BASE_SKILLS + extra + custom))

    diet = df.groupby("Skill")["Time Spent"].sum()

    today      = today_wib()
    week_start = _naive_ts(today - timedelta(days=today.weekday()))
    dates_col  = _naive_dates(df["Date"])
    in_week    = (dates_col >= week_start) & (dates_col <= _naive_ts(today))
    this_week  = float(df.loc[in_week, "Time Spent"].sum()) / 60
    return all_skills, diet, this_week

def recent_skill_totals(df: pd.DataFrame) -> dict:
    """
    Minutes in the last RECENT_DAYS days for the skills in use now: the six
    defaults, custom and scheduled skills, and anything logged in that window.
    Old labels that are no longer used are left out.
    """
    today  = today_wib()
    dates  = _naive_dates(df["Date"]).dt.normalize()
    window = df[(dates >= _naive_ts(today - timedelta(days=RECENT_DAYS - 1)))
                & (dates <= _naive_ts(today))]
    minutes = window.groupby("Skill")["Time Spent"].sum()
    names = dict.fromkeys(
        BASE_SKILLS
        + list(st.session_state.custom_skills or [])
        + [s["skill"] for s in st.session_state.study_schedule]
        + list(minutes.index)
    )
    return {name: int(round(minutes.get(name, 0))) for name in names}

def weakest_skills(totals: dict) -> str:
    """Every skill tied for the fewest minutes."""
    if not totals:
        return "General"
    low = min(totals.values())
    return ", ".join(name for name, mins in totals.items() if mins == low)

# ═══════════════════════════════════════════════════════════════
# PLOTLY CHARTS
# ═══════════════════════════════════════════════════════════════
@st.cache_data(show_spinner=False)
def build_area_chart(df: pd.DataFrame, accent_color: str, title: str,
                     font_color: str, today: date):
    daily = df.groupby(_naive_dates(df["Date"]).dt.normalize())["Time Spent"].sum()
    if not daily.empty:
        # Days without study count as 0, so "7d avg" really means 7 days
        end   = max(daily.index.max(), pd.Timestamp(today))
        daily = daily.reindex(pd.date_range(daily.index.min(), end, freq="D"), fill_value=0)
    daily = daily.rename_axis("Date").reset_index()
    daily["7d avg"]  = daily["Time Spent"].rolling(7,  min_periods=1).mean()
    daily["30d avg"] = daily["Time Spent"].rolling(30, min_periods=1).mean()
    fig = px.area(daily, x="Date", y="Time Spent", title=title,
                  color_discrete_sequence=[accent_color])
    fig.add_scatter(x=daily["Date"], y=daily["7d avg"],  mode="lines", name="7d avg",
                    line=dict(color="orange", width=1.5, dash="dot"))
    fig.add_scatter(x=daily["Date"], y=daily["30d avg"], mode="lines", name="30d avg",
                    line=dict(color="cyan",   width=1.5, dash="dash"))
    fig.update_layout(plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                      font_color=font_color, legend=dict(orientation="h", y=-0.22))
    return fig

@st.cache_data(show_spinner=False)
def build_pie_chart(skill_names: tuple, skill_values: tuple, font_color: str):
    emoji_names = tuple(add_emoji(s) for s in skill_names)
    fig = px.pie(names=emoji_names, values=skill_values, hole=0.5, title="Skill Diet")
    fig.update_layout(showlegend=False, plot_bgcolor="rgba(0,0,0,0)",
                      paper_bgcolor="rgba(0,0,0,0)", font_color=font_color)
    return fig

@st.cache_data(show_spinner=False)
def build_heatmap(df: pd.DataFrame, accent_color: str, font_color: str, today: date):
    cutoff    = _naive_ts(today - timedelta(days=90))
    dates_col = _naive_dates(df["Date"]).dt.normalize()
    daily = (
        df.groupby(dates_col)["Time Spent"].sum()
        .reindex(pd.date_range(cutoff, _naive_ts(today), freq="D"), fill_value=0)
        .rename_axis("Date").reset_index(name="Minutes")
    )
    # Label weeks by their Monday: ISO week numbers sort wrongly across New Year
    monday        = daily["Date"] - pd.to_timedelta(daily["Date"].dt.weekday, unit="D")
    daily["Week"] = monday.dt.strftime("%d %b")
    daily["DOW"]  = daily["Date"].dt.day_name()
    dow_order = SCHEDULE_DAYS
    fig = px.density_heatmap(
        daily, x="Week", y="DOW", z="Minutes",
        category_orders={"DOW": dow_order, "Week": daily["Week"].unique().tolist()},
        color_continuous_scale=["#111111", accent_color],
        title="90-Day Study Heatmap",
    )
    fig.update_layout(plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                      font_color=font_color, coloraxis_showscale=False,
                      yaxis=dict(categoryorder="array", categoryarray=dow_order))
    fig.update_xaxes(type="category", title="Week of")
    return fig

@st.cache_data(show_spinner=False)
def build_skill_bars(diet: pd.Series, accent_color: str, font_color: str):
    df_bar = diet.reset_index()
    df_bar.columns = ["Skill", "Minutes"]
    df_bar["Skill"] = df_bar["Skill"].apply(add_emoji)
    df_bar = df_bar.sort_values("Minutes", ascending=True)
    fig = px.bar(df_bar, x="Minutes", y="Skill", orientation="h",
                 title="Minutes Per Skill", color="Minutes",
                 color_continuous_scale=["#222222", accent_color])
    fig.update_layout(plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                      font_color=font_color, coloraxis_showscale=False, showlegend=False)
    return fig

@st.cache_data(show_spinner=False)
def build_daily_ring(today_mins: float, goal_mins: int, accent_color: str, font_color: str):
    ceiling = max(float(goal_mins), today_mins, 1.0)
    fig = go.Figure(go.Indicator(
        mode="gauge+number", value=today_mins,
        number={"suffix": " min", "font": {"color": font_color, "size": 22}},
        title={"text": f"Today vs {goal_mins} min goal", "font": {"color": font_color, "size": 13}},
        gauge={"axis": {"range": [0, ceiling], "tickcolor": font_color},
               "bar": {"color": accent_color}, "bgcolor": "rgba(0,0,0,0)",
               "bordercolor": "rgba(128,128,128,0.4)",
               "threshold": {"line": {"color": font_color, "width": 2}, "value": goal_mins}},
    ))
    fig.update_layout(paper_bgcolor="rgba(0,0,0,0)", font_color=font_color,
                      height=220, margin=dict(t=40, b=10, l=20, r=20))
    return fig

# ═══════════════════════════════════════════════════════════════
# AI HELPERS
# ═══════════════════════════════════════════════════════════════
def _diet_hash(diet_dict: dict) -> str:
    return hashlib.md5(json.dumps(diet_dict, sort_keys=True).encode()).hexdigest()

def _check_ai_rate_limit() -> tuple:
    last = st.session_state.last_ai_time
    if last:
        wait = AI_MIN_INTERVAL - (now_wib() - last).total_seconds()
        if wait > 0:
            return False, f"Cooling down — ready in {wait:.0f}s.", float(wait)
    return True, "", 0.0

def _strip_fences(text: str) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()).strip()

def _parse_ai_json(text: str) -> dict:
    try:
        result = json.loads(_strip_fences(text))
        if isinstance(result, dict):
            return {k: str(result.get(k) or "") for k in ("tip", "exercise", "resource")}
    except Exception:
        pass
    return {"tip": text.strip(), "exercise": "", "resource": ""}

def _generate(api_key: str, prompt: str, json_mode: bool = False) -> str:
    """One Gemini call."""
    client = genai.Client(api_key=api_key)
    config = (genai_types.GenerateContentConfig(response_mime_type="application/json")
              if json_mode else None)
    st.session_state.last_ai_time = now_wib()   # failed calls also start the cooldown
    response = client.models.generate_content(
        model=GEMINI_MODEL, contents=prompt, config=config)
    text = (response.text or "").strip()
    if not text:
        raise RuntimeError("Gemini returned an empty response.")
    return text

# ═══════════════════════════════════════════════════════════════
# AI COACH
# ═══════════════════════════════════════════════════════════════
def get_ai_recommendation(api_key, skill_totals, target_skill="All Skills",
                          streak=0, level=1, last_tip="",
                          weekly_goal=5.0, this_week=0.0,
                          monthly_review=False) -> dict:
    if not api_key:
        return {"tip": "Please provide a Gemini API key.", "exercise": "", "resource": "",
                "error": True}
    try:
        compact = json.dumps(skill_totals, separators=(",", ":"))
        weakest = weakest_skills(skill_totals)
        ctx_parts = [f"SkillMinutesInLast{RECENT_DAYS}Days:{compact}"]
        if level > 1:     ctx_parts.append(f"Level:{level}")
        if streak > 0:    ctx_parts.append(f"Streak:{streak}d")
        if this_week > 0: ctx_parts.append(f"ThisWeek:{this_week:.1f}/{weekly_goal}h")
        if last_tip:      ctx_parts.append(f"PreviousTip(doNotRepeat):{last_tip[:80]}")
        ctx      = ". ".join(ctx_parts)
        json_fmt = 'Reply ONLY with valid JSON (no markdown): {"tip":"...","exercise":"...","resource":"..."}'
        if monthly_review:
            prompt = (f"English coach. {ctx}. Monthly review: celebrate strengths, "
                      f"focus on weakest skill ({weakest}), set 3 goals. ≤150 words. {json_fmt}")
        elif target_skill != "All Skills":
            prompt = (f"English coach. {ctx}. Weakest:{weakest}. "
                      f"Focus ONLY on '{target_skill}'. ONE tip. ≤60 words. {json_fmt}")
        else:
            prompt = (f"English coach. {ctx}. "
                      f"Target weakest:{weakest}. ONE tip. ≤60 words. {json_fmt}")
        return _parse_ai_json(_generate(api_key, prompt, json_mode=True))
    except Exception as e:
        return {"tip": f"AI Error: {e}", "exercise": "", "resource": "", "error": True}

# ═══════════════════════════════════════════════════════════════
# ACHIEVEMENTS
# ═══════════════════════════════════════════════════════════════
def evaluate_achievements(total_hrs, streak, unique_skills) -> set:
    unlocked = set()
    for ach in ACHIEVEMENTS:
        try:
            if ach["check"](total_hrs, streak, unique_skills):
                unlocked.add(ach["id"])
        except Exception:
            pass
    return unlocked

# ═══════════════════════════════════════════════════════════════
# SCHEDULE DONE-STATE (persistent via CSV data)
# ═══════════════════════════════════════════════════════════════
def _get_schedule_done_from_data(today_items: list, today_date) -> set:
    """Return set of item_ids that have already been logged today."""
    df = st.session_state.df
    if df is None or df.empty:
        return set()
    dates_norm = _naive_dates(df["Date"])
    today_data = df[dates_norm.dt.date == today_date]
    if today_data.empty:
        return set()
    done_ids = set()
    for item in today_items:
        item_id = item.get("id", "")
        if not item_id:
            continue
        if today_data["Notes"].astype(str).str.contains(item_id, regex=False).any():
            done_ids.add(item_id)
    return done_ids

# ═══════════════════════════════════════════════════════════════
# EDIT SCHEDULE DIALOG
# ═══════════════════════════════════════════════════════════════
def _session_key(item: dict) -> tuple:
    """Sessions with the same key are "the same schedule" repeated on other days."""
    return (item.get("skill"), item.get("minutes"),
            str(item.get("name") or "").strip().lower())

def _session_label(item: dict) -> str:
    name  = str(item.get("name") or "").strip()
    label = f"{SCHEDULE_DAYS[item['day']][:3]} · {item['minutes']} min"
    return f"{label} · {name}" if name else label

def _override_key(item: dict) -> str:
    # Planned minutes are part of the key, so editing the plan resets today's override
    return f"sched_override_{item.get('id', '')}_{item.get('minutes', 30)}"

@st.dialog("✏️ Edit Schedule Item")
def edit_schedule_dialog(item_id: str, all_skills: list):
    schedule = st.session_state.study_schedule
    item     = next((s for s in schedule if s.get("id") == item_id), None)

    if not item:
        st.error("Schedule item not found.")
        if st.button("Close"):
            st.rerun()
        return

    current_name  = item.get("name", "")
    current_day   = item.get("day", 0)
    current_skill = item.get("skill", all_skills[0] if all_skills else "Listening")
    current_mins  = max(MIN_PLAN, min(MAX_PLAN, int(item.get("minutes", 30))))
    if current_skill not in all_skills:
        all_skills = all_skills + [current_skill]

    new_name = st.text_input(
        "Session Name (optional)",
        value=current_name,
        placeholder=f"e.g. Morning {current_skill} Practice",
        key=f"edit_sched_name_{item_id}",
    )
    new_day = st.selectbox(
        "Day", SCHEDULE_DAYS,
        index=current_day,
        key=f"edit_sched_day_{item_id}",
    )
    skill_idx = all_skills.index(current_skill)
    new_skill = st.selectbox(
        "Skill", all_skills,
        index=skill_idx,
        format_func=add_emoji,
        key=f"edit_sched_skill_{item_id}",
    )
    new_mins = st.number_input(
        "Minutes (planned)", min_value=MIN_PLAN, max_value=MAX_PLAN,
        value=current_mins,
        key=f"edit_sched_mins_{item_id}",
    )

    # Other days that can follow this edit: identical sessions are pre-selected
    same_skill = {
        s["id"]: s
        for s in sorted(schedule, key=lambda s: s["day"])
        if s["id"] != item_id and s.get("skill") == item.get("skill")
    }
    also_ids = []
    if same_skill:
        also_ids = st.multiselect(
            "🔁 Also change these days",
            list(same_skill),
            default=[i for i, s in same_skill.items()
                     if _session_key(s) == _session_key(item)],
            format_func=lambda i: _session_label(same_skill[i]),
            key=f"edit_sched_also_{item_id}",
            help="Skill, minutes and name changes are copied to these. "
                 "A new day applies only to the session you're editing.",
        )

    cs, cc = st.columns(2)
    with cs:
        if st.button("💾 Save", type="primary", width="stretch"):
            # Copy only what was actually changed, so other differences survive
            changes = {
                field: new
                for field, old, new in (
                    ("name",    current_name,  new_name.strip()),
                    ("skill",   current_skill, new_skill),
                    ("minutes", current_mins,  int(new_mins)),
                )
                if new != old
            }
            if "skill" in changes:
                changes["method"] = ""   # that activity text was for the old skill
            targets = {item_id, *(also_ids if changes else [])}
            for s in schedule:
                if s.get("id") in targets:
                    s.update(changes)
            item["day"] = SCHEDULE_DAYS.index(new_day)
            st.session_state.study_schedule = schedule
            sync_config_to_github()
            display = new_name.strip() or add_emoji(new_skill)
            where   = (f"{len(targets)} sessions" if len(targets) > 1 else new_day)
            st.toast(f"✅ Updated: {display} · {where}", icon="📅")
            st.rerun()
    with cc:
        if st.button("Cancel", width="stretch"):
            st.rerun()

# ═══════════════════════════════════════════════════════════════
# AI CHAT TRACKER CONTEXT BUILDER
# ═══════════════════════════════════════════════════════════════
def _build_tracker_context(recent: dict, total_hrs: float, streak: int, level: int,
                            this_week: float, weekly_goal: float,
                            today_mins: float, daily_goal_mins: int) -> str:
    xp_pct      = int((total_hrs % 50) / 50 * 100)
    hrs_to_next = 50 - (total_hrs % 50)

    lines = [
        "English tracker data (use this to answer the user's question):",
        f"• Total: {total_hrs:.1f}h | Level {level} ({xp_pct}% to next, ~{hrs_to_next:.1f}h away)",
        f"• Streak: {streak} days",
        f"• This week: {this_week:.1f}/{weekly_goal}h",
        f"• Today: {today_mins:.0f}/{daily_goal_mins} min",
        f"• Minutes per skill in the last {RECENT_DAYS} days: "
        f"{json.dumps(recent, separators=(',', ':'))}",
        f"• Weakest skill(s) in the last {RECENT_DAYS} days: {weakest_skills(recent)}",
    ]
    return "\n".join(lines)

# ═══════════════════════════════════════════════════════════════
# AI SCHEDULE SUGGESTION HELPERS
# ═══════════════════════════════════════════════════════════════
def _is_schedule_request(text: str) -> bool:
    """Return True when the user's message is asking for a study schedule."""
    keywords = [
        "schedule", "jadwal", "plan my week", "study plan", "timetable",
        "routine", "rencana", "buatkan jadwal", "weekly plan", "daily plan",
        "create a plan", "make a plan", "suggest a schedule", "buat jadwal",
    ]
    lower = text.lower()
    return any(k in lower for k in keywords)


def _extract_requested_minutes(text: str) -> tuple:
    """
    Parse duration from the user message.
    Returns (minutes: int|None, is_daily_total: bool).

    "1 jam per hari" / "1 hour per day"  → (60, True)   ← daily total
    "1 jam"          / "1 hour"           → (60, False)  ← per-session
    no match                              → (None, False)
    """
    lower = text.lower()
    # \b after the unit: "2 minggu" must not be read as "2 min"
    time_pat = r'(\d+(?:[.,]\d+)?)\s*(jam|hours|hour|hrs|hr|h|menit|mnt|minutes|minute|mins|min|m)\b'
    daily_pat = time_pat + r'\s*(?:(?:per|a|setiap|tiap|each)\s*(?:hari|day)|sehari|daily)\b'

    def _to_mins(val_str, unit):
        v = float(val_str.replace(",", "."))
        return int(round(v * 60)) if unit in ("jam","hour","hours","hr","hrs","h") else int(round(v))

    # Check daily-total pattern first ("1 jam per hari")
    m = re.search(daily_pat, lower)
    if m:
        return _to_mins(m.group(1), m.group(2)), True

    # Fallback: plain duration ("1 jam", "60 menit")
    m = re.search(time_pat, lower)
    if m:
        return _to_mins(m.group(1), m.group(2)), False

    return None, False


def _extract_sessions_per_day(text: str) -> tuple:
    """
    Parse how many sessions per day the user wants.
    Returns (count: int, was_explicit: bool).
    was_explicit=False when not stated — caller decides the default.

    FIX: Default changed from 3 → 1.
    When the user says "30m a day" without specifying a session count,
    they mean ONE 30-minute session per day, not three.
    """
    lower = text.lower()
    pattern = (
        r'(\d+)\s*'
        r'(?:sesi|sessions?|skills?|jadwal|materi)\s*'
        r'(?:(?:per|a|setiap|tiap|each)\s*(?:hari|day)|sehari|daily)'
    )
    m = re.search(pattern, lower)
    if m:
        return max(1, min(6, int(m.group(1)))), True
    # ── FIX: was `return 3, False` — caused "30m" → 3×30 = 90 min ──
    return 1, False


def _enforce_sessions_per_day(schedule: list, max_per_day: int) -> list:
    """
    Post-processing guard: trim AI-generated schedule so each day has
    at most `max_per_day` sessions.  Keeps the first N sessions per day
    in the order the AI returned them (AI usually puts the most
    important ones first).

    This is the second line of defence after the prompt instruction —
    Gemini sometimes ignores session-count constraints even when they
    are clearly stated, so we enforce the limit here unconditionally.
    """
    day_counts: dict = defaultdict(int)
    result = []
    for item in schedule:
        day = int(item.get("day", 0)) % 7
        if day_counts[day] < max_per_day:
            result.append(item)
            day_counts[day] += 1
    return result


def _build_schedule_ai_prompt(
    user_input: str,
    tracker_ctx: str,
    history_str: str,
    all_skills: list,
) -> tuple:
    """
    Build the Gemini prompt that returns structured schedule JSON.

    Returns (prompt_str, max_sessions_per_day) so the caller can pass
    max_sessions_per_day to _enforce_sessions_per_day() after parsing.

    Key logic:
      - "1 jam"                   → 1 session × 60 min/day
      - "1 jam per hari"          → 1 session × 60 min/day (daily total)
      - "3 sesi per hari, 30 min" → 3 sessions × 30 min/day (both explicit)
      - "3 sesi per hari"         → 3 sessions × 30 min/day (sessions explicit)
    """
    skills_json                          = json.dumps(all_skills)
    raw_mins, is_daily_total             = _extract_requested_minutes(user_input)
    _sessions_count, _sessions_explicit  = _extract_sessions_per_day(user_input)

    # ── Resolve sessions count and per-session minutes ────────
    if raw_mins and is_daily_total and _sessions_explicit:
        requested_sessions = _sessions_count
        session_mins       = max(10, raw_mins // requested_sessions)
        requested_mins     = session_mins
        duration_rule = (
            f"CRITICAL RULE: The user wants {raw_mins} minutes TOTAL per day "
            f"across {requested_sessions} session(s). "
            f"Each session MUST have \"minutes\": {session_mins}. Do NOT change this."
        )
        duration_example = str(session_mins)
        minutes_note = (
            f"each session = {session_mins} min "
            f"({requested_sessions} × {session_mins} = {raw_mins} min/day total)"
        )
    elif raw_mins and is_daily_total and not _sessions_explicit:
        # "30m per day" with no session count → 1 session of that duration
        requested_sessions = 1
        requested_mins     = raw_mins
        duration_rule = (
            f"CRITICAL RULE: The user wants {raw_mins} minutes per day (1 session). "
            f"Every session MUST have \"minutes\": {raw_mins}. Do NOT change this. "
            f"Do NOT create more than 1 session per day."
        )
        duration_example = str(raw_mins)
        minutes_note     = f"each session MUST be exactly {raw_mins} minutes — 1 session per day only"
    elif raw_mins and not _sessions_explicit:
        # "30m" with NO sessions count → 1 session of that duration per day
        requested_sessions = 1
        requested_mins     = raw_mins
        duration_rule = (
            f"CRITICAL RULE: The user wants 1 session of {raw_mins} minutes per day. "
            f"Every session MUST have \"minutes\": {raw_mins}. "
            "Do NOT add extra sessions. Each day gets EXACTLY 1 session."
        )
        duration_example = str(raw_mins)
        minutes_note     = f"each session MUST be exactly {raw_mins} minutes — 1 session per day only"
    elif raw_mins and _sessions_explicit:
        # User gave BOTH sessions count AND duration per session
        requested_sessions = _sessions_count
        requested_mins     = raw_mins
        duration_rule = (
            f"CRITICAL RULE: The user requested {raw_mins}-minute sessions. "
            f"Every session MUST have \"minutes\": {raw_mins}. Do NOT change this."
        )
        duration_example = str(raw_mins)
        minutes_note     = f"each session MUST be exactly {raw_mins} minutes"
    else:
        # No duration specified at all
        requested_sessions = _sessions_count
        requested_mins     = None
        duration_rule      = "Use 20-45 min per session unless the user specified otherwise."
        duration_example   = "30"
        minutes_note       = "each session 20-45 min"

    example_json = (
        '{"name":"e.g. Morning Listening","day":0,"skill":"Listening","minutes":'
        + duration_example
        + ',"method":"e.g. Listen to a 10-min podcast and note 5 new words"}'
    )

    prompt = (
        "You are an English learning coach. The user wants a study schedule.\n\n"
        f"{tracker_ctx}\n\n"
        f"VALID SKILL NAMES — the \"skill\" field MUST be one of these exact strings: {skills_json}\n"
        "Do NOT invent names like \"Review\", \"Practice\", \"Mixed\", \"General\". "
        "Choose the single best matching skill from the list for every session.\n"
        "Day numbers: 0=Monday 1=Tuesday 2=Wednesday 3=Thursday "
        "4=Friday 5=Saturday 6=Sunday\n\n"
        f"{history_str}"
        f"User request: {user_input}\n\n"
        f"{duration_rule}\n\n"
        "Respond ONLY with valid JSON (no markdown fences, no text outside JSON):\n"
        '{"message":"2-sentence motivating intro","schedule":[' +
        example_json +
        "]}\n"
        f"Rules:\n"
        f"- Pick 5 study days (2 rest days), unless the user asks for specific days "
        f"or a different number of days\n"
        f"- Each active day gets EXACTLY {requested_sessions} session(s) — no more, no fewer\n"
        f"- Do NOT put the same skill twice on the same day\n"
        f"- Prioritise the weakest skill(s) but spread the skills across the week\n"
        f"- {minutes_note}\n"
        f"- Only use skill names from the valid list above\n"
        "- Every session MUST include a \"method\" field: a clear 1-2 sentence activity "
        "the user should do (e.g. \"Watch a 10-min YouTube video in English and write down 5 new words you hear\"). "
        "Make it practical and specific to the skill."
    )

    return prompt, requested_sessions


def _parse_ai_schedule(text: str) -> tuple:
    """
    Parse Gemini response that may contain a schedule JSON.
    Returns (message_str, schedule_list).
    schedule_list is [] when the response is not schedule JSON.
    """
    candidates = [
        text.strip(),
        re.sub(r"^```json\s*|```\s*$", "", text.strip(), flags=re.M).strip(),
    ]
    for candidate in candidates:
        try:
            data = json.loads(candidate)
            if isinstance(data, dict) and "schedule" in data:
                return str(data.get("message", "")), list(data["schedule"])
        except Exception:
            pass

    # Fallback: look for embedded JSON object containing "schedule"
    m = re.search(r'\{[^{}]*"schedule"\s*:\s*\[[\s\S]*?\]\s*\}', text)
    if m:
        try:
            data = json.loads(m.group())
            return str(data.get("message", "")), list(data.get("schedule", []))
        except Exception:
            pass

    return text.strip(), []


def _resolve_skill(raw: str, all_skills: list) -> str:
    """
    Map an AI-generated skill name to the closest valid entry in all_skills.
    Priority: exact → case-insensitive → substring → first-word → weighted char overlap.
    Never blindly returns all_skills[0].
    """
    if not all_skills:
        return "Listening"
    if raw in all_skills:
        return raw
    lower_raw = raw.lower()
    # Case-insensitive exact
    for s in all_skills:
        if s.lower() == lower_raw:
            return s
    # Valid skill contained in raw  e.g. "Vocabulary" in "Vocabulary & Review"
    for s in all_skills:
        if s.lower() in lower_raw:
            return s
    # Raw contained in a valid skill
    for s in all_skills:
        if lower_raw in s.lower():
            return s
    # First-word match
    raw_first = lower_raw.split()[0] if lower_raw.split() else ""
    for s in all_skills:
        if s.lower().startswith(raw_first):
            return s
    # Weighted character-set overlap — normalised by skill name length
    def _score(skill, text):
        s_chars = set(skill.lower().replace(" ", ""))
        t_chars = set(text.lower().replace(" ", ""))
        return len(s_chars & t_chars) / max(len(s_chars), 1)
    return max(all_skills, key=lambda s: _score(s, raw))


def _normalise_sessions(raw_items: list, all_skills: list) -> list:
    """Turn whatever the model returned into safe, uniform session dicts."""
    day_names = {d.lower(): i for i, d in enumerate(SCHEDULE_DAYS)}
    sessions  = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_day = str(item.get("day", 0)).strip().lower()
        try:
            day = day_names[raw_day] if raw_day in day_names else int(float(raw_day)) % 7
        except ValueError:
            continue
        try:
            minutes = int(float(item.get("minutes", 30)))
        except (TypeError, ValueError):
            minutes = 30
        sessions.append({
            "skill":   _resolve_skill(str(item.get("skill") or ""), all_skills),
            "day":     day,
            "minutes": max(MIN_PLAN, min(MAX_PLAN, minutes)),
            "name":    str(item.get("name") or "").strip(),
            "method":  " ".join(str(item.get("method") or "").split()),
        })
    return sessions


def _render_schedule_cards(schedule_items: list, all_skills: list, msg_idx: int):
    """
    Render AI-suggested schedule sessions grouped by day.
    Each day gets a header, then its sessions with individual ➕ buttons.
    A bulk Add All button appears at the bottom.
    """
    if not schedule_items:
        return

    accent = st.session_state.accent_color

    normalised = _normalise_sessions(schedule_items, all_skills)

    # ── Group by day, preserving Mon→Sun order ────────────────
    by_day = defaultdict(list)
    for item in normalised:
        by_day[item["day"]].append(item)
    sorted_days = sorted(by_day.keys())   # 0=Mon … 6=Sun

    existing_schedule = st.session_state.study_schedule
    existing_keys = {
        (s.get("skill"), int(s.get("day", 0)), int(s.get("minutes", 0)))
        for s in existing_schedule
    }

    st.markdown(
        "<div style='margin-top:10px;font-size:0.8rem;opacity:0.65;"
        "font-weight:700;letter-spacing:0.07em;text-transform:uppercase;"
        "margin-bottom:8px'>📅 Suggested Schedule</div>",
        unsafe_allow_html=True,
    )

    # ── Render day-by-day: ONE combined card per day ──────────
    for day_idx in sorted_days:
        day_items = by_day[day_idx]
        day_name  = SCHEDULE_DAYS[day_idx]
        day_mins  = sum(it["minutes"] for it in day_items)

        session_blocks = []
        for i, item in enumerate(day_items):
            skill   = item["skill"]
            mins    = item["minutes"]
            name    = item["name"]
            display = html.escape(name or add_emoji(skill))
            already = (skill, day_idx, mins) in existing_keys

            added_badge = (
                f"&nbsp;<span style='font-size:0.70rem;color:{accent}'>✅ Added</span>"
                if already else ""
            )
            method      = item.get("method", "").strip()
            method_html = (
                f"<div style='font-size:0.72rem;opacity:0.75;margin-top:4px;"
                f"font-style:italic;line-height:1.4'>📌 {html.escape(method)}</div>"
                if method else ""
            )
            divider = (
                f"<div style='border-top:1px solid rgba(255,255,255,0.10);"
                f"margin:10px 0 8px 0'></div>"
                if i > 0 else ""
            )
            session_blocks.append(
                f"{divider}"
                f"<div><b>{display}</b>&nbsp;"
                f"<span style='font-size:0.74rem;opacity:0.60'>"
                f"{html.escape(add_emoji(skill))} · {mins} min"
                f"</span>{added_badge}"
                f"{method_html}</div>"
            )

        st.markdown(
            f"<div style='background:rgba(255,255,255,0.06);"
            f"border-radius:10px;padding:12px 14px;"
            f"border-left:3px solid {accent};margin:10px 0 4px 0'>"
            f"<div style='font-size:0.82rem;font-weight:700;opacity:0.9;"
            f"margin-bottom:8px'>📆 {day_name} "
            f"<span style='font-size:0.72rem;opacity:0.6;font-weight:400'>"
            f"— {len(day_items)} session(s) · {day_mins} min total</span>"
            f"</div>"
            + "".join(session_blocks) +
            "</div>",
            unsafe_allow_html=True,
        )

        day_addable = [
            item for item in day_items
            if (item["skill"], day_idx, item["minutes"]) not in existing_keys
        ]
        if day_addable:
            if st.button(
                f"➕ Add {day_name} ({len(day_addable)} session(s))",
                key=f"sched_add_day_{msg_idx}_{day_idx}",
                width="stretch",
                help=f"Add all sessions for {day_name}",
            ):
                for item in day_addable:
                    st.session_state.study_schedule.append({
                        "id":      str(uuid.uuid4())[:8],
                        "name":    item["name"],
                        "day":     day_idx,
                        "skill":   item["skill"],
                        "minutes": item["minutes"],
                        "method":  item.get("method", "").strip(),
                    })
                sync_config_to_github()
                st.toast(f"✅ {day_name} sessions added!", icon="📅")
                st.rerun()

    # ── Add All button ────────────────────────────────────────
    addable = [
        item for item in normalised
        if (item["skill"], item["day"], item["minutes"]) not in existing_keys
    ]
    if len(addable) > 1:
        st.markdown("<div style='margin-top:8px'></div>", unsafe_allow_html=True)
        if st.button(
            f"➕ Add All {len(addable)} Sessions to Schedule",
            key=f"sched_add_all_{msg_idx}",
            type="primary",
            width="stretch",
        ):
            for item in addable:
                st.session_state.study_schedule.append({
                    "id":      str(uuid.uuid4())[:8],
                    "name":    item["name"],
                    "day":     item["day"],
                    "skill":   item["skill"],
                    "minutes": item["minutes"],
                    "method":  item.get("method", ""),
                })
            sync_config_to_github()
            st.toast(f"✅ Added {len(addable)} sessions to your schedule!", icon="📅")
            st.rerun()


# ═══════════════════════════════════════════════════════════════
# FREE-FORM AI CHAT (with schedule detection)
# ═══════════════════════════════════════════════════════════════
def _queue_chat(text: str = None):
    st.session_state["_chat_pending"] = text or st.session_state.get("ai_chat_input")

def _clear_chat():
    st.session_state.ai_chat_history = []

@st.fragment
def render_ai_chat(diet_dict: dict, total_hrs: float = 0.0, streak: int = 0, level: int = 1,
                   this_week: float = 0.0, today_mins: float = 0.0,
                   all_skills: list = None):
    _all_skills = all_skills or []

    # A new message is queued by a callback, so this run draws everything in order
    user_input = st.session_state.pop("_chat_pending", None)
    if user_input and st.session_state.gemini_key:
        allowed, reason, _ = _check_ai_rate_limit()
        if allowed:
            st.session_state.ai_chat_history = (
                st.session_state.ai_chat_history
                + [{"role": "user", "content": user_input}]
            )[-19:]
        else:
            st.warning(f"⏳ {reason} Message not sent: “{user_input}”")
            user_input = None

    hcol, bcol = st.columns([4, 1])
    with hcol:
        st.markdown("### 💬 Chat with Your AI Coach")
        st.caption(
            "Ask anything — or try *'Create a weekly schedule for me!'* "
            "to get a plan you can add directly. Your full tracker data is shared."
        )
    with bcol:
        if st.session_state.ai_chat_history:
            st.button("🗑️ Clear", width="stretch", help="Clear chat history",
                      on_click=_clear_chat)

    if not st.session_state.gemini_key:
        st.info("💡 Add your Gemini API key in the sidebar to use this feature.")
        return

    # ── Render existing history ───────────────────────────────
    for msg_idx, msg in enumerate(st.session_state.ai_chat_history):
        with st.chat_message(msg["role"],
                             avatar="🧑" if msg["role"] == "user" else "🤖"):
            st.markdown(msg["content"])
            if msg["role"] == "assistant" and msg.get("schedule_data"):
                _render_schedule_cards(msg["schedule_data"], _all_skills, msg_idx)

    if user_input:
        _answer_chat(user_input, diet_dict, total_hrs, streak, level, this_week,
                     today_mins, _all_skills)

    # ── Suggestion chips (shown only on empty history) ────────
    if not st.session_state.ai_chat_history:
        st.markdown(
            '<div style="opacity:0.6;font-size:0.84rem;margin-bottom:8px">'
            "💡 Try asking:</div>",
            unsafe_allow_html=True,
        )
        suggestions = [
            "What should I focus on this week?",
            "Create a weekly schedule for me",
            "How many hours until my next level?",
            "Why is my grammar weak and how do I fix it?",
        ]
        scols = st.columns(2)
        for i, s in enumerate(suggestions):
            scols[i % 2].button(s, key=f"suggest_{i}", width="stretch",
                                on_click=_queue_chat, args=(s,))

    st.chat_input(
        "Ask your coach anything… e.g. 'Make me a weekly study schedule'",
        key="ai_chat_input",
        on_submit=_queue_chat,
    )


def _answer_chat(user_input, diet_dict, total_hrs, streak, level, this_week, today_mins,
                 _all_skills):
    tracker_ctx = _build_tracker_context(
        diet_dict, total_hrs, streak, level, this_week,
        float(st.session_state.weekly_goal),
        today_mins, int(st.session_state.daily_goal_mins),
    )

    history_window = st.session_state.ai_chat_history[-9:-1]
    history_str = ""
    if history_window:
        history_str = "Previous conversation:\n" + "\n".join(
            f"{'User' if m['role'] == 'user' else 'Coach'}: {m['content']}"
            for m in history_window
        ) + "\n\n"

    # ── Route to schedule prompt or standard prompt ───────────
    is_sched_req = _is_schedule_request(user_input)

    # max_sessions_per_day is computed alongside the prompt so we can
    # enforce it after parsing — Gemini sometimes ignores the instruction.
    max_sessions_per_day = 1
    if is_sched_req:
        full_prompt, max_sessions_per_day = _build_schedule_ai_prompt(
            user_input, tracker_ctx, history_str, _all_skills
        )
    else:
        full_prompt = (
            "You are a helpful English learning coach. "
            "Answer concisely (≤150 words unless a study plan is requested). "
            "Be encouraging and specific.\n\n"
            f"{tracker_ctx}\n\n"
            f"{history_str}"
            f"User: {user_input}\n"
            "Coach:"
        )

    schedule_data = []
    with st.chat_message("assistant", avatar="🤖"):
        with st.spinner("Thinking…"):
            try:
                reply = _generate(st.session_state.gemini_key, full_prompt,
                                  json_mode=is_sched_req)
                if is_sched_req:
                    reply, raw_sessions = _parse_ai_schedule(reply)
                    # Gemini sometimes ignores the sessions-per-day limit
                    schedule_data = _enforce_sessions_per_day(
                        _normalise_sessions(raw_sessions, _all_skills),
                        max_sessions_per_day,
                    )
                    reply = reply or "Here is your suggested schedule."
            except Exception as e:
                reply         = f"⚠️ Error: {e}"
                schedule_data = []

        st.markdown(reply)
        if schedule_data:
            _render_schedule_cards(
                schedule_data,
                _all_skills,
                len(st.session_state.ai_chat_history),
            )

    st.session_state.ai_chat_history.append({
        "role":          "assistant",
        "content":       reply,
        "schedule_data": schedule_data,
    })

# ═══════════════════════════════════════════════════════════════
# MULTI-SKILL LOG DIALOG
# ═══════════════════════════════════════════════════════════════
def _new_log_row(skill: str) -> dict:
    # A stable id per row keeps each widget's value with its row after a delete
    return {"id": uuid.uuid4().hex[:8], "skill": skill, "minutes": 30}

# Callbacks instead of st.rerun(): st.rerun() inside a dialog closes the dialog
def _add_log_row(skill: str):
    st.session_state.log_rows.append(_new_log_row(skill))

def _remove_log_row(row_id: str):
    st.session_state.log_rows = [r for r in st.session_state.log_rows if r["id"] != row_id]

def _reset_log_rows(skill: str):
    st.session_state.log_rows = [_new_log_row(skill)]

@st.dialog("➕ Log New Study Session")
def log_session_dialog(available_skills):
    if not st.session_state.log_rows:
        _reset_log_rows(available_skills[0])

    d = st.date_input("Date", today_wib(), max_value=today_wib())
    n = st.text_input("Notes (applies to all skills logged)", placeholder="e.g. Focused on past tense")

    st.markdown("**Skills to log:**")

    hc1, hc2, hc3 = st.columns([3, 2, 1])
    hc1.caption("Skill")
    hc2.caption("Minutes")
    hc3.caption("")

    rows    = st.session_state.log_rows
    entries = []

    for row in rows:
        c1, c2, c3 = st.columns([3, 2, 1])
        skill_idx = (available_skills.index(row["skill"])
                     if row["skill"] in available_skills else 0)
        with c1:
            skill = st.selectbox(
                "Skill", available_skills,
                index=skill_idx,
                format_func=add_emoji,
                key=f"log_skill_{row['id']}",
                label_visibility="collapsed",
            )
        with c2:
            minutes = st.number_input(
                "Minutes", min_value=1, max_value=600,
                value=row["minutes"],
                key=f"log_mins_{row['id']}",
                label_visibility="collapsed",
            )
        with c3:
            if len(rows) > 1:
                st.button("🗑️", key=f"log_del_{row['id']}", help="Remove this row",
                          on_click=_remove_log_row, args=(row["id"],))
        entries.append((skill, int(minutes)))

    ba, br, bs = st.columns([1, 1, 2])

    with ba:
        st.button("➕ Add Skill", width="stretch",
                  on_click=_add_log_row, args=(available_skills[0],))

    with br:
        st.button("🔄 Reset", width="stretch",
                  on_click=_reset_log_rows, args=(available_skills[0],))

    with bs:
        if st.button("💾 Log & Sync", type="primary", width="stretch"):
            new_df = pd.DataFrame([
                {"Date": pd.Timestamp(d), "Skill": skill, "Time Spent": minutes, "Notes": n}
                for skill, minutes in entries
            ])

            with st.spinner("Saving to GitHub…"):
                error = append_to_log(new_df)

            if error is None:
                st.session_state.log_rows = None
                total_logged = sum(m for _, m in entries)
                summary = " · ".join(f"{add_emoji(sk)} {m}m" for sk, m in entries)
                st.toast(
                    f"✅ Logged {len(entries)} skill(s) · {total_logged} min total\n{summary}",
                    icon="📚",
                )
                st.rerun()
            else:
                st.error(f"⚠️ Entry NOT saved: {error}")

    if len(rows) > 1:
        total_preview = sum(m for _, m in entries)
        st.caption(f"📊 Total: **{total_preview} minutes** across {len(rows)} skills")

# ═══════════════════════════════════════════════════════════════
# STUDY SCHEDULE WIDGET
# ═══════════════════════════════════════════════════════════════
def _log_scheduled_sessions(items: list):
    """Button callback: log all of today's pending sessions in one GitHub commit."""
    today = pd.Timestamp(today_wib())
    rows  = pd.DataFrame([
        {
            "Date":       today,
            "Skill":      item.get("skill", "General"),
            "Time Spent": int(st.session_state.get(_override_key(item),
                                                   item.get("minutes", 30))),
            "Notes":      f"📅 Auto-logged: {item['id']}",
        }
        for item in items
    ])
    # skip_logged: a double click or a second device must not log a session twice
    error = append_to_log(rows, skip_logged=True)
    if error:
        st.toast(f"❌ Failed to save: {error}")
    else:
        st.toast(f"✅ {len(rows)} session(s) · {rows['Time Spent'].sum()} min done!", icon="📅")

def render_schedule_widget(all_skills: list):
    schedule = st.session_state.study_schedule
    if not schedule:
        return

    today     = today_wib()
    today_day = today.weekday()  # 0=Mon … 6=Sun
    today_items = [item for item in schedule if item.get("day") == today_day]
    if not today_items:
        return

    done_ids   = _get_schedule_done_from_data(today_items, today)
    done_count = len(done_ids)
    accent     = st.session_state.accent_color

    with st.expander(
        f"📅 Today's Schedule — {SCHEDULE_DAYS[today_day]}  "
        f"({done_count}/{len(today_items)} done)",
        expanded=True,
    ):
        for item in today_items:
            item_id    = item.get("id", "")
            is_done    = item_id in done_ids
            skill_name = item.get("skill", "General")
            plan_mins  = item.get("minutes", 30)
            item_label = item.get("name", "").strip() or add_emoji(skill_name)
            safe_label = html.escape(item_label)

            if is_done:
                st.markdown(
                    f"<div style='opacity:0.55;text-decoration:line-through;"
                    f"padding:8px 4px;'>✅ {safe_label} — {plan_mins} min</div>",
                    unsafe_allow_html=True,
                )
            else:
                col_label, col_mins = st.columns([5, 2])

                with col_label:
                    method_widget = item.get("method", "").strip()
                    method_line   = (
                        f"  \n<span style='font-size:0.72rem;opacity:0.65;font-style:italic'>"
                        f"📌 {html.escape(method_widget)}</span>"
                        if method_widget else ""
                    )
                    skill_line    = (
                        f"  \n<span style='font-size:0.78rem;opacity:0.6'>"
                        f"{html.escape(add_emoji(skill_name))}</span>"
                        if item.get("name") else ""
                    )
                    st.markdown(
                        f"**{safe_label}**{skill_line}{method_line}",
                        unsafe_allow_html=True,
                    )
                with col_mins:
                    st.number_input(
                        "min",
                        min_value=1,
                        max_value=600,
                        value=plan_mins,
                        key=_override_key(item),
                        label_visibility="collapsed",
                        help=f"Planned: {plan_mins} min — override for today only",
                    )

        # ── One button for every pending session ──────────────
        pending = [item for item in today_items if item.get("id") not in done_ids]
        if pending:
            st.button(
                f"✅ Mark All Done ({len(pending)})",
                key="sched_done_all",
                type="primary",
                width="stretch",
                on_click=_log_scheduled_sessions,
                args=(pending,),
            )

        # ── Progress bar ──────────────────────────────────────
        if today_items:
            prog = done_count / len(today_items)
            st.markdown(
                f"""<div style="margin-top:8px">
                <div style="font-size:0.78rem;opacity:0.7;margin-bottom:4px">
                    Schedule progress
                </div>
                <div style="background:rgba(255,255,255,0.12);border-radius:999px;
                            height:8px;overflow:hidden;">
                    <div style="width:{prog * 100:.0f}%;height:100%;
                                background:{accent};border-radius:999px;
                                transition:width 0.4s ease"></div>
                </div></div>""",
                unsafe_allow_html=True,
            )
            if done_count == len(today_items) and len(today_items) > 0:
                st.success("🎉 All done for today! Great work!")

# ═══════════════════════════════════════════════════════════════
# SIDEBAR
# ═══════════════════════════════════════════════════════════════
with st.sidebar:
    st.header("🔑 Connection")
    if using_secrets:
        # Never put secrets into input widgets: their value is sent to the browser
        st.success("Credentials loaded from secrets.")
        if not app_password():
            st.warning("No APP_PASSWORD in Secrets: anyone with the link can edit your data.")
    else:
        st.text_input("GitHub Token",   type="password", key="saved_token")
        st.text_input("Repo",                            key="saved_repo")
        st.text_input("Gemini API Key", type="password", key="gemini_key")

    if st.button("🔄 Refresh Application", width="stretch"):
        load_data_from_github.clear()
        load_config_from_github.clear()
        st.session_state.df = None      # forces a fresh load on the rerun
        st.session_state.loaded_source = None
        st.rerun()

    st.divider()

    st.selectbox("Theme", list(THEMES), key="theme_selector",
                 on_change=sync_config_to_github)
    st.session_state.accent_color = THEMES[st.session_state.theme_selector]

    st.toggle("☀️ Light Mode",        key="light_mode",      on_change=sync_config_to_github)
    st.slider("Weekly Goal (Hours)",  1, 40,  key="weekly_goal",      on_change=sync_config_to_github)
    st.slider("Daily Goal (Minutes)", 10, 300, key="daily_goal_mins", on_change=sync_config_to_github)
    st.checkbox("🧘 Zen Mode",         key="zen_mode")
    st.checkbox("🔄 Auto AI Coach",    key="ask_ai_auto",     on_change=sync_config_to_github)

    st.checkbox("🛠 Debug Timings", key="debug_perf")

# ═══════════════════════════════════════════════════════════════
# FRAGMENT: Metrics
# ═══════════════════════════════════════════════════════════════
@st.fragment
def render_metrics(total_hrs, level, xp, this_week, streak):
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Level",     f"Lvl {level}")
    m2.metric("Total",     f"{total_hrs:.1f}h")
    m3.metric("Streak",    f"{streak} Days")
    m4.metric("This Week", f"{this_week:.1f}/{st.session_state.weekly_goal}h")
    pct    = int(xp * 100)
    accent = st.session_state.accent_color
    st.markdown(f"""
    <style>:root{{--xp-target:{pct}%;}}</style>
    <div style="font-size:0.82rem;opacity:0.8;margin-top:8px">
        ✨ Progress to Level {level + 1} &nbsp;·&nbsp; {pct}%
    </div>
    <div class="xp-bar-outer">
        <div class="xp-bar-inner" style="width:{pct}%;background:{accent};"></div>
    </div>
    """, unsafe_allow_html=True)

# ═══════════════════════════════════════════════════════════════
# FRAGMENT: AI Coach (quick-tip panel, separate from chat)
# ═══════════════════════════════════════════════════════════════
@st.fragment
def render_ai_coach(diet_dict, all_skills, streak=0, level=1, this_week=0.0):
    skill_options = ["All Skills"] + all_skills
    if st.session_state.ai_target_skill not in skill_options:
        st.session_state.ai_target_skill = "All Skills"
    # Bound directly by key: deriving `index` from state made picks need two clicks
    st.selectbox(
        "🎯 Coach focus:", skill_options,
        format_func=lambda x: x if x == "All Skills" else add_emoji(x),
        key="ai_target_skill",
    )

    def _fire_ai(monthly_review=False):
        """Returns None on success, else the error message."""
        last_tip = (st.session_state.last_ai_response.get("tip", "")
                    if st.session_state.last_ai_response else "")
        resp = get_ai_recommendation(
            api_key=st.session_state.gemini_key, skill_totals=diet_dict,
            target_skill=st.session_state.ai_target_skill,
            streak=streak, level=level, last_tip=last_tip,
            weekly_goal=float(st.session_state.weekly_goal),
            this_week=this_week, monthly_review=monthly_review,
        )
        # Remember the attempt even if it failed, so Auto mode doesn't retry in a loop
        st.session_state.last_diet_hash = _diet_hash(diet_dict)
        if resp.get("error"):
            return resp["tip"]          # don't store errors or lock the monthly review
        st.session_state.last_ai_response = resp
        st.session_state.last_ai_rec      = resp.get("tip", "")
        entry = {
            "time":     now_wib().strftime("%Y-%m-%d %H:%M WIB"),
            "skill":    st.session_state.ai_target_skill,
            "tip":      resp.get("tip", ""),
            "exercise": resp.get("exercise", ""),
            "resource": resp.get("resource", ""),
            "monthly":  monthly_review,
        }
        st.session_state.ai_history = ([entry] + st.session_state.ai_history)[:5]
        if monthly_review:
            st.session_state.last_monthly_review = today_wib().isoformat()
            sync_config_to_github()
        return None

    def _run_ai(label, monthly_review=False):
        with st.status(label, expanded=False) as status:
            error = _fire_ai(monthly_review)
            status.update(label="❌ AI request failed" if error else "✅ Coach ready",
                          state="error" if error else "complete")
        if error:
            st.error(error)

    def _show_cooldown(wait_secs, reason):
        if wait_secs > 0:
            st.markdown(f'<div class="cooldown-label">⏳ {reason}</div>',
                        unsafe_allow_html=True)
            st.progress(
                max(0.0, min(1.0, 1.0 - (wait_secs / AI_MIN_INTERVAL))),
                text=f"Cooling down — {wait_secs:.0f}s",
            )
        else:
            st.caption(f"⏳ {reason}")

    # Buttons stay available in Auto mode too (it used to hide Monthly Review)
    col_ask, col_monthly = st.columns([2, 1])
    with col_ask:
        ask_clicked = st.button("💬 Ask Coach", width="stretch")
    with col_monthly:
        _last_mr = st.session_state.get("last_monthly_review", "")
        try:
            _can_review = (today_wib() - date.fromisoformat(_last_mr)).days >= 30
        except ValueError:
            _can_review = True
        monthly_clicked = st.button(
            "📅 Monthly Review" if _can_review else "✅ Done this month",
            width="stretch",
            disabled=not _can_review,
        )

    if ask_clicked or monthly_clicked:
        allowed, reason, wait_secs = _check_ai_rate_limit()
        if allowed:
            _run_ai("📅 Preparing monthly review..." if monthly_clicked else "🤖 Thinking...",
                    monthly_review=monthly_clicked)
        else:
            st.toast(f"⏳ {reason}", icon="🚦")
            _show_cooldown(wait_secs, reason)
    elif st.session_state.ask_ai_auto and st.session_state.gemini_key:
        if _diet_hash(diet_dict) != st.session_state.last_diet_hash:
            allowed, reason, wait_secs = _check_ai_rate_limit()
            if allowed:
                _run_ai("🤖 Coach is thinking...")
            else:
                _show_cooldown(wait_secs, reason)

    accent = st.session_state.accent_color
    resp   = st.session_state.last_ai_response
    if resp:
        def _safe(key):
            return html.escape(resp.get(key, "")).replace("\n", "<br>")
        tip        = _safe("tip")
        exercise   = _safe("exercise")
        resource   = _safe("resource")
        is_monthly = (st.session_state.ai_history[0].get("monthly", False)
                      if st.session_state.ai_history else False)
        with st.expander(
            "📅 Monthly Review" if is_monthly else "💡 Coach's Insight",
            expanded=True,
        ):
            if tip:
                st.markdown(
                    f'<div class="ai-card" style="--accent-col:{accent}">'
                    f"💡 <strong>Tip</strong><br>{tip}</div>",
                    unsafe_allow_html=True,
                )
            if exercise:
                st.markdown(
                    f'<div class="ai-card" style="--accent-col:{accent}">'
                    f"🏋️ <strong>Exercise</strong><br>{exercise}</div>",
                    unsafe_allow_html=True,
                )
            if resource:
                st.markdown(
                    f'<div class="ai-card" style="--accent-col:{accent}">'
                    f"🔗 <strong>Resource</strong><br>{resource}</div>",
                    unsafe_allow_html=True,
                )
            if st.session_state.last_ai_time:
                st.caption(f"🕐 {st.session_state.last_ai_time.strftime('%H:%M:%S')}")
    elif st.session_state.last_ai_rec:
        with st.expander("💡 Coach's Insight", expanded=True):
            st.write(st.session_state.last_ai_rec)

    if st.session_state.ai_history:
        with st.expander(
            f"📜 Coaching History ({len(st.session_state.ai_history)} tip(s))",
            expanded=False,
        ):
            for entry in st.session_state.ai_history:
                badge = " 📅 Monthly" if entry.get("monthly") else ""
                st.markdown(f"**{entry['time']}** · *{entry.get('skill', '?')}*{badge}")
                if entry.get("tip"):      st.write(f"💡 {entry['tip']}")
                if entry.get("exercise"): st.write(f"🏋️ {entry['exercise']}")
                if entry.get("resource"): st.write(f"🔗 {entry['resource']}")
                st.divider()

# ═══════════════════════════════════════════════════════════════
# FRAGMENT: Dashboard Tab
# ═══════════════════════════════════════════════════════════════
@st.fragment
def render_tab_dashboard(df, diet, accent_color, today_mins, daily_goal_mins):
    mobile = st.session_state.get("mobile_mode", False)
    today  = today_wib()
    font   = chart_font_color()
    area   = build_area_chart(df, accent_color, "Study Mountain", font, today)
    pie    = build_pie_chart(tuple(diet.index), tuple(diet.values), font)
    heat   = build_heatmap(df, accent_color, font, today)
    ring   = build_daily_ring(today_mins, daily_goal_mins, accent_color, font)
    bars   = build_skill_bars(diet, accent_color, font)
    if mobile:
        for fig in (area, pie, heat, ring, bars):
            st.plotly_chart(fig, width="stretch")
    else:
        c1, c2 = st.columns([2, 1])
        c1.plotly_chart(area, width="stretch")
        c2.plotly_chart(pie, width="stretch")
        c3, c4 = st.columns([3, 1])
        c3.plotly_chart(heat, width="stretch")
        c4.plotly_chart(ring, width="stretch")
        st.plotly_chart(bars, width="stretch")

# ═══════════════════════════════════════════════════════════════
# FRAGMENT: History Tab
# ═══════════════════════════════════════════════════════════════
@st.fragment
def render_tab_history(all_skills: list):
    current_df = st.session_state.df

    st.info("💡 Edit or delete rows, then press **💾 Save Changes** to sync to GitHub.")

    st.download_button(
        label="⬇️ Export CSV", data=_log_to_csv(current_df).encode("utf-8"),
        file_name=f"english_pro_{today_wib().strftime('%Y%m%d')}.csv",
        mime="text/csv",
    )

    edited_df = st.data_editor(
        current_df,
        column_config={
            "Date":  st.column_config.DateColumn(default=today_wib()),
            "Skill": st.column_config.SelectboxColumn(options=all_skills),
        },
        width="stretch",
        hide_index=True,
        num_rows="dynamic",
        # A new key after every save/log, so old edits aren't re-applied to new rows
        key=f"history_editor_{st.session_state.editor_version}",
    )

    if st.button("💾 Save Changes to GitHub", type="primary", width="stretch"):
        edited = edited_df.copy()
        edited["Date"] = pd.to_datetime(edited["Date"], errors="coerce")
        minutes = pd.to_numeric(edited["Time Spent"], errors="coerce").fillna(0)
        blank   = edited["Date"].isna() & edited["Skill"].isna() & (minutes == 0)
        edited, minutes = edited[~blank], minutes[~blank]

        if edited["Date"].isna().any():
            st.error("Some rows have no date. Fill them in (nothing was saved).")
            return

        edited = edited.assign(**{
            "Time Spent": minutes.round().astype(int),
            "Skill":      edited["Skill"].fillna("General"),
            "Notes":      edited["Notes"].fillna(""),
        }).sort_values("Date", ascending=False).reset_index(drop=True)

        with st.spinner("Saving…"):
            error = replace_log(edited)
        if error is None:
            st.toast("✅ Changes saved to GitHub!", icon="💾")
            st.rerun()
        else:
            st.error(f"❌ Save failed: {error}")

# ═══════════════════════════════════════════════════════════════
# FRAGMENT: Trophies Tab
# ═══════════════════════════════════════════════════════════════
def _save_reward():
    st.session_state.milestone_reward = st.session_state.reward_input
    sync_config_to_github()

def _claim_reward():
    st.session_state.milestone_claimed_date = today_wib().isoformat()
    st.session_state["_celebrate"] = True
    sync_config_to_github()     # so the claim survives a page reload

@st.fragment
def render_tab_trophies(total_hrs, streak, unique_skills, level, accent_color):
    if level >= 2:
        st.success(
            f"🚀 You are **Level {level}**! "
            f"Next level unlocks at **{level * 50:.0f} hours** total."
        )

    st.subheader("🎁 Today's Milestone Reward")
    if "reward_input" not in st.session_state:
        st.session_state.reward_input = st.session_state.milestone_reward
    st.text_input(
        "Your personal reward",
        key="reward_input",
        placeholder="e.g. Treat myself to coffee",
        on_change=_save_reward,
    )

    today_iso = today_wib().isoformat()
    if st.session_state.milestone_claimed_date != today_iso:
        st.button(f"🎉 Claim: {st.session_state.milestone_reward}",
                  width="stretch", on_click=_claim_reward)
    else:
        st.success("✅ Reward claimed for today — see you tomorrow!")
    if st.session_state.pop("_celebrate", False):
        st.balloons()

    st.divider()
    st.subheader("🏅 Achievements")
    unlocked   = evaluate_achievements(total_hrs, streak, unique_skills)
    n_unlocked = len(unlocked)
    st.caption(f"{n_unlocked} / {len(ACHIEVEMENTS)} unlocked")

    cols = st.columns(5)
    for i, ach in enumerate(ACHIEVEMENTS):
        is_unlocked = ach["id"] in unlocked
        lock_cls    = "" if is_unlocked else "badge-locked"
        status_html = (
            f'<div style="font-size:0.65rem;color:{accent_color};margin-top:4px">✅ Unlocked</div>'
            if is_unlocked else
            '<div style="font-size:0.65rem;opacity:0.5;margin-top:4px">🔒 Locked</div>'
        )
        with cols[i % 5]:
            st.markdown(
                f"""<div class="badge-card {lock_cls}">
                    <div style="font-size:2rem">{ach["emoji"]}</div>
                    <div style="font-size:0.75rem;font-weight:bold;margin-top:4px">{ach["title"]}</div>
                    <div style="font-size:0.65rem;opacity:0.8">{ach["desc"]}</div>
                    {status_html}
                </div>""",
                unsafe_allow_html=True,
            )

# ═══════════════════════════════════════════════════════════════
# FRAGMENT: Settings Tab
# ═══════════════════════════════════════════════════════════════
@st.fragment
def render_tab_settings(all_skills: list):
    st.subheader("📱 Layout")
    st.toggle(
        "📱 Mobile-Friendly Layout (single column)",
        key="mobile_mode", on_change=sync_config_to_github,
    )

    st.divider()

    st.subheader("⚙️ Custom Skills Manager")
    st.caption("Add skills beyond the default six. Saved to your GitHub config.json.")

    custom = list(st.session_state.custom_skills or [])
    col_input, col_btn = st.columns([3, 1])
    with col_input:
        new_skill = st.text_input(
            "New skill name", placeholder="e.g. Pronunciation",
            label_visibility="collapsed",
        )
    with col_btn:
        add_clicked = st.button("➕ Add", width="stretch")

    if add_clicked:
        stripped = new_skill.strip()
        if not stripped:
            st.warning("Enter a skill name first.")
        elif stripped.lower() in (sk.lower() for sk in all_skills):
            st.warning(f"'{stripped}' already exists.")
        else:
            custom.append(stripped)
            st.session_state.custom_skills = custom
            sync_config_to_github()
            st.toast(f"Added: {stripped}")
            st.rerun()

    if custom:
        st.markdown("**Your custom skills:**")
        for skill in list(custom):
            sc1, sc2 = st.columns([5, 1])
            sc1.write(f"• {skill}")
            if sc2.button("🗑️", key=f"del_{skill}", help=f"Remove {skill}"):
                custom.remove(skill)
                st.session_state.custom_skills = custom
                sync_config_to_github()
                st.rerun()
    else:
        st.info("No custom skills added yet.")

    st.divider()
    st.subheader("🗃️ Default Skills")
    st.caption(
        "Always available: 🎧 Listening, 🗣️ Speaking, 📖 Reading, "
        "✍️ Writing, 📝 Grammar, 💬 Vocabulary."
    )

    st.divider()
    st.subheader("📅 Study Schedule")
    st.caption(
        "Create your weekly study schedule. Today's sessions appear on the dashboard, "
        "with one button to log them all. You can also ask the AI in the Chat tab to "
        "generate a schedule and add sessions directly from there!"
    )

    schedule  = list(st.session_state.study_schedule)
    accent    = st.session_state.accent_color
    today_day = today_wib().weekday()

    st.markdown("**➕ Add new session:**")
    na, nb, nc, nd, ne = st.columns([2, 2, 2, 1, 1])
    with na:
        new_sched_name = st.text_input(
            "Session name",
            placeholder="e.g. Morning Practice",
            key="sched_new_name",
            label_visibility="collapsed",
        )
    with nb:
        new_day = st.selectbox(
            "Day", SCHEDULE_DAYS,
            key="sched_new_day",
            label_visibility="collapsed",
        )
    with nc:
        new_sched_skill = st.selectbox(
            "Skill", all_skills,
            key="sched_new_skill",
            format_func=add_emoji,
            label_visibility="collapsed",
        )
    with nd:
        new_sched_mins = st.number_input(
            "Min", min_value=MIN_PLAN, max_value=MAX_PLAN, value=30,
            key="sched_new_mins",
            label_visibility="collapsed",
        )
    with ne:
        if st.button("➕ Add", width="stretch", key="sched_add_btn"):
            new_item = {
                "id":      str(uuid.uuid4())[:8],
                "name":    new_sched_name.strip(),
                "day":     SCHEDULE_DAYS.index(new_day),
                "skill":   new_sched_skill,
                "minutes": int(new_sched_mins),
            }
            schedule.append(new_item)
            st.session_state.study_schedule = schedule
            sync_config_to_github()
            display = new_sched_name.strip() or add_emoji(new_sched_skill)
            st.toast(f"✅ Added: {display} on {new_day}", icon="📅")
            st.rerun()

    st.markdown("---")

    if schedule:
        st.markdown("**Your weekly schedule:**")

        for day_idx, day_name in enumerate(SCHEDULE_DAYS):
            day_items = [item for item in schedule if item.get("day") == day_idx]
            if not day_items:
                continue

            today_badge = " 📍 *Today*" if day_idx == today_day else ""
            day_total   = sum(i.get("minutes", 0) for i in day_items)

            st.markdown(
                f"**{day_name}**{today_badge} "
                f"<span style='font-size:0.8rem;opacity:0.6'>"
                f"— {len(day_items)} session(s) · {day_total} min total</span>",
                unsafe_allow_html=True,
            )

            for item in day_items:
                item_name = item.get("name", "").strip()
                display   = item_name or add_emoji(item["skill"])
                sub_label = f"{add_emoji(item['skill'])} · {item['minutes']} min"

                ic1, ic2, ic3 = st.columns([6, 1, 1])
                with ic1:
                    st.markdown(
                        f"**{html.escape(display)}**  \n"
                        f"<span style='font-size:0.78rem;opacity:0.65'>{html.escape(sub_label)}</span>",
                        unsafe_allow_html=True,
                    )
                with ic2:
                    if st.button("✏️", key=f"edit_sched_{item['id']}",
                                 help="Edit this session"):
                        edit_schedule_dialog(item["id"], all_skills)
                with ic3:
                    if st.button("🗑️", key=f"del_sched_{item['id']}",
                                 help="Delete this session"):
                        schedule = [s for s in schedule if s.get("id") != item.get("id")]
                        st.session_state.study_schedule = schedule
                        sync_config_to_github()
                        st.rerun()

            with st.expander(f"📋 Copy all {day_name} sessions to another day…",
                             expanded=False):
                copy_targets = [d for d in SCHEDULE_DAYS if d != day_name]
                cc1, cc2 = st.columns([3, 1])
                with cc1:
                    copy_target = st.selectbox(
                        "Copy to", copy_targets,
                        key=f"copy_target_{day_idx}",
                        label_visibility="collapsed",
                    )
                with cc2:
                    if st.button(
                        f"📋 Copy → {copy_target[:3]}",
                        key=f"copy_day_{day_idx}",
                        width="stretch",
                    ):
                        target_idx     = SCHEDULE_DAYS.index(copy_target)
                        already_exists = [
                            (s["skill"], s.get("minutes"), s.get("name", ""))
                            for s in schedule if s.get("day") == target_idx
                        ]
                        copied_count = 0
                        for src_item in day_items:
                            duplicate = any(
                                e[0] == src_item["skill"]
                                and e[1] == src_item.get("minutes")
                                and e[2] == src_item.get("name", "")
                                for e in already_exists
                            )
                            if duplicate:
                                continue
                            new_copy = {
                                "id":      str(uuid.uuid4())[:8],
                                "name":    src_item.get("name", ""),
                                "day":     target_idx,
                                "skill":   src_item["skill"],
                                "minutes": src_item["minutes"],
                                "method":  src_item.get("method", ""),
                            }
                            schedule.append(new_copy)
                            already_exists.append((
                                new_copy["skill"],
                                new_copy["minutes"],
                                new_copy.get("name", ""),
                            ))
                            copied_count += 1

                        if copied_count > 0:
                            st.session_state.study_schedule = schedule
                            sync_config_to_github()
                            st.toast(
                                f"✅ {copied_count} session(s) copied to {copy_target}",
                                icon="📋",
                            )
                            st.rerun()
                        else:
                            st.info("All sessions already exist on that day — nothing copied.")

            st.markdown("")

    else:
        st.info("No schedule yet. Add your first session above ↑")

    if schedule:
        st.markdown("**Week at a glance:**")
        week_data = []
        for day_idx, day_name in enumerate(SCHEDULE_DAYS):
            day_items = [item for item in schedule if item.get("day") == day_idx]
            total_min = sum(item.get("minutes", 0) for item in day_items)
            skills    = [add_emoji(item["skill"]) for item in day_items]
            week_data.append({
                "Day":      day_name[:3],
                "Sessions": len(day_items),
                "Minutes":  total_min,
                "Skills":   ", ".join(skills) if skills else "—",
            })
        st.dataframe(
            pd.DataFrame(week_data),
            width="stretch",
            hide_index=True,
        )

# ═══════════════════════════════════════════════════════════════
# ONBOARDING
# ═══════════════════════════════════════════════════════════════
def render_onboarding():
    st.title("🇬🇧 English Pro Elite")
    if st.session_state.load_error:
        st.error(f"Couldn't load your data from GitHub: {st.session_state.load_error}")
    st.markdown("### Welcome! Complete 2 quick steps to get started.")
    has_token = bool(st.session_state.saved_token)
    has_repo  = bool(st.session_state.saved_repo)
    has_key   = bool(st.session_state.gemini_key)
    steps = [
        ("1️⃣ GitHub Token", has_token, "Paste your Personal Access Token in the <b>Connection</b> panel in the sidebar."),
        ("2️⃣ Repository",   has_repo,  "Enter your repo name (e.g. <code>username/english-tracker</code>)."),
        ("3️⃣ Gemini API Key (optional)", has_key, "Add your key to unlock the AI coach."),
    ]
    completed = int(has_token) + int(has_repo)
    cards = "".join(
        f'<div class="onboarding-step">{"✅" if done else "⏳"} <strong>{label}</strong><br>'
        f'<span style="font-size:0.88rem;opacity:0.8">{hint}</span></div>'
        for label, done, hint in steps
    )
    # One block: separate st.markdown calls can't wrap each other in a <div>
    st.markdown(f'<div class="onboarding-card">{cards}</div>', unsafe_allow_html=True)
    st.progress(completed / 2, text=f"Setup: {completed}/2 required steps")
    if completed < 2:
        st.info(f"👈 Complete **{2 - completed} more step(s)** in the sidebar to continue.")
    else:
        st.info("Check the token and repo name, then click **🔄 Refresh Application**.")

# ═══════════════════════════════════════════════════════════════
# MAIN UI
# ═══════════════════════════════════════════════════════════════
if st.session_state.df is not None:
    t_main = time.perf_counter()
    df     = st.session_state.df

    if not st.session_state.config_loaded:
        st.warning(f"Settings couldn't be loaded, so changes to them won't be saved "
                   f"({st.session_state.load_error}). Click 🔄 Refresh Application.")

    total_hrs, level, xp, streak = get_dashboard_stats(df)
    all_skills, diet, this_week  = compute_derived(df)
    # The AI coach looks at current skills over the last 30 days (0 min included)
    skill_totals = recent_skill_totals(df)
    coach_skills = list(skill_totals)

    unique_skills    = int(df["Skill"].nunique())
    current_unlocked = evaluate_achievements(total_hrs, streak, unique_skills)
    prev             = st.session_state.prev_achievements   # None on first load
    newly_unlocked   = current_unlocked - set(prev) if prev is not None else set()
    if newly_unlocked:
        for _ach_id in newly_unlocked:
            _ach = next((a for a in ACHIEVEMENTS if a["id"] == _ach_id), None)
            if _ach:
                st.balloons()
                st.toast(f"{_ach['emoji']} Achievement Unlocked: **{_ach['title']}**!", icon="🏅")
    st.session_state.prev_achievements = list(current_unlocked)

    if level > st.session_state.prev_level > 0:
        st.balloons()
        st.toast(f"🚀 Level Up! You've reached **Level {level}**!", icon="🎉")
    if st.session_state.prev_level == 0 or level > st.session_state.prev_level:
        st.session_state.prev_level = level

    today_ts   = _naive_ts(today_wib())
    dates_norm = _naive_dates(df["Date"])
    today_mins = float(df.loc[dates_norm.dt.normalize() == today_ts, "Time Spent"].sum())

    c_title, c_btn = st.columns([3, 1])
    with c_title:
        st.title("🇬🇧 English Pro Elite")
    with c_btn:
        if st.button("➕ Log Time", type="primary", width="stretch"):
            _reset_log_rows(all_skills[0])
            log_session_dialog(all_skills)

    render_metrics(total_hrs, level, xp, this_week, streak)
    render_schedule_widget(all_skills)
    render_ai_coach(skill_totals, coach_skills, streak=streak, level=level, this_week=this_week)

    if st.session_state.zen_mode:
        st.markdown(
            "<style>[data-testid='stSidebar']{display:none;} header{display:none;}</style>",
            unsafe_allow_html=True,
        )
        # A callback runs before the Zen checkbox is drawn, so its state can be changed
        st.button("❌ Exit Zen",
                  on_click=lambda: st.session_state.update(zen_mode=False))
        st.plotly_chart(
            build_area_chart(df, st.session_state.accent_color, "Learning Curve",
                             chart_font_color(), today_wib()),
            width="stretch",
        )
    else:
        tab_dash, tab_history, tab_trophy, tab_settings, tab_chat = st.tabs([
            "📈 Dashboard", "📝 History", "🏆 Trophies", "⚙️ Settings", "💬 Chat",
        ])
        with tab_dash:
            render_tab_dashboard(
                df, diet, st.session_state.accent_color,
                today_mins, st.session_state.daily_goal_mins,
            )
        with tab_history:
            render_tab_history(all_skills)
        with tab_trophy:
            render_tab_trophies(
                total_hrs, streak, unique_skills,
                level, st.session_state.accent_color,
            )
        with tab_settings:
            render_tab_settings(all_skills)
        with tab_chat:
            render_ai_chat(
                diet_dict=skill_totals,
                total_hrs=total_hrs,
                streak=streak,
                level=level,
                this_week=this_week,
                today_mins=today_mins,
                all_skills=coach_skills,
            )

    perf_log("full_main_render", t_main)

else:
    render_onboarding()
