import base64
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
import requests
import yt_dlp
from deep_translator import GoogleTranslator, MyMemoryTranslator

# === НАСТРОЙКИ ===
CHANNEL_URL = "https://youtube.com/@KinomanTrailers/videos"
POSTED_FILE = "posted_ids.json"
COOKIES_FILE = "cookies.txt"
WEBHOOK_URL = os.environ.get("LOLKA_WEBHOOK_URL")

MAX_DURATION = 600        # Максимум 10 минут
HARD_LIMIT_MB = 24.9      # Абсолютный потолок — никогда не превышаем
TARGET_SIZE_MB = 24.6     # Целимся сюда (запас 0.3 МБ под разброс 2-pass/VBV)
AUDIO_BITRATE_MONO = 32   # Моно AAC 32k ≈ стерео 64k по качеству
PLAYLIST_END = 30         # Сколько последних видео с канала смотреть
TOP_COUNT = 2             # FIX: строго 2 ролика за запуск
MAX_DAYS_BACK = 4         # «сегодня» + «вчера»
MAX_RETRY_OVERFLOW = 3    # Сколько раз пережимать, если вылезли за HARD_LIMIT_MB

# Сетевые настройки
FORCE_IPV4 = True         # Принудительно IPv4 (лечит "Network is unreachable")
DOWNLOAD_RETRIES = 3      # Сколько раз пробовать скачать одно видео
DOWNLOAD_RETRY_DELAY = 8  # Пауза между попытками скачивания, сек
# Прокси (если нужен): например "http://user:pass@host:port" или "socks5://host:port"
PROXY_URL = os.environ.get("YTDLP_PROXY", "")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("kinoman_bot")


# === ИСТОРИЯ ===
def load_posted_ids():
    if not os.path.exists(POSTED_FILE):
        return []
    with open(POSTED_FILE, "r", encoding="utf-8") as f:
        try:
            data = json.load(f)
            if isinstance(data, list):
                return data
            return []
        except json.JSONDecodeError:
            return []


def save_posted_ids(items):
    with open(POSTED_FILE, "w", encoding="utf-8") as f:
        json.dump(items[-1500:], f, ensure_ascii=False, separators=(",", ":"))


def build_seen_sets(posted):
    seen_ids = set()
    seen_yt = set()
    for x in posted:
        if isinstance(x, dict):
            if x.get("id"):
                seen_ids.add(str(x["id"]))
            if x.get("yt_id"):
                seen_yt.add(str(x["yt_id"]))
        else:
            seen_ids.add(str(x))
    return seen_ids, seen_yt


def _base_ydl_opts():
    """Общие опции yt-dlp: IPv4, прокси, куки."""
    opts = {
        "quiet": True,
        "no_warnings": True,
    }
    if FORCE_IPV4:
        opts["force_ipv4"] = True
    if PROXY_URL:
        opts["proxy"] = PROXY_URL
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 50:
        opts["cookiefile"] = COOKIES_FILE
    return opts


# === ПОИСК НОВЫХ ВИДЕО НА КАНАЛЕ ===
def find_new_videos(posted_ids):
    seen_ids, seen_yt = build_seen_sets(posted_ids)

    ydl_opts = _base_ydl_opts()
    ydl_opts.update({
        "extract_flat": True,
        "playlistend": PLAYLIST_END,
    })

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(CHANNEL_URL, download=False)
        entries = info.get("entries", []) or []

    today = datetime.now(timezone.utc).date()
    candidates = []

    for entry in entries:
        vid_id = entry.get("id")
        if not vid_id:
            continue
        if vid_id in seen_ids or vid_id in seen_yt:
            continue

        duration = float(entry.get("duration") or 0)
        if duration <= 0 or duration > MAX_DURATION:
            continue

        upload_date = entry.get("upload_date")
        if upload_date and len(str(upload_date)) == 8:
            try:
                dt = datetime.strptime(str(upload_date), "%Y%m%d").date()
                days_diff = (today - dt).days
                if days_diff > MAX_DAYS_BACK:
                    continue
            except Exception:
                pass

        title = entry.get("title") or "Trailer"
        view_count = int(entry.get("view_count") or 0)

        candidates.append({
            "id": vid_id,
            "yt_id": vid_id,
            "title": title,
            "duration": duration,
            "view_count": view_count,
            "upload_date": upload_date,
        })

    log.info("Найдено новых подходящих видео за %d дн.: %d", MAX_DAYS_BACK, len(candidates))
    return candidates


# === СКАЧИВАНИЕ ===
def _download_once(video_id, output_path):
    if os.path.exists(output_path):
        os.remove(output_path)

    query = f"https://www.youtube.com/watch?v={video_id}"
    ydl_opts = _base_ydl_opts()
    ydl_opts.update({
        "format": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
        "outtmpl": output_path,
        "merge_output_format": "mp4",
        "remote_components": ["ejs:github"],
        "noplaylist": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 30,
    })

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([query])


