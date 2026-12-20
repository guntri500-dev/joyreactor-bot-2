import base64
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
import requests
import yt_dlp
from curl_cffi import requests as cffi_requests

# === НАСТРОЙКИ БОТА ===
HISTORY_FILE = "posted_ids.json"
COOKIES_FILE = "cookies.txt"
MAX_DURATION = 600        # Максимум 10 минут (600 секунд)
TARGET_SIZE_MB = 24.0     # FIX: 24 МБ вместо 20 — меньше потерь яркости при сжатии
TOP_COUNT = 12            # Сколько видео отправлять за один раз
MIN_RATING = 25           # Основной порог рейтинга поста
FALLBACK_RATING = 10      # Запасной порог рейтинга (от 10+)
MAX_AGE_HOURS = 336       # 14 дней
MAX_DESC_LENGTH = 130     # Лимит авто-описания к видео на русском (не более 130 символов)
WEBHOOK_URL = os.environ.get("LOLKA_WEBHOOK_URL")

# FIX: 5 страниц на тег
PAGES_PER_TAG = 5
POSTS_PER_PAGE = 10

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("joyreactor_bot")

BANNED_KEYWORDS = [
    "nsfw", "эротика", "18+", "pron", "порно", "секс", "сиськи", "попа", "жопа", "ню", "nude",
    "хентай", "hentai", "ecchi", "этти", "rule 34", "rule34", "r34", "ахегао", "ahegao",
    "лоли", "loli", "лоликон", "lolicon", "футанари", "futanari", "яой", "yaoi", "юри", "yuri",
    "furry", "фурри", "bdsm", "бдсм", "fetish", "фетиш", "boobs", "ass", "pussy", "dick", "penis",
    "политота", "политика", "politics", "война", "war", "сво", "украина", "ukraine",
    "россия", "путин", "зеленский", "навальный", "выборы", "митинг", "протест",
    "муслим", "мусульманин", "мусульмане", "ислам", "muslim", "islam", "аллах", "коран",
    "религия", "церковь", "христианство", "иудаизм", "мечеть", "джихад", "теракт",
    "жесть", "расчлененка", "gore", "кровь", "смерть", "труп", "убийство", "авария", "дтп",
    "насилие", "драка", "избиение", "суицид", "самоубийство", "травма", "перелом",
    "роскомнадзор", "наркотики", "мефедрон", "закладки", "экстремизм", "терроризм",
    "свастика", "нацизм", "лгбт", "мерзость", "фу бля", "глисты", "паразиты", "гной", "рвота", "фекалии", "говно",
    "anime adult", "anime ero", "anime ero cosplay", "anime mild ero",
    "эро комиксы", "ero comics", "секретки", "секретный раздел",
]

YOUTUBE_SEARCH_TAGS = [
    "youtube", "видео", "игры", "музыка", "трейлер", "юмор", "кино",
    "geek", "анимация", "технологии", "космос", "мультфильмы",
    "видео со звуком", "наука", "фэндомы", "аниме",
    "приколы", "мемы", "котики", "животные", "shorts", "short",
    "смешное видео", "клип", "кавер", "cover", "обзор", "интересное",
    "арт", "разное", "песочница",
    "видеогифки", "webm", "mp4", "звук", "клипы", "трейлеры",
    "сериалы", "игровые", "летсплей", "стрим", "нарезка",
    "момент", "фрагмент", "запись", "реакция",
]

MEDALS = [
    {"icon": "🥇", "place": "1-е", "sender": "🥇 Топ-1 • Золото", "color": 0xFFD700},
    {"icon": "🥈", "place": "2-е", "sender": "🥈 Топ-2 • Серебро", "color": 0xC0C0C0},
    {"icon": "🥉", "place": "3-е", "sender": "🥉 Топ-3 • Бронза", "color": 0xCD7F32},
    {"icon": "🏅", "place": "4-е", "sender": "🏅 Топ-4 • Четвёртое место", "color": 0x5865F2},
    {"icon": "🎖️", "place": "5-е", "sender": "🎖️ Топ-5 • Пятое место", "color": 0x43B581},
    {"icon": "6️⃣", "place": "6-е", "sender": "6️⃣ Топ-6 • Шестое место", "color": 0x1ABC9C},
    {"icon": "7️⃣", "place": "7-е", "sender": "7️⃣ Топ-7 • Седьмое место", "color": 0x3498DB},
    {"icon": "8️⃣", "place": "8-е", "sender": "8️⃣ Топ-8 • Восьмое место", "color": 0x9B59B6},
    {"icon": "9️⃣", "place": "9-е", "sender": "9️⃣ Топ-9 • Девятое место", "color": 0xE67E22},
    {"icon": "🔟", "place": "10-е", "sender": "🔟 Топ-10 • Десятое место", "color": 0xE74C3C},
]


