import html
import json
import os
import re
import time
from typing import Any
from urllib.parse import urlencode

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ======================================= #
# ======= Config & Environment ========== #
# ======================================= #
PROJECT_ID = os.environ.get("SUPABASE_PROJECT_ID", "lrpvtihqsrbigwzbrrcg").strip()
SUPABASE_API_KEY = os.environ["SUPABASE_API_KEY"].strip()
SUPABASE_REST_URL = f"https://{PROJECT_ID}.supabase.co/rest/v1"

TMDB_API_KEY = os.environ["TMDB_API_KEY"].strip()
TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/"

START_PAGE = max(1, int(os.environ.get("START_PAGE", "1")))
MAX_PAGES = max(1, int(os.environ.get("MAX_PAGES", "25")))
REQUEST_DELAY = max(0.0, float(os.environ.get("REQUEST_DELAY", "0.05")))

ARABIC_DIGIT_MAP = str.maketrans({
    "٠": "0",
    "١": "1",
    "٢": "2",
    "٣": "3",
    "٤": "4",
    "٥": "5",
    "٦": "6",
    "٧": "7",
    "٨": "8",
    "٩": "9",
})

ARABIC_SEASONS: dict[str, int] = {
    "الاول": 1,
    "الأول": 1,
    "الاولى": 1,
    "الأولى": 1,
    "الاولي": 1,
    "الثاني": 2,
    "الثانية": 2,
    "الثانى": 2,
    "الثالث": 3,
    "الثالثة": 3,
    "الرابع": 4,
    "الرابعة": 4,
    "الخامس": 5,
    "الخامسة": 5,
    "السادس": 6,
    "السادسة": 6,
    "السابع": 7,
    "السابعة": 7,
    "الثامن": 8,
    "الثامنة": 8,
    "التاسع": 9,
    "التاسعة": 9,
    "العاشر": 10,
    "العاشرة": 10,
}

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HTTP_HEADERS)
    retry = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "POST"),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


SESSION = build_session()
TMDB_CACHE: dict[tuple[str, str, str | None, int | None], dict[str, Any] | None] = {}


# ======================================= #
# ========== Parsing Functions ========== #
# ======================================= #

def to_western_digits(value: str) -> str:
    return value.translate(ARABIC_DIGIT_MAP)


def strip_tags(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"<[^>]+>", "", value)


def remove_white_spaces(text: str | None) -> str:
    if not text:
        return ""
    no_breaks = text.replace("\r", " ").replace("\n", " ")
    return re.sub(r"[^\S\r\n]+", " ", no_breaks).strip()


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    decoded = html.unescape(value).strip()
    return decoded if decoded != "" else None