def download_video(video_id, output_path):
    """Скачивание с ретраями — лечит временные сетевые сбои."""
    last_exc = None
    for attempt in range(1, DOWNLOAD_RETRIES + 1):
        try:
            _download_once(video_id, output_path)
            if os.path.exists(output_path) and os.path.getsize(output_path) > 10000:
                return
            raise RuntimeError("Файл не создан или слишком мал")
        except Exception as e:
            last_exc = e
            log.warning("Скачивание %s: попытка %d/%d не удалась: %s",
                        video_id, attempt, DOWNLOAD_RETRIES, e)
            if attempt < DOWNLOAD_RETRIES:
                time.sleep(DOWNLOAD_RETRY_DELAY * attempt)
    raise last_exc if last_exc else RuntimeError("Не удалось скачать видео")


# === ПРЕВЬЮ ===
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
            "-crf", "18",
            "-movflags", "+faststart",
            output_path
        ])

        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 20000:
            log.info("Обложка вклеена (crf=18, eq) + кадр нормализован до 1280x720!")
            return
    except Exception as e:
        log.warning("Ошибка при вклейке обложки: %s", e)

    if video_path != output_path:
        os.rename(video_path, output_path)


# === СЖАТИЕ ===
def _encode_two_pass(input_path, output_path, duration, video_bitrate,
                     audio_bitrate, scale_filter):
    passlog_base = os.path.join(
        tempfile.gettempdir(),
        f"ffpass_{os.getpid()}_{int(time.time() * 1000)}"
    )

    pass1 = [
        "ffmpeg", "-y", "-i", input_path,
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-preset", "slow",
        "-b:v", f"{video_bitrate}k",
        "-vf", scale_filter,
        "-pass", "1", "-passlogfile", passlog_base,
        "-an", "-f", "null", os.devnull
    ]
    pass2 = [
        "ffmpeg", "-y", "-i", input_path,
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-preset", "slow",
        "-b:v", f"{video_bitrate}k",
        "-maxrate", f"{int(video_bitrate * 1.4)}k",
        "-bufsize", f"{video_bitrate * 2.8}k",
        "-vf", scale_filter,
        "-pass", "2", "-passlogfile", passlog_base,
        "-c:a", "aac", "-b:a", f"{audio_bitrate}k", "-ac", "1",
        "-movflags", "+faststart", output_path
    ]

    try:
        subprocess.run(pass1, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(pass2, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        for suffix in ("-0.log", "-0.log.mbtree"):
            p = passlog_base + suffix
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass

    return os.path.exists(output_path) and os.path.getsize(output_path) > 20000


def _normalize_audio_mono(input_path, output_path, audio_bitrate):
    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", f"{audio_bitrate}k", "-ac", "1",
        "-movflags", "+faststart", output_path
    ]
    subprocess.run(cmd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def prepare_video_for_lolka(input_path, output_path, duration, thumb_path=None):
    temp_with_cover = f"temp_cover_{os.path.basename(output_path)}"
    for f in (output_path, temp_with_cover):
        if os.path.exists(f):
            os.remove(f)

    prepend_thumbnail_frame(input_path, thumb_path, temp_with_cover)

    raw_size_mb = os.path.getsize(temp_with_cover) / (1024 * 1024)

    # --- Ветка 1: файл уже лёгкий — видео без пережатия, только аудио в моно ---
    if raw_size_mb <= TARGET_SIZE_MB:
        log.info(
            "Файл с превью весит %.2f МБ (<= %.2f МБ), видео без пережатия, аудио → моно %dk.",
            raw_size_mb, TARGET_SIZE_MB, AUDIO_BITRATE_MONO
        )
        _normalize_audio_mono(temp_with_cover, output_path, AUDIO_BITRATE_MONO)
        if os.path.exists(temp_with_cover):
            os.remove(temp_with_cover)
        if os.path.getsize(output_path) / (1024 * 1024) <= HARD_LIMIT_MB:
            return
        log.warning(
            "После нормализации аудио файл %.2f МБ > %.2f МБ — переходим к пережатию.",
            os.path.getsize(output_path) / (1024 * 1024), HARD_LIMIT_MB
        )

    # --- Ветка 2: 2-pass сжатие с гарантией не вылезти за HARD_LIMIT_MB ---
    scale_filter = "scale='min(1280,iw)':-2" if duration <= 240 else "scale='min(960,iw)':-2"

    current_target = TARGET_SIZE_MB
    for attempt in range(1, MAX_RETRY_OVERFLOW + 1):
        target_total_bitrate = (current_target * 8192) / max(duration, 1.0) * 0.97
        video_bitrate = max(int(target_total_bitrate - AUDIO_BITRATE_MONO), 180)

        log.info(
            "Попытка %d/%d: сжимаем в 2 прохода (цель %.2f МБ, видео %d kbps, аудио моно %dk)...",
            attempt, MAX_RETRY_OVERFLOW, current_target, video_bitrate, AUDIO_BITRATE_MONO
        )

        ok = _encode_two_pass(
            temp_with_cover, output_path, duration,
            video_bitrate, AUDIO_BITRATE_MONO, scale_filter
        )
        if not ok:
            raise RuntimeError("ffmpeg 2-pass не создал выходной файл")

        final_mb = os.path.getsize(output_path) / (1024 * 1024)
        log.info("Готово: %.2f МБ (видео ~%d kbps)", final_mb, video_bitrate)

        if final_mb <= HARD_LIMIT_MB:
            break

        overflow = final_mb - current_target
        current_target = max(current_target - overflow - 0.3, 5.0)
        log.warning(
            "Файл %.2f МБ > потолка %.2f МБ! Снижаем цель до %.2f МБ и пережимаем...",
            final_mb, HARD_LIMIT_MB, current_target
        )
    else:
        final_mb = os.path.getsize(output_path) / (1024 * 1024)
        if final_mb > HARD_LIMIT_MB:
            raise RuntimeError(
                f"Не удалось уложиться в {HARD_LIMIT_MB} МБ за {MAX_RETRY_OVERFLOW} попыток "
                f"(последний размер {final_mb:.2f} МБ)"
            )

    if os.path.exists(temp_with_cover):
        os.remove(temp_with_cover)


# === ПЕРЕВОД ===
def translate_title(title):
    try:
        return GoogleTranslator(source="auto", target="ru").translate(title)
    except Exception:
        try:
            return MyMemoryTranslator(source="en-GB", target="ru-RU").translate(title)
        except Exception as e:
            log.warning("Ошибка перевода: %s", e)
            return title


# === ОТПРАВКА ===
def send_to_lolka(video_path, caption):
    if not WEBHOOK_URL:
        raise ValueError("Не задан секрет LOLKA_WEBHOOK_URL")

    filename = "kinoman_video.mp4"
    payload = {
        "content": caption,
        "attachments": [
            {
                "id": 0,
                "filename": filename
            }
        ]
    }

    last_exc = None
    for attempt in range(3):
        try:
            with open(video_path, "rb") as f:
                files = {
                    "files[0]": (filename, f, "video/mp4")
                }
                response = requests.post(
                    WEBHOOK_URL,
                    data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                    files=files,
                    timeout=180
                )
            if response.status_code in (429, 500, 502, 503, 504):
                retry_after = 5.0
                try:
                    ra = response.json().get("retry_after")
                    if ra:
                        retry_after = float(ra)
                except Exception:
                    pass
                log.warning("Lolka HTTP %s, повтор через %.1f с (попытка %d/3)",
                            response.status_code, retry_after, attempt + 1)
                time.sleep(retry_after)
                continue
            response.raise_for_status()
            return
        except Exception as e:
            last_exc = e
            log.warning("Ошибка отправки в Лолку (попытка %d/3): %s", attempt + 1, e)
            if attempt < 2:
                time.sleep(5)
    if last_exc:
        raise last_exc


# === MAIN ===
def main():
    log.info("Запуск скрипта Kinoman Trailers...")

    if not WEBHOOK_URL:
        log.error("Секрет LOLKA_WEBHOOK_URL не задан! Останавливаюсь.")
        sys.exit(1)

    posted_ids = load_posted_ids()
    candidates = find_new_videos(posted_ids)

    if not candidates:
        log.info("Новых подходящих видео за %d дн. не найдено.", MAX_DAYS_BACK)
        return

    sent_count = 0
    for item in candidates:
        if sent_count >= TOP_COUNT:
            break

        vid_id = item["id"]
        raw_file = f"raw_{vid_id}.mp4"
        final_file = f"final_{vid_id}.mp4"
        thumb_file = f"thumb_{vid_id}.jpg"

        try:
            log.info("[%d/%d] Обрабатываем видео %s (yt_id=%s, длительность=%.0f сек)...",
                     sent_count + 1, TOP_COUNT, item["title"], vid_id, item["duration"])

            download_video(vid_id, raw_file)
            has_thumb = download_youtube_thumbnail(vid_id, thumb_file)
            prepare_video_for_lolka(raw_file, final_file, item["duration"],
                                    thumb_file if has_thumb else None)
            final_size = os.path.getsize(final_file) / (1024 * 1024)

            if final_size > HARD_LIMIT_MB:
                log.error("Видео %s всё ещё %.2f МБ > %.2f МБ — пропускаем.",
                          vid_id, final_size, HARD_LIMIT_MB)
                continue

            ru_title = translate_title(item["title"])
            caption = f"🎬 **{ru_title}**\n_{item['title']}_\n👁 Просмотры: {item['view_count']}"

            send_to_lolka(final_file, caption)
            log.info("Видео %s успешно отправлено в Лолку (%.2f МБ)!", vid_id, final_size)

            posted_ids.append({"id": vid_id, "yt_id": vid_id})
            save_posted_ids(posted_ids)
            sent_count += 1
            time.sleep(5)

        except Exception as e:
            log.error("Ошибка при обработке видео %s: %s", vid_id, e)
        finally:
            for f in (raw_file, final_file, thumb_file,
                      f"temp_cover_{final_file}"):
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except Exception:
                        pass

    log.info("Готово! Всего отправлено видео за запуск: %d", sent_count)


if __name__ == "__main__":
    main()