def get_base_url():
    host = ".".join(["joyreactor", "cc"])
    return "https:" + "/" + "/" + host


def get_api_url():
    host = ".".join(["api", "joyreactor", "cc"])
    return "https:" + "/" + "/" + host + "/graphql"


def get_yt_watch_url(video_id):
    host = ".".join(["www", "youtube", "com"])
    watch_query = "watch" + chr(63) + "v" + chr(61) + video_id
    return "https:" + "/" + "/" + host + "/" + watch_query


def decode_relay_id(relay_id):
    s = str(relay_id or "").strip()
    if s.isdigit():
        return s
    try:
        padded = s + "=" * ((4 - len(s) % 4) % 4)
        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
        if ":" in decoded:
            return decoded.split(":")[-1].strip()
    except Exception:
        pass
    return s


def build_session():
    session = cffi_requests.Session(impersonate="chrome")
    session.headers.update({
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Origin": get_base_url(),
        "Referer": get_base_url() + "/best",
    })
    return session


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-1500:], f, ensure_ascii=False, separators=(",", ":"))


def is_clean_post(tags, text):
    lower_tags = [t.lower() for t in tags]
    full_text_lower = (" ".join(tags) + " " + text).lower()

    for bad in BANNED_KEYWORDS:
        in_tags = any(bad in tag for tag in lower_tags)
        escaped = re.escape(bad)
        word_regex = re.compile(rf"(^|[^а-яёa-z0-9]){escaped}([^а-яёa-z0-9]|$)", re.IGNORECASE)
        if in_tags or word_regex.search(full_text_lower):
            return False
    return True