def clean_search_title(raw_title: str | None) -> str:
    if not raw_title:
        return ""
    text = html.unescape(raw_title)
    text = re.sub(r"<[^>]+>", " ", text)
    noise_words = [
        "مترجم اون لاين - توب سينما",
        "توب سينما",
        "مترجم اون لاين",
        "مترجم",
        "مدبلج",
        "فيلم",
        "مسلسل",
        "انمي",
        "أنمي",
        "الحلقة",
        "حلقة",
        "الموسم",
        "موسم",
    ]
    for word in noise_words:
        text = text.replace(word, " ")
    text = re.sub(r"\b(?:19|20)\d{2}\b", " ", text)
    text = re.sub(r"[|\-–—:/\\()\[\]]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    digits = re.sub(r"[^\d-]", "", str(value))
    if digits and digits != "-":
        try:
            return int(digits)
        except ValueError:
            return None
    return None


def clean_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def clean_date(value: Any) -> str | None:
    s = clean_text(str(value)) if value is not None else None
    if not s:
        return None
    return s if re.match(r"^\d{4}-\d{2}-\d{2}$", s) else None


def normalize_key_part(value: Any) -> str:
    if value is None:
        return ""
    s = re.sub(r"\s+", " ", str(value).strip())
    return s.lower()


def extract_year(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(r"\b(19\d{2}|20\d{2})\b", text)
    return match.group(1) if match else None


def series_title(text: str) -> dict[str, Any]:
    working_text = text

    season = 1
    season_match = re.search(r"(?:الموسم|موسم)\s+(?:رقم\s+)?([0-9٠-٩]+|[^\s]+)", working_text)
    if season_match:
        raw_season = season_match.group(1).strip()
        normalized_digits = to_western_digits(raw_season)
        if normalized_digits.isdigit():
            season = int(normalized_digits)
        elif raw_season in ARABIC_SEASONS:
            season = ARABIC_SEASONS[raw_season]
        working_text = re.sub(r"(?:الموسم|موسم)\s+(?:رقم\s+)?(?:[0-9٠-٩]+|[^\s]+)", " ", working_text)

    if season == 1:
        en_season_match = re.search(r"\b([0-9٠-٩]+)\s+seas(?:on|opn)\b", working_text, re.IGNORECASE)
        if en_season_match:
            normalized_en = to_western_digits(en_season_match.group(1))
            if normalized_en.isdigit():
                season = int(normalized_en)
            working_text = re.sub(r"\b[0-9٠-٩]+\s+seas(?:on|opn)\b", " ", working_text, flags=re.IGNORECASE)

    episode = 1
    ep_match = re.search(r"(?:الحلقة|حلقة)\s+(?:رقم\s+)?([0-9٠-٩]+)", working_text)
    if ep_match:
        normalized_ep = to_western_digits(ep_match.group(1))
        if normalized_ep.isdigit():
            episode = int(normalized_ep)
        working_text = re.sub(r"(?:الحلقة|حلقة)\s+(?:رقم\s+)?[0-9٠-٩]+", " ", working_text)

    is_last = 1 if re.search(r"(?:^|\s)(?:و?ال[اأ]خيرة)(?:\s|$)", text) else 0

    en_matches = re.findall(r"[A-Za-z]+(?:[\s:\-',.]+[A-Za-z]+)*", working_text)
    english_title = re.sub(r"\s+", " ", " ".join(en_matches)).strip() if en_matches else ""

    return {
        "title": english_title,
        "season": season,
        "episode": episode,
        "is_last": is_last,
    }


def fetch_url(url: str, timeout: int = 15) -> str | None:
    if not url or not re.match(r"^https?://", url.strip(), re.IGNORECASE):
        return None
    try:
        resp = SESSION.get(url.strip(), timeout=timeout, allow_redirects=True)
        if resp.status_code < 200 or resp.status_code >= 400 or not resp.text.strip():
            return None
        return resp.text
    except requests.RequestException:
        return None


def extract_between(haystack: str, start_marker: str, end_marker: str) -> str | None:
    if not haystack or start_marker not in haystack:
        return None
    after_start = haystack.split(start_marker, 1)[1]
    if end_marker not in after_start:
        return None
    return after_start.split(end_marker, 1)[0]


def extract_download_links(base_link: str) -> dict[str, str | None]:
    dl_html = fetch_url(base_link.rstrip("/") + "/download/")
    if not dl_html:
        return {"d720": None, "d480": None, "d240": None}

    section = extract_between(dl_html, '<h2 class="download-title">سيرفرات التحميل</h2>', "</i>")
    if not section:
        return {"d720": None, "d480": None, "d240": None}

    href = extract_between(section, 'href="', '"')
    if not href:
        return {"d720": None, "d480": None, "d240": None}

    download = href.replace(".html", "").strip()
    if not download:
        return {"d720": None, "d480": None, "d240": None}

    return {
        "d720": f"{download}_h",
        "d480": f"{download}_n",
        "d240": f"{download}_l",
    }


# ======================================= #
# =========== TMDB Functions ============ #
# ======================================= #

def tmdb_media_request(url: str) -> dict[str, Any] | None:
    try:
        resp = SESSION.get(url, timeout=12)
        if resp.status_code != 200:
            log(f"[TMDB HTTP {resp.status_code}] {url} => {resp.text[:200]}")
            return None
        data = json.loads(resp.text)
        return data if isinstance(data, dict) else None
    except Exception as exc:
        log(f"[TMDB ERROR] {url} => {exc}")
        return None


def extract_media_logo(
    details: dict[str, Any],
    image_base: str = TMDB_IMAGE_BASE,
    preferred_lang: str = "en",
) -> dict[str, Any] | None:
    logos = details.get("images", {}).get("logos") or []
    if not logos:
        return None

    sorted_logos = sorted(
        logos,
        key=lambda x: (x.get("vote_average") or 0, x.get("width") or 0),
        reverse=True,
    )

    chosen = None
    for logo in sorted_logos:
        if logo.get("iso_639_1") == preferred_lang and logo.get("file_path"):
            chosen = logo
            break

    if not chosen and preferred_lang != "en":
        for logo in sorted_logos:
            if logo.get("iso_639_1") == "en" and logo.get("file_path"):
                chosen = logo
                break

    if not chosen:
        for logo in sorted_logos:
            if logo.get("file_path"):
                chosen = logo
                break

    if not chosen:
        return None

    path: str = chosen["file_path"]
    w500_url = f"{image_base}original{path}" if path.endswith(".svg") else f"{image_base}w500{path}"

    return {
        "lang": chosen.get("iso_639_1"),
        "width": chosen.get("width"),
        "height": chosen.get("height"),
        "w500": w500_url,
        "original": f"{image_base}original{path}",
    }


def extract_media_trailer(videos: list[dict[str, Any]]) -> str | None:
    for video in videos:
        if (
            video.get("site") == "YouTube"
            and video.get("type") == "Trailer"
            and video.get("key")
        ):
            return f"https://www.youtube.com/watch?v={video['key']}"
    return None


def get_tv_season_data(
    series_id: int,
    season_number: int,
    image_base: str = TMDB_IMAGE_BASE,
    api_key: str = TMDB_API_KEY,
) -> dict[str, Any] | None:
    query = urlencode({
        "api_key": api_key,
        "language": "en-US",
    })
    season_url = f"{TMDB_BASE_URL}/tv/{series_id}/season/{season_number}?{query}"
    season_raw = tmdb_media_request(season_url)
    if not season_raw:
        return None

    episodes = [
        {
            "id": ep.get("id"),
            "episode_number": ep.get("episode_number"),
            "season_number": ep.get("season_number"),
            "name": ep.get("name"),
            "overview": ep.get("overview"),
            "air_date": ep.get("air_date"),
            "runtime": ep.get("runtime"),
            "still": f"{image_base}w500{ep['still_path']}" if ep.get("still_path") else None,
        }
        for ep in (season_raw.get("episodes") or [])
    ]

    return {
        "id": season_raw.get("id"),
        "season_number": season_raw.get("season_number", season_number),
        "name": season_raw.get("name"),
        "overview": season_raw.get("overview"),
        "air_date": season_raw.get("air_date"),
        "episode_count": len(episodes),
        "poster": f"{image_base}w500{season_raw['poster_path']}" if season_raw.get("poster_path") else None,
        "episodes": episodes,
        "raw": season_raw,
    }


def get_media_full_data(
    title: str,
    media_type: str = "tv",
    year: str | None = None,
    season_number: int | None = None,
    api_key: str = TMDB_API_KEY,
) -> dict[str, Any] | None:
    m_type = media_type.strip().lower()
    if m_type not in ("movie", "tv"):
        return None

    clean_q = clean_search_title(title)
    if not clean_q:
        return None

    cache_key = (m_type, normalize_key_part(clean_q), year, season_number if m_type == "tv" else None)
    if cache_key in TMDB_CACHE:
        return TMDB_CACHE[cache_key]

    is_tv = m_type == "tv"
    search_path = "/search/tv" if is_tv else "/search/movie"
    details_path = "/tv/" if is_tv else "/movie/"

    def _search(include_year: bool) -> dict[str, Any] | None:
        params: dict[str, Any] = {
            "api_key": api_key,
            "query": clean_q,
            "include_adult": "false",
        }
        if include_year and year:
            if is_tv:
                params["first_air_date_year"] = year
            else:
                params["primary_release_year"] = year
        return tmdb_media_request(f"{TMDB_BASE_URL}{search_path}?{urlencode(params)}")

    search_result = _search(include_year=bool(year))
    if (not search_result or not search_result.get("results")) and year:
        search_result = _search(include_year=False)

    if not search_result or not search_result.get("results"):
        TMDB_CACHE[cache_key] = None
        return None

    media_id = int(search_result["results"][0]["id"])

    details_params = {
        "api_key": api_key,
        "language": "en-US",
        "append_to_response": "translations,credits,videos,images,external_ids",
    }
    details_url = f"{TMDB_BASE_URL}{details_path}{media_id}?{urlencode(details_params)}"
    details = tmdb_media_request(details_url)
    if not details:
        TMDB_CACHE[cache_key] = None
        return None

    ar_translation: dict[str, Any] = {}
    en_translation: dict[str, Any] = {}
    for item in (details.get("translations", {}).get("translations") or []):
        lang_code = item.get("iso_639_1")
        if lang_code == "ar":
            ar_translation = item.get("data") or {}
        elif lang_code == "en":
            en_translation = item.get("data") or {}

    logo_en = extract_media_logo(details, TMDB_IMAGE_BASE, "en")
    logo_ar = extract_media_logo(details, TMDB_IMAGE_BASE, "ar")

    raw_date = details.get("first_air_date") if is_tv else details.get("release_date")
    resolved_year = raw_date[:4] if raw_date else year

    raw_title_ar = (details.get("name") if is_tv else details.get("title")) or ""
    raw_original_name = (details.get("original_name") if is_tv else details.get("original_title")) or ""

    seasons = None
    season_data = None

    if is_tv:
        seasons = [
            {
                "id": s.get("id"),
                "season_number": s.get("season_number"),
                "name": s.get("name"),
                "episode_count": s.get("episode_count"),
                "air_date": s.get("air_date"),
                "poster": f"{TMDB_IMAGE_BASE}w500{s['poster_path']}" if s.get("poster_path") else None,
            }
            for s in (details.get("seasons") or [])
        ]
        if season_number is not None:
            season_data = get_tv_season_data(media_id, max(1, season_number), TMDB_IMAGE_BASE, api_key)

    cast_list = [
        {
            "name": actor.get("name") or "",
            "character": actor.get("character") or "",
            "photo": f"{TMDB_IMAGE_BASE}w185{actor['profile_path']}" if actor.get("profile_path") else None,
        }
        for actor in (details.get("credits", {}).get("cast") or [])[:10]
    ]

    result = {
        "id": details.get("id"),
        "type": m_type,
        "imdb_id": details.get("external_ids", {}).get("imdb_id"),
        "release_date": raw_date,
        "year": resolved_year,
        "status": details.get("status"),
        "runtime": details.get("episode_run_time") if is_tv else details.get("runtime"),
        "rating": details.get("vote_average"),
        "votes": details.get("vote_count"),
        "genres": [g.get("name") for g in (details.get("genres") or []) if g.get("name")],
        "networks": [n.get("name") for n in (details.get("networks") or []) if n.get("name")] if is_tv else [],
        "number_of_seasons": details.get("number_of_seasons") if is_tv else None,
        "number_of_episodes": details.get("number_of_episodes") if is_tv else None,
        "last_air_date": details.get("last_air_date") if is_tv else None,
        "title": {
            "ar": ar_translation.get("title") or ar_translation.get("name") or raw_title_ar,
            "en": en_translation.get("title") or en_translation.get("name") or raw_original_name,
        },
        "overview": {
            "ar": ar_translation.get("overview") or "لا يتوفر وصف عربي حالياً.",
            "en": en_translation.get("overview") or details.get("overview") or "",
        },
        "tagline": {
            "ar": ar_translation.get("tagline") or "",
            "en": en_translation.get("tagline") or details.get("tagline") or "",
        },
        "images": {
            "poster_w500": f"{TMDB_IMAGE_BASE}w500{details['poster_path']}" if details.get("poster_path") else None,
            "poster_original": f"{TMDB_IMAGE_BASE}original{details['poster_path']}" if details.get("poster_path") else None,
            "backdrop": f"{TMDB_IMAGE_BASE}w1280{details['backdrop_path']}" if details.get("backdrop_path") else None,
            "logo_en": logo_en.get("w500") if logo_en else None,
            "logo_en_orig": logo_en.get("original") if logo_en else None,
            "logo_ar": logo_ar.get("w500") if logo_ar else None,
            "logo_ar_orig": logo_ar.get("original") if logo_ar else None,
        },
        "trailer": extract_media_trailer(details.get("videos", {}).get("results") or []),
        "seasons": seasons,
        "season": season_data,
        "cast": cast_list,
        "raw": details,
    }
    TMDB_CACHE[cache_key] = result
    return result


# ======================================= #
# ====== Supabase REST API Helpers ====== #
# ======================================= #

def supabase_request(
    method: str,
    path_and_query: str,
    payload: dict[str, Any] | None = None,
    prefer: str = "",
) -> dict[str, Any]:
    url = f"{SUPABASE_REST_URL}{path_and_query}"
    headers = {
        "apikey": SUPABASE_API_KEY,
        "Authorization": f"Bearer {SUPABASE_API_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer

    try:
        resp = SESSION.request(
            method=method.upper(),
            url=url,
            headers=headers,
            json=payload if payload is not None else None,
            timeout=15,
        )
        code = resp.status_code
        raw_text = resp.text or ""
        try:
            decoded = resp.json() if raw_text else []
        except ValueError:
            decoded = []

        return {
            "ok": 200 <= code < 300,
            "code": code,
            "data": decoded if isinstance(decoded, list) else [],
            "raw": raw_text,
        }
    except requests.RequestException as exc:
        return {
            "ok": False,
            "code": 0,
            "data": [],
            "raw": str(exc),
        }


def is_duplicate_movie(payload: dict[str, Any]) -> bool:
    tmdb_id = payload.get("tmdb_id")
    if tmdb_id:
        res = supabase_request("GET", f"/movies?select=id&tmdb_id=eq.{tmdb_id}&limit=1")
        if res["ok"] and res["data"]:
            return True

    target_title = normalize_key_part(payload.get("scraped_title"))
    target_year = str(payload.get("scraped_year") or "")
    target_rate = normalize_key_part(payload.get("rate"))

    res = supabase_request("GET", "/movies?select=id,scraped_title,scraped_year,rate&limit=2000")
    if res["ok"] and res["data"]:
        for row in res["data"]:
            if (
                normalize_key_part(row.get("scraped_title")) == target_title
                and str(row.get("scraped_year") or "") == target_year
                and normalize_key_part(row.get("rate")) == target_rate
            ):
                return True

    return False


def insert_movie_if_not_duplicate(payload: dict[str, Any]) -> str:
    if is_duplicate_movie(payload):
        return "skipped_duplicate"

    res = supabase_request("POST", "/movies", payload=payload, prefer="return=representation")
    if res["ok"]:
        return "inserted"

    if "23505" in str(res["raw"]):
        return "skipped_unique_constraint"

    return f"error_{res['code']}: {res['raw']}"


def get_or_create_series_id(payload: dict[str, Any]) -> int | None:
    tmdb_id = payload.get("tmdb_id")
    if tmdb_id:
        res = supabase_request("GET", f"/series?select=id&tmdb_id=eq.{tmdb_id}&limit=1")
        if res["ok"] and res["data"]:
            return int(res["data"][0]["id"])

    target_title = normalize_key_part(payload.get("parsed_title"))
    target_year = normalize_key_part(payload.get("release_year"))
    target_rate = normalize_key_part(payload.get("rate"))

    res = supabase_request("GET", "/series?select=id,parsed_title,release_year,rate&limit=2000")
    if res["ok"] and res["data"]:
        for row in res["data"]:
            if (
                normalize_key_part(row.get("parsed_title")) == target_title
                and normalize_key_part(row.get("release_year")) == target_year
                and normalize_key_part(row.get("rate")) == target_rate
            ):
                return int(row["id"])

    ins = supabase_request("POST", "/series", payload=payload, prefer="return=representation")
    if ins["ok"] and ins["data"]:
        return int(ins["data"][0]["id"])

    if "23505" in str(ins["raw"]):
        if tmdb_id:
            retry = supabase_request("GET", f"/series?select=id&tmdb_id=eq.{tmdb_id}&limit=1")
            if retry["ok"] and retry["data"]:
                return int(retry["data"][0]["id"])

        retry_all = supabase_request("GET", "/series?select=id,parsed_title,release_year,rate&limit=2000")
        if retry_all["ok"] and retry_all["data"]:
            for row in retry_all["data"]:
                if (
                    normalize_key_part(row.get("parsed_title")) == target_title
                    and normalize_key_part(row.get("release_year")) == target_year
                    and normalize_key_part(row.get("rate")) == target_rate
                ):
                    return int(row["id"])

    log(f"Series insert error ({ins['code']}): {ins['raw']}")
    return None


def insert_episode_if_not_exists(payload: dict[str, Any]) -> str:
    series_id = int(payload["series_id"])
    season = int(payload["season_number"])
    episode = int(payload["episode_number"])

    check = supabase_request(
        "GET",
        f"/episodes?select=id&series_id=eq.{series_id}&season_number=eq.{season}&episode_number=eq.{episode}&limit=1",
    )
    if check["ok"] and check["data"]:
        return "skipped_duplicate_episode"

    ins = supabase_request("POST", "/episodes", payload=payload, prefer="return=representation")
    if ins["ok"]:
        return "inserted"

    if "23505" in str(ins["raw"]):
        return "skipped_unique_constraint"

    return f"error_{ins['code']}: {ins['raw']}"

TELEGRAM_BOT_TOKEN = "9191571038:AAECfN7AMoTYgW_SrP4-QwiNiDxYmPNjE6k"
WEBAPP_BASE_URL = "https://popcorn-telegram-bot.vercel.app".strip().rstrip("/")


def normalize_media_key_py(title: str | None, year: Any = None) -> str:
    base = re.sub(r"\s+", " ", str(title or "").strip()).lower()
    yr = str(year or "").strip()[:4]
    return f"{base}|{yr}" if yr else base


def send_telegram_episode_alert(
    chat_id: int,
    series_title_txt: str,
    season_num: int,
    episode_num: int,
    episode_id: int | None = None,
    series_id: int | None = None,
    cover_url: str | None = None,
) -> bool:
    if not TELEGRAM_BOT_TOKEN:
        return False

    ep_code = f"S{season_num:02d}E{episode_num:02d}"
    safe_title = html.escape(series_title_txt or "مسلسل")
    text = (
        f"🔔 <b>حلقة جديدة متاحة الآن!</b>\n\n"
        f"📺 المسلسل: <b>{safe_title}</b>\n"
        f"🎬 الموسم <b>{season_num}</b> — الحلقة <b>{episode_num}</b> (<code>{ep_code}</code>)"
    )

    inline_rows = []
    if WEBAPP_BASE_URL and episode_id:
        inline_rows.append([
            {
                "text": "▶️ مشاهدة الحلقة الآن",
                "web_app": {"url": f"{WEBAPP_BASE_URL}/watch.html?type=episode&id={episode_id}"},
            }
        ])
    elif WEBAPP_BASE_URL and series_id:
        inline_rows.append([
            {
                "text": "📺 فتح صفحة المسلسل",
                "web_app": {"url": f"{WEBAPP_BASE_URL}/watch.html?type=series&id={series_id}"},
            }
        ])

    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if inline_rows:
        payload["reply_markup"] = {"inline_keyboard": inline_rows}

    api_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        resp = SESSION.post(api_url, json=payload, timeout=12)
        return resp.status_code == 200 and bool(resp.json().get("ok"))
    except Exception as exc:
        log(f"[NOTIFY ERROR] chat_id={chat_id} => {exc}")
        return False


def notify_series_subscribers(
    series_row: dict[str, Any],
    series_id: int,
    season_num: int,
    episode_num: int,
    episode_id: int | None = None,
) -> None:
    if not TELEGRAM_BOT_TOKEN:
        return

    title_candidates = [
        series_row.get("title_en"),
        series_row.get("parsed_title"),
        series_row.get("title_ar"),
    ]
    display_title = next((str(t).strip() for t in title_candidates if t and str(t).strip()), "مسلسل")

    keys_to_match = {
        normalize_media_key_py(series_row.get("title_en"), series_row.get("release_year")),
        normalize_media_key_py(series_row.get("parsed_title"), series_row.get("release_year")),
        normalize_media_key_py(series_row.get("title_en"), None),
        normalize_media_key_py(series_row.get("parsed_title"), None),
    }
    keys_to_match = {k for k in keys_to_match if k and k != "|"}

    subs_res = supabase_request("GET", "/bot_subscriptions?select=id,chat_id,media_type,media_key,title_en&media_type=eq.series")
    if not subs_res["ok"] or not subs_res["data"]:
        return

    seen_chats: set[int] = set()
    for sub in subs_res["data"]:
        sub_key = normalize_key_part(sub.get("media_key"))
        sub_title_key = normalize_media_key_py(sub.get("title_en"), None)
        if sub_key not in keys_to_match and sub_title_key not in keys_to_match:
            continue

        chat_id = clean_int(sub.get("chat_id"))
        if not chat_id or chat_id in seen_chats:
            continue
        seen_chats.add(chat_id)

        # التحقق هل تم إرسال إشعار هذه الحلقة لهذا المستخدم مسبقاً
        already = supabase_request(
            "GET",
            f"/episode_notifications_sent?select=id&series_id=eq.{series_id}"
            f"&season_number=eq.{season_num}&episode_number=eq.{episode_num}&chat_id=eq.{chat_id}&limit=1",
        )
        if already["ok"] and already["data"]:
            continue

        sent = send_telegram_episode_alert(
            chat_id=chat_id,
            series_title_txt=display_title,
            season_num=season_num,
            episode_num=episode_num,
            episode_id=episode_id,
            series_id=series_id,
            cover_url=series_row.get("cover_url") or series_row.get("mdb_cover_url"),
        )
        if sent:
            supabase_request(
                "POST",
                "/episode_notifications_sent",
                payload={
                    "series_id": series_id,
                    "season_number": season_num,
                    "episode_number": episode_num,
                    "chat_id": chat_id,
                },
                prefer="return=minimal",
            )
            log(f"[NOTIFIED] chat_id={chat_id} for {display_title} S{season_num}E{episode_num}")


# ======================================= #
# =========== Pagination Loop =========== #
# ======================================= #

def run_scraper(start_page: int = START_PAGE, max_pages: int = MAX_PAGES) -> None:
    page_num = start_page
    pages_processed = 0

    log(f"Starting scraper at page={start_page}, max_pages={max_pages}")

    while pages_processed < max_pages:
        page_start = time.time()
        page_url = f"https://topcineema.com/recenT/page/{page_num}/"
        log(f"\n=== Processing Page {page_num}: {page_url} ===")

        page_html = fetch_url(page_url)
        if not page_html:
            log(f"No more pages or failed to fetch page {page_num}. Stopping.")
            break

        boxes = page_html.split('<div class="Small--Box">')[1:]
        if not boxes:
            log(f"No boxes found on page {page_num}. Reached end of pages. Stopping.")
            break

        for box in boxes:
            link = clean_text(extract_between(box, '<a href="', '"'))
            if not link:
                continue

            is_series_or_episode = any(
                token in box
                for token in ("مسلسل", "انمي ", "الحلقة", "الموسم")
            )

            if is_series_or_episode:
                raw_h3 = extract_between(box, '<h3 class="title">', "</h3>") or ""
                cleaned_h3 = strip_tags(raw_h3)
                s_data = series_title(cleaned_h3)

                parsed_title = clean_text(s_data["title"] if s_data["title"] else cleaned_h3)
                season_num = max(1, int(s_data["season"]))
                episode_num = max(1, int(s_data["episode"]))
                is_last_ep = bool(s_data["is_last"])

                cover = clean_text(extract_between(box, 'data-src="', '"'))
                episode_html = fetch_url(link) or ""

                year = clean_text(strip_tags(extract_between(episode_html, "<span>موعد الصدور :</span>", "</a>")))
                rate = clean_text(strip_tags(extract_between(episode_html, '<i class="fa fa-star"></i>', "</span>")))
                quality = clean_text(strip_tags(extract_between(episode_html, "<span>جودة المسلسل : </span>", "</a>")))
                language = clean_text(strip_tags(extract_between(episode_html, "<span>لغة المسلسل : </span>", "</a>")))
                country = clean_text(strip_tags(extract_between(episode_html, "<span>دولة المسلسل : </span>", "</a>")))
                story = clean_text(strip_tags(extract_between(episode_html, '<div class="story">', "</div>")))
                category = clean_text(
                    remove_white_spaces(strip_tags(extract_between(episode_html, "<span>نوع المسلسل :</span>", "</li>")))
                )

                dl_links = extract_download_links(link)
                tmdb_tv = get_media_full_data(parsed_title or "", "tv", year, season_num) or {}

                series_payload = {
                    "source_url": link,
                    "parsed_title": parsed_title,
                    "cover_url": cover,
                    "release_year": year,
                    "rate": rate,
                    "quality": quality,
                    "language": language,
                    "country": country,
                    "story": story,
                    "category": category,
                    "tmdb_id": clean_int(tmdb_tv.get("id")),
                    "imdb_id": tmdb_tv.get("imdb_id"),
                    "release_date": clean_date(tmdb_tv.get("release_date")),
                    "last_air_date": clean_date(tmdb_tv.get("last_air_date")),
                    "status": tmdb_tv.get("status"),
                    "number_of_seasons": clean_int(tmdb_tv.get("number_of_seasons")),
                    "number_of_episodes": clean_int(tmdb_tv.get("number_of_episodes")),
                    "episode_run_time": tmdb_tv.get("runtime") if isinstance(tmdb_tv.get("runtime"), list) else [],
                    "tmdb_rating": clean_float(tmdb_tv.get("rating")),
                    "votes": clean_int(tmdb_tv.get("votes")),
                    "genres": ",".join(tmdb_tv["genres"]) if tmdb_tv.get("genres") else None,
                    "networks": tmdb_tv.get("networks") or [],
                    "title_ar": (tmdb_tv.get("title") or {}).get("ar"),
                    "title_en": (tmdb_tv.get("title") or {}).get("en"),
                    "story_ar": (tmdb_tv.get("overview") or {}).get("ar"),
                    "story_en": (tmdb_tv.get("overview") or {}).get("en"),
                    "tagline_ar": (tmdb_tv.get("tagline") or {}).get("ar"),
                    "tagline_en": (tmdb_tv.get("tagline") or {}).get("en"),
                    "mdb_cover_url": (tmdb_tv.get("images") or {}).get("poster_original"),
                    "backdrop_url": (tmdb_tv.get("images") or {}).get("backdrop"),
                    "logo_en_url": (tmdb_tv.get("images") or {}).get("logo_en"),
                    "logo_ar_url": (tmdb_tv.get("images") or {}).get("logo_ar"),
                    "trailer_url": tmdb_tv.get("trailer"),
                    "seasons_summary": tmdb_tv.get("seasons") or [],
                    "cast_members": tmdb_tv.get("cast") or [],
                }

                series_id = get_or_create_series_id(series_payload)
                if series_id is not None:
                    matched_ep = None
                    season_episodes = ((tmdb_tv.get("season") or {}).get("episodes")) or []
                    for ep_item in season_episodes:
                        if clean_int(ep_item.get("episode_number")) == episode_num:
                            matched_ep = ep_item
                            break

                    episode_payload = {
                        "series_id": series_id,
                        "season_number": season_num,
                        "episode_number": episode_num,
                        "is_last_episode": is_last_ep,
                        "episode_url": link,
                        "download_720": dl_links["d720"],
                        "download_480": dl_links["d480"],
                        "download_240": dl_links["d240"],
                        "tmdb_episode_id": clean_int((matched_ep or {}).get("id")),
                        "name": (matched_ep or {}).get("name"),
                        "overview": (matched_ep or {}).get("overview"),
                        "air_date": clean_date((matched_ep or {}).get("air_date")),
                        "runtime": clean_int((matched_ep or {}).get("runtime")),
                        "still_url": (matched_ep or {}).get("still"),
                    }

                    check_ep = supabase_request(
                        "GET",
                        f"/episodes?select=id&series_id=eq.{series_id}"
                        f"&season_number=eq.{season_num}&episode_number=eq.{episode_num}&limit=1",
                    )

                    if check_ep["ok"] and check_ep["data"]:
                        ep_status = "skipped_duplicate_episode"
                        created_ep_id = None
                    else:
                        ep_ins = supabase_request(
                            "POST",
                            "/episodes",
                            payload=episode_payload,
                            prefer="return=representation",
                        )
                        if ep_ins["ok"]:
                            ep_status = "inserted"
                            created_ep_id = (
                                clean_int(ep_ins["data"][0].get("id"))
                                if ep_ins.get("data")
                                else None
                            )
                        elif "23505" in str(ep_ins["raw"]):
                            ep_status = "skipped_unique_constraint"
                            created_ep_id = None
                        else:
                            ep_status = f"error_{ep_ins['code']}: {ep_ins['raw']}"
                            created_ep_id = None

                    log(f"[SERIES #{series_id} | S{season_num}E{episode_num}] {parsed_title} => {ep_status}")

                    if ep_status == "inserted":
                        notify_series_subscribers(
                            series_row=series_payload,
                            series_id=series_id,
                            season_num=season_num,
                            episode_num=episode_num,
                            episode_id=created_ep_id,
                        )

            else:
                movie_html = fetch_url(link)
                if not movie_html:
                    continue

                raw_html_title = extract_between(movie_html, "<title>", "</title>") or ""
                rate = clean_text(strip_tags(extract_between(movie_html, '<div class="imdbR">', "</span>")))
                cover = clean_text(extract_between(movie_html, '<meta itemprop="image" content="', '"'))

                extracted_year_str = extract_year(raw_html_title)
                scraped_year = clean_int(extracted_year_str)

                cleaned_title = raw_html_title.replace("مترجم اون لاين - توب سينما", "").replace("فيلم", "")
                if extracted_year_str:
                    cleaned_title = cleaned_title.replace(extracted_year_str, "")
                scraped_title = clean_text(cleaned_title)

                quality = clean_text(strip_tags(extract_between(movie_html, "<span>جودة الفيلم : </span>", "</a>")))
                language = clean_text(strip_tags(extract_between(movie_html, "<span>لغة الفيلم : </span>", "</a>")))
                story = clean_text(strip_tags(extract_between(movie_html, '<div class="story">', "</div>")))
                category = clean_text(
                    remove_white_spaces(strip_tags(extract_between(movie_html, "<span>نوع الفيلم :</span>", "</li>")))
                )
                duration = clean_text(
                    remove_white_spaces(strip_tags(extract_between(movie_html, "<span>توقيت الفيلم : </span>", "</li>")))
                )

                dl_links = extract_download_links(link)
                tmdb_movie = get_media_full_data(scraped_title or "", "movie", extracted_year_str) or {}

                movie_payload = {
                    "source_url": link,
                    "scraped_title": scraped_title,
                    "scraped_year": scraped_year,
                    "rate": rate,
                    "cover_url": cover,
                    "quality": quality,
                    "language": language,
                    "story": story,
                    "category": category,
                    "duration": duration,
                    "download_720": dl_links["d720"],
                    "download_480": dl_links["d480"],
                    "download_240": dl_links["d240"],
                    "tmdb_id": clean_int(tmdb_movie.get("id")),
                    "imdb_id": tmdb_movie.get("imdb_id"),
                    "release_date": clean_date(tmdb_movie.get("release_date")),
                    "year": clean_int(tmdb_movie.get("year")),
                    "runtime": clean_int(tmdb_movie.get("runtime")),
                    "tmdb_rating": clean_float(tmdb_movie.get("rating")),
                    "votes": clean_int(tmdb_movie.get("votes")),
                    "genres": ",".join(tmdb_movie["genres"]) if tmdb_movie.get("genres") else None,
                    "title_ar": (tmdb_movie.get("title") or {}).get("ar"),
                    "title_en": (tmdb_movie.get("title") or {}).get("en"),
                    "story_ar": (tmdb_movie.get("overview") or {}).get("ar"),
                    "story_en": (tmdb_movie.get("overview") or {}).get("en"),
                    "tagline_ar": (tmdb_movie.get("tagline") or {}).get("ar"),
                    "tagline_en": (tmdb_movie.get("tagline") or {}).get("en"),
                    "mdb_cover_url": (tmdb_movie.get("images") or {}).get("poster_original"),
                    "backdrop_url": (tmdb_movie.get("images") or {}).get("backdrop"),
                    "logo_url": (tmdb_movie.get("images") or {}).get("logo_en"),
                    "trailer_url": tmdb_movie.get("trailer"),
                    "cast_members": tmdb_movie.get("cast") or [],
                }

                movie_status = insert_movie_if_not_duplicate(movie_payload)
                log(f"[MOVIE] {scraped_title} => {movie_status}")

            if REQUEST_DELAY > 0:
                time.sleep(REQUEST_DELAY)

        elapsed = time.time() - page_start
        log(f"Finished Page {page_num} in {elapsed:.1f}s.")
        page_num += 1
        pages_processed += 1

if __name__ == "__main__":
    run_scraper()