def clean_post_text(raw_text):
    text = str(raw_text or "")
    text = re.sub(r"&attribute_insert_\d+&", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text


def clean_joyreactor_noise(raw_text):
    if not raw_text:
        return ""
    cleaned = re.sub(r"https?://\S+", "", str(raw_text), flags=re.IGNORECASE)
    cleaned = re.sub(r"^(и\s+)?с\s+субтитрами[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^(смотреть\s+)?со\s+звуком[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^оригинал[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned if len(cleaned) >= 12 else ""


def clean_youtube_description(raw_desc):
    if not raw_desc:
        return ""
    lines = []
    for line in str(raw_desc).splitlines():
        line = re.sub(r"https?://\S+", "", line).strip()
        line = re.sub(r"#\S+", "", line).strip()
        if len(line) < 15:
            continue
        if re.search(r"(subscribe|подпис|patreon|boosty|discord|telegram|vk\.com|merch|мерч|реклама|sponsor)", line, re.IGNORECASE):
            continue
        lines.append(line)
        if len(" ".join(lines)) >= 220:
            break
    joined = re.sub(r"\s+", " ", " ".join(lines)).strip()
    first_sentence = re.split(r"(?<=[.!?])\s+", joined)[0] if joined else ""
    return first_sentence if len(first_sentence) >= 12 else joined[:200]


def truncate_text(text, max_len):
    s = str(text or "").strip()
    if len(s) <= max_len:
        return s
    return re.sub(r"\s+\S*$", "", s[:max_len]) + "..."


def fit_text_limit(text, max_len=MAX_DESC_LENGTH):
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= max_len:
        return s
    cut = s[: max_len - 3].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut + "...")[:max_len]


def has_cyrillic(text):
    return bool(re.search(r"[а-яА-ЯёЁ]", str(text or "")))


def is_mostly_russian(text):
    s = str(text or "")
    cyr = len(re.findall(r"[а-яА-ЯёЁ]", s))
    lat = len(re.findall(r"[a-zA-Z]", s))
    return cyr > 0 and cyr >= lat


def translate_to_russian(text):
    clean = str(text or "").strip()
    if not clean or is_mostly_russian(clean):
        return clean

    for attempt in range(2):
        try:
            api_host = ".".join(["translate", "googleapis", "com"])
            url = "https:" + "/" + "/" + api_host + "/translate_a/single"
            params = {
                "client": "gtx",
                "sl": "auto",
                "tl": "ru",
                "dt": "t",
                "q": clean[:400],
            }
            resp = requests.get(url, params=params, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                if data and isinstance(data, list) and data[0]:
                    parts = []
                    for part in data[0]:
                        if isinstance(part, list) and part and isinstance(part[0], str):
                            parts.append(part[0])
                    translated = "".join(parts)
                    if translated.strip():
                        return translated.strip()
        except Exception as e:
            log.warning("Ошибка перевода (gtx, попытка %d): %s", attempt + 1, e)
            if attempt == 0:
                time.sleep(2)

    return clean


def build_russian_summary(yt_title, ru_title, jr_desc, yt_desc, channel, tags):
    clean_tags = [
        t for t in (tags or [])
        if t.lower() not in ("youtube", "видео", "видео со звуком", "и с субтитрами", "гифки")
    ]
    topic_str = ", ".join(clean_tags[:2]).lower()

    if jr_desc:
        ru_jr = translate_to_russian(jr_desc)
        if has_cyrillic(ru_jr):
            return fit_text_limit(ru_jr, MAX_DESC_LENGTH)

    if yt_desc:
        ru_yt_desc = translate_to_russian(yt_desc)
        if has_cyrillic(ru_yt_desc):
            return fit_text_limit(ru_yt_desc, MAX_DESC_LENGTH)

    if ru_title and has_cyrillic(ru_title):
        if channel and topic_str:
            candidate = f"Ролик канала {channel} ({topic_str}): «{ru_title}»."
        elif channel:
            candidate = f"Видео с канала {channel}: «{ru_title}»."
        elif topic_str:
            candidate = f"Подборка ({topic_str}): «{ru_title}»."
        else:
            candidate = f"Популярный ролик недели: «{ru_title}»."
        return fit_text_limit(candidate, MAX_DESC_LENGTH)

    if channel and topic_str:
        return fit_text_limit(f"Популярное видео с канала {channel} по теме: {topic_str}.", MAX_DESC_LENGTH)
    if topic_str:
        return fit_text_limit(f"Популярный ролик недели в категории: {topic_str}.", MAX_DESC_LENGTH)
    if channel:
        return fit_text_limit(f"Свежее популярное видео с канала {channel}.", MAX_DESC_LENGTH)
    return fit_text_limit("Один из лучших роликов недели на JoyReactor.", MAX_DESC_LENGTH)


def extract_youtube_video_id(attributes, raw_text):
    for attr in (attributes or []):
        if not attr:
            continue
        if attr.get("type") == "YOUTUBE" and attr.get("value"):
            val = str(attr.get("value")).strip()
            if re.match(r"^[a-zA-Z0-9_-]{11}$", val):
                return val
            m = re.search(r"(?:v=|youtu\.be/|embed/|shorts/)([a-zA-Z0-9_-]{11})", val)
            if m:
                return m.group(1)

    text_str = str(raw_text or "")
    m_text = re.search(
        r"(?:youtube\.com/(?:watch\?v=|embed/|shorts/)|youtu\.be/)([a-zA-Z0-9_-]{11})",
        text_str,
        re.IGNORECASE,
    )
    if m_text:
        return m_text.group(1)

    return ""


def fetch_youtube_metadata_fast(video_id):
    result = {"title": "", "channel": ""}
    host = ".".join(["www", "youtube", "com"])
    watch_url = get_yt_watch_url(video_id)
    try:
        oembed_url = "https:" + "/" + "/" + host + "/oembed" + chr(63) + "url" + chr(61) + watch_url + "&format=json"
        res = requests.get(oembed_url, timeout=10)
        if res.status_code == 200:
            data = res.json()
            result["title"] = str(data.get("title") or "").strip()
            result["channel"] = str(data.get("author_name") or "").strip()
    except Exception as e:
        log.debug("oembed не отдал метаданные для %s: %s", video_id, e)
    return result


def fetch_tag_posts_paginated(session, tag_name, pages=PAGES_PER_TAG):
    api_url = get_api_url()
    all_posts = []

    post_fields = """
      id header text rating createdAt nsfw unsafe banned
      postTags { tag { name } }
      attributes {
        __typename
        ... on PostAttributeEmbed {
          type
          value
        }
      }
    """

    for page in range(pages):
        offset = page * POSTS_PER_PAGE
        query = f"""
        query {{
          tag(name: "{tag_name}") {{
            postPager(type: ALL) {{
              posts(offset: {offset}) {{
                {post_fields}
              }}
            }}
          }}
        }}
        """
        try:
            resp = session.post(api_url, json={"query": query}, timeout=30)
            if resp.status_code != 200:
                log.warning("Тег %s, страница %d: HTTP %s", tag_name, page + 1, resp.status_code)
                break
            data = resp.json()
            posts = (
                data.get("data", {})
                .get("tag", {})
                .get("postPager", {})
                .get("posts", [])
            )
            if not posts:
                break
            all_posts.extend(posts)
            time.sleep(0.3)
        except Exception as e:
            log.warning("Тег %s, страница %d: ошибка %s", tag_name, page + 1, e)
            break

    return all_posts


def fetch_best_youtube_posts(session, history):
    seen_ids = set()
    seen_yt_history = set()
    for x in history:
        if isinstance(x, dict):
            if x.get("id"):
                seen_ids.add(str(x["id"]))
            if x.get("yt_id"):
                seen_yt_history.add(str(x["yt_id"]))
        else:
            seen_ids.add(str(x))

    base_url = get_base_url()

    unique_posts = {}
    total_requests = 0

    for tag_name in YOUTUBE_SEARCH_TAGS:
        posts = fetch_tag_posts_paginated(session, tag_name, pages=PAGES_PER_TAG)
        total_requests += PAGES_PER_TAG
        for p in posts:
            if p and p.get("id"):
                pid = decode_relay_id(p["id"])
                if pid not in unique_posts:
                    unique_posts[pid] = p

    log.info("Всего проверено уникальных постов: %d (запросов: ~%d)", len(unique_posts), total_requests)

    primary_candidates = []
    fallback_candidates = []
    seen_yt_ids = set(seen_yt_history)
    now_ts = time.time()

    for post_id, post in unique_posts.items():
        if post_id in seen_ids:
            continue

        if post.get("nsfw") or post.get("unsafe") or post.get("banned"):
            continue

        created_at = post.get("createdAt")
        if created_at:
            try:
                dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                age_hours = (now_ts - dt.timestamp()) / 3600.0
                if age_hours > MAX_AGE_HOURS:
                    continue
            except Exception:
                pass

        yt_id = extract_youtube_video_id(post.get("attributes"), post.get("text"))
        if not yt_id or yt_id in seen_yt_ids:
            continue

        rating = float(post.get("rating") or 0.0)
        if rating < FALLBACK_RATING:
            continue

        raw_tags = [
            pt["tag"]["name"].strip()
            for pt in (post.get("postTags") or [])
            if pt and pt.get("tag") and pt["tag"].get("name")
        ]
        clean_text = clean_post_text(post.get("text"))
        header = clean_post_text(post.get("header"))

        if not is_clean_post(raw_tags, header + " " + clean_text):
            continue

        seen_yt_ids.add(yt_id)
        useful_desc = clean_joyreactor_noise(clean_text)
        clean_tags = [t for t in raw_tags if t.lower() not in ("youtube", "видео", "видео со звуком", "и с субтитрами")]
        title = header or truncate_text(useful_desc, 85) or ", ".join(clean_tags[:3]) or f"YouTube видео #{post_id}"

        item = {
            "id": post_id,
            "yt_id": yt_id,
            "yt_url": get_yt_watch_url(yt_id),
            "jr_url": f"{base_url}/post/{post_id}",
            "rating": rating,
            "title": title,
            "desc": truncate_text(useful_desc, 180),
            "tags": clean_tags,
        }

        if rating >= MIN_RATING:
            primary_candidates.append(item)
        else:
            fallback_candidates.append(item)

    primary_candidates.sort(key=lambda x: x["rating"], reverse=True)
    fallback_candidates.sort(key=lambda x: x["rating"], reverse=True)

    return primary_candidates + fallback_candidates


def download_youtube_thumbnail(yt_id, thumb_path):
    if os.path.exists(thumb_path):
        os.remove(thumb_path)

    img_host = ".".join(["i", "ytimg", "com"])
    base_thumb = "https:" + "/" + "/" + img_host + "/vi/" + yt_id

    for variant in ("maxresdefault.jpg", "sddefault.jpg", "hqdefault.jpg"):
        try:
            url = f"{base_thumb}/{variant}"
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200 and len(resp.content) > 5000:
                with open(thumb_path, "wb") as f:
                    f.write(resp.content)
                return True
        except Exception:
            continue
    return False


def _try_download_mode(yt_id, output_path, use_cookies):
    base_name = os.path.splitext(output_path)[0]

    # FIX: прямой URL вместо ytsearch1 — исключает «левый ролик»
    search_query = get_yt_watch_url(yt_id)

    info_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    if use_cookies and os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 50:
        info_opts["cookiefile"] = COOKIES_FILE

    dl_opts = {
        **info_opts,
        "format": "bestvideo[height=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height=720]+bestaudio/best[height=720]/best",
        "merge_output_format": "mp4",
        "outtmpl": f"{base_name}.%(ext)s",
    }

    with yt_dlp.YoutubeDL(dl_opts) as ydl:
        info = ydl.extract_info(search_query, download=True)
        entries = info.get("entries") or [info]
        entry = entries[0] if entries else {}
        duration = float(entry.get("duration") or 0)
        yt_desc = clean_youtube_description(entry.get("description") or "")

    if duration > MAX_DURATION:
        for ext in ("mp4", "mkv", "webm"):
            p = f"{base_name}.{ext}"
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        return False, duration, yt_desc

    expected_mp4 = f"{base_name}.mp4"
    if os.path.exists(expected_mp4) and os.path.getsize(expected_mp4) > 20000:
        if expected_mp4 != output_path:
            os.rename(expected_mp4, output_path)
        return True, duration, yt_desc

    return False, 0.0, yt_desc


def download_youtube_video(yt_id, output_path):
    modes = []
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 50:
        modes.append(("с куками", True))
    modes.append(("без куков", False))

    for label, use_cookies in modes:
        try:
            ok, duration, yt_desc = _try_download_mode(yt_id, output_path, use_cookies)
            if ok:
                return True, duration, yt_desc
            if duration > MAX_DURATION:
                return False, duration, yt_desc
        except Exception as e:
            log.warning("Попытка (%s) для %s не удалась: %s", label, yt_id, e)

    return False, 0.0, ""


def get_video_stream_props(video_path):
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,r_frame_rate",
        "-of", "json",
        video_path
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    data = json.loads(res.stdout or "{}")
    streams = data.get("streams") or []
    if not streams:
        return 1280, 720, "30/1"
    st = streams[0]
    w = int(st.get("width") or 1280)
    h = int(st.get("height") or 720)
    fps = str(st.get("r_frame_rate") or "30/1")
    if fps == "0/0":
        fps = "30/1"
    return w, h, fps


def has_audio_stream(video_path):
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index",
        "-of", "json",
        video_path
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    data = json.loads(res.stdout or "{}")
    return bool(data.get("streams"))


def prepend_thumbnail_frame(video_path, thumb_path, output_path):
    if not thumb_path or not os.path.exists(thumb_path):
        if video_path != output_path:
            os.rename(video_path, output_path)
        return

    try:
        w, h, fps = get_video_stream_props(video_path)
        has_audio = has_audio_stream(video_path)

        target_w, target_h = 1280, 720

        # FIX: eq только для кадра обложки — чуть сочнее цвета
        vf_filter = (
            f"[1:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h},eq=contrast=1.05:saturation=1.10,setsar=1[thumb];"
            f"[0:v][thumb]overlay=0:0:enable='between(t,0,0.15)',"
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
            f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1[outv]"
        )

        cmd = [
            "ffmpeg", "-y",
            "-i", video_path,
            "-loop", "1", "-framerate", "30", "-t", "0.2", "-i", thumb_path,
            "-filter_complex", vf_filter,
            "-map", "[outv]",
        ]
        if has_audio:
            cmd.extend(["-map", "0:a:0", "-c:a", "copy"])
        else:
            cmd.append("-an")

        cmd.extend([
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", "fast",
            # FIX: crf 18 вместо 22 — обложка сохраняется ярче
            "-crf", "18",
            "-movflags", "+faststart",
            output_path
        ])

        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 20000:
            log.info("Обложка вклеена (crf=18, eq) + кадр нормализован до 1280x720!")
            return
    except Exception as e:
        log.warning("Ошибка при вклейке обложки на первый кадр: %s", e)

    if video_path != output_path:
        os.rename(video_path, output_path)


def prepare_video_for_lolka(input_path, output_path, duration, thumb_path=None):
    temp_with_cover = f"temp_cover_{os.path.basename(output_path)}"
    for f in (output_path, temp_with_cover):
        if os.path.exists(f):
            os.remove(f)

    prepend_thumbnail_frame(input_path, thumb_path, temp_with_cover)

    raw_size_mb = os.path.getsize(temp_with_cover) / (1024 * 1024)
    if raw_size_mb <= TARGET_SIZE_MB:
        log.info("Файл с превью весит %.2f МБ (<= %.2f МБ), отправляем без пережатия.", raw_size_mb, TARGET_SIZE_MB)
        os.rename(temp_with_cover, output_path)
        return

    log.info("Файл весит %.2f МБ, сжимаем в 2 прохода до %.2f МБ...", raw_size_mb, TARGET_SIZE_MB)
    audio_bitrate = 48
    target_total_bitrate = (TARGET_SIZE_MB * 8192) / max(duration, 1.0) * 0.92
    video_bitrate = max(int(target_total_bitrate - audio_bitrate), 180)

    scale_filter = "scale='min(1280,iw)':-2" if duration <= 240 else "scale='min(960,iw)':-2"

    passlog_base = os.path.join(tempfile.gettempdir(), f"ffpass_{os.getpid()}_{int(time.time())}")

    pass1 = [
        "ffmpeg", "-y", "-i", temp_with_cover,
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-b:v", f"{video_bitrate}k",
        "-vf", scale_filter, "-pass", "1", "-passlogfile", passlog_base,
        "-an", "-f", "null", os.devnull
    ]
    pass2 = [
        "ffmpeg", "-y", "-i", temp_with_cover,
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-b:v", f"{video_bitrate}k",
        "-maxrate", f"{int(video_bitrate * 1.25)}k", "-bufsize", f"{video_bitrate * 2}k",
        "-vf", scale_filter, "-pass", "2", "-passlogfile", passlog_base,
        "-c:a", "aac", "-b:a", f"{audio_bitrate}k",
        "-movflags", "+faststart", output_path
    ]
    subprocess.run(pass1, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(pass2, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if os.path.exists(temp_with_cover):
        os.remove(temp_with_cover)

    for suffix in ("-0.log", "-0.log.mbtree"):
        p = passlog_base + suffix
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass


def get_medal_info(rank_index):
    if rank_index < len(MEDALS):
        return MEDALS[rank_index]
    return {
        "icon": "🎬",
        "place": f"{rank_index + 1}-е",
        "sender": f"🎬 Топ-{rank_index + 1} • {rank_index + 1}-е место",
        "color": 0x95A5A6,
    }


def send_video_to_lolka(file_path, payload):
    if not WEBHOOK_URL:
        raise ValueError("Секрет LOLKA_WEBHOOK_URL не задан!")

    filename = "joyreactor_top.mp4"
    payload["attachments"] = [
        {
            "id": 0,
            "filename": filename
        }
    ]

    last_exc = None
    for attempt in range(3):
        try:
            with open(file_path, "rb") as f:
                files = {
                    "files[0]": (filename, f, "video/mp4")
                }
                resp = requests.post(
                    WEBHOOK_URL,
                    data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                    files=files,
                    timeout=180
                )
            if resp.status_code in (429, 500, 502, 503, 504):
                retry_after = 5.0
                try:
                    ra = resp.json().get("retry_after")
                    if ra:
                        retry_after = float(ra)
                except Exception:
                    pass
                log.warning("Lolka HTTP %s, повтор через %.1f с (попытка %d/3)", resp.status_code, retry_after, attempt + 1)
                time.sleep(retry_after)
                continue
            resp.raise_for_status()
            return
        except Exception as e:
            last_exc = e
            log.warning("Ошибка отправки в Лолку (попытка %d/3): %s", attempt + 1, e)
            if attempt < 2:
                time.sleep(5)
    if last_exc:
        raise last_exc


def main():
    log.info("Запуск скрипта парсера JoyReactor...")

    if not WEBHOOK_URL:
        log.error("Секрет LOLKA_WEBHOOK_URL не задан! Останавливаюсь.")
        sys.exit(1)

    session = build_session()
    history = load_history()

    if os.path.exists(COOKIES_FILE):
        log.info("Файл cookies.txt найден (размер: %d байт).", os.path.getsize(COOKIES_FILE))
    else:
        log.warning("Файл cookies.txt не найден!")

    log.info("Ищем Топ-%d лучших YouTube-видео за 14 дней на JoyReactor (postPager ALL, %d стр. × %d тегов)...",
             TOP_COUNT, PAGES_PER_TAG, len(YOUTUBE_SEARCH_TAGS))
    candidates = fetch_best_youtube_posts(session, history)
    log.info("Найдено подходящих постов: %d", len(candidates))

    sent_count = 0
    for item in candidates:
        if sent_count >= TOP_COUNT:
            break

        post_id = item["id"]
        raw_file = f"raw_{post_id}.mp4"
        final_file = f"final_{post_id}.mp4"
        thumb_file = f"thumb_{post_id}.jpg"
        medal = get_medal_info(sent_count)

        try:
            # FIX: логируем yt_id, чтобы видеть, что скачивается
            log.info("[%d/%d] Обрабатываем пост %s (yt_id=%s, рейтинг +%.0f)...",
                     sent_count + 1, TOP_COUNT, post_id, item["yt_id"], item["rating"])
            yt_meta = fetch_youtube_metadata_fast(item["yt_id"])
            raw_title = yt_meta.get("title") or item["title"]
            ru_title = translate_to_russian(raw_title)

            ok, duration, yt_desc = download_youtube_video(item["yt_id"], raw_file)

            if not ok:
                log.warning("Пост %s пропущен (длительность > %d сек или YouTube не отдал видео).",
                            post_id, MAX_DURATION)
                continue

            has_thumb = download_youtube_thumbnail(item["yt_id"], thumb_file)
            prepare_video_for_lolka(raw_file, final_file, duration, thumb_file if has_thumb else None)
            final_size = os.path.getsize(final_file) / (1024 * 1024)

            if final_size > 24.5:
                log.warning("Пост %s слишком тяжелый после сжатия (%.2f МБ), пропускаем.",
                            post_id, final_size)
                continue

            ru_desc = build_russian_summary(
                yt_title=raw_title,
                ru_title=ru_title,
                jr_desc=item["desc"],
                yt_desc=yt_desc,
                channel=yt_meta.get("channel", ""),
                tags=item.get("tags", []),
            )

            channel_name = yt_meta.get("channel", "").strip()
            embed_title = f"🔗 {ru_title}"
            if channel_name:
                embed_title += f" ({channel_name})"

            divider = "─" * 48
            desc_lines = []
            if ru_desc:
                desc_lines.append(ru_desc)
            desc_lines.append(f"{medal['icon']} **{medal['place']} место**  •  👍 **+{item['rating']:.0f}**  •  🎬 Видео")
            desc_lines.append(divider)

            payload = {
                "username": medal["sender"],
                "avatar_url": get_base_url() + "/favicon.ico",
                "embeds": [
                    {
                        "title": embed_title[:250],
                        "url": item["jr_url"],
                        "color": medal["color"],
                        "description": "\n".join(desc_lines),
                    }
                ],
            }

            send_video_to_lolka(final_file, payload)
            log.info("Пост %s успешно отправлен в Лолку (%.2f МБ)!", post_id, final_size)

            history.append({"id": post_id, "yt_id": item["yt_id"]})
            save_history(history)
            sent_count += 1
            time.sleep(5)

        except Exception as e:
            log.error("Ошибка при обработке поста %s: %s", post_id, e)
        finally:
            for f in (raw_file, final_file, thumb_file,
                      f"temp_cover_{final_file}",
                      "ffmpeg2pass-0.log", "ffmpeg2pass-0.log.mbtree"):
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except Exception:
                        pass

    log.info("Готово! Всего отправлено видео за запуск: %d", sent_count)


if __name__ == "__main__":
    main()
