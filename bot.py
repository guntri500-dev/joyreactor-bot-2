import os
import re
import json
import time
import glob
import random
import shutil
import logging
import subprocess
import requests
from curl_cffi import requests as cffi_requests
from bs4 import BeautifulSoup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)

LOLKA_WEBHOOK_URL = os.environ.get("LOLKA_WEBHOOK_URL", "").strip()
JR_COOKIES = os.environ.get("JR_COOKIES", "").strip()
CATBOX_USERHASH = os.environ.get("CATBOX_USERHASH", "").strip()

POSTED_IDS_FILE = "posted_ids.json"
COOKIES_TXT_FILE = "cookies.txt"
WORK_DIR = "temp_media"

MAX_POSTS_PER_RUN = 12
MAX_FILE_SIZE_MB = 195
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

BASE_URLS = [
    "https://joyreactor.cc/tag/YouTube/best",
    "https://joyreactor.cc/tag/YouTube"
]


def load_posted_ids():
    if not os.path.exists(POSTED_IDS_FILE):
        return set()
    try:
        with open(POSTED_IDS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(str(x) for x in data)
    except Exception as e:
        logging.warning(f"Не удалось прочитать {POSTED_IDS_FILE}: {e}")
        return set()


def save_posted_ids(posted_ids):
    try:
        with open(POSTED_IDS_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(list(posted_ids)), f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.error(f"Ошибка сохранения {POSTED_IDS_FILE}: {e}")


def parse_cookies_dict(raw_cookies):
    cookies = {}
    if not raw_cookies:
        return cookies

    if raw_cookies.lstrip().startswith("# Netscape HTTP Cookie File") or "\t" in raw_cookies:
        for line in raw_cookies.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                k = re.sub(r"[\r\n\x00-\x1f]", "", parts[5]).strip()
                v = re.sub(r"[\r\n\x00-\x1f]", "", parts[6]).strip()
                if k and v:
                    cookies[k] = v
        return cookies

    clean_raw = re.sub(r"[\r\n\x00-\x1f]", "", raw_cookies)
    for item in clean_raw.split(";"):
        item = item.strip()
        if "=" in item:
            k, v = item.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k and v:
                cookies[k] = v
    return cookies


def write_netscape_cookies(raw_cookies, filepath):
    if not raw_cookies:
        return False
    if raw_cookies.lstrip().startswith("# Netscape HTTP Cookie File"):
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(raw_cookies)
        return True
    cookies = parse_cookies_dict(raw_cookies)
    if not cookies:
        return False
    lines = ["# Netscape HTTP Cookie File"]
    for k, v in cookies.items():
        lines.append(f".joyreactor.cc\tTRUE\t/\tFALSE\t2147483647\t{k}\t{v}")
    with open(filepath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return True


def fetch_joyreactor_posts(session):
    posts = []
    seen_in_run = set()

    for base_url in BASE_URLS:
        for page in range(1, 4):
            url = base_url if page == 1 else f"{base_url}/{page}"
            logging.info(f"Загружаем страницу: {url}")
            try:
                resp = session.get(url, timeout=30)
                if resp.status_code != 200:
                    logging.warning(f"HTTP {resp.status_code} при загрузке {url}")
                    continue
            except Exception as e:
                logging.warning(f"Ошибка запроса {url}: {e}")
                continue

            html = resp.text
            soup = BeautifulSoup(html, "html.parser")
            containers = soup.find_all("div", class_="postContainer")
            if not containers:
                containers = soup.find_all("div", id=re.compile(r"^postContainer\d+$"))

            if not containers:
                title_tag = soup.title.get_text(strip=True) if soup.title else "без заголовка"
                logging.warning(f"Контейнеры постов не найдены на {url} (title: {title_tag}, длина HTML: {len(html)})")

            for post in containers:
                post_id_raw = post.get("id", "")
                match_id = re.search(r"(\d+)", post_id_raw)
                if not match_id:
                    continue
                post_id = match_id.group(1)
                if post_id in seen_in_run:
                    continue

                yt_id = None
                for iframe in post.find_all("iframe"):
                    src = iframe.get("src", "") or iframe.get("data-src", "")
                    m = re.search(
                        r"(?:youtube\.com/(?:embed/|watch\?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})",
                        src
                    )
                    if m:
                        yt_id = m.group(1)
                        break

                if not yt_id:
                    for a in post.find_all("a", href=True):
                        href = a["href"]
                        m = re.search(
                            r"(?:youtube\.com/(?:watch\?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})",
                            href
                        )
                        if m:
                            yt_id = m.group(1)
                            break

                if not yt_id:
                    post_html = str(post)
                    m = re.search(
                        r"(?:youtube\.com/(?:embed/|watch\?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})",
                        post_html
                    )
                    if m:
                        yt_id = m.group(1)

                if not yt_id:
                    continue

                rating = 0.0
                rating_el = post.find(class_=re.compile(r"post_rating"))
                if rating_el:
                    r_text = rating_el.get_text(strip=True).replace(",", ".")
                    r_match = re.search(r"(-?\d+(?:\.\d+)?)", r_text)
                    if r_match:
                        try:
                            rating = float(r_match.group(1))
                        except ValueError:
                            rating = 0.0

                title_parts = []
                content_div = post.find("div", class_="post_content")
                if content_div:
                    for p in content_div.find_all(["p", "h1", "h2", "h3"]):
                        txt = p.get_text(" ", strip=True)
                        if txt:
                            title_parts.append(txt)
                title = " ".join(title_parts).strip()
                if len(title) > 250:
                    title = title[:247] + "..."

                tags = []
                tag_list = post.find("div", class_="taglist") or post.find("h2", class_="taglist")
                if tag_list:
                    for a in tag_list.find_all("a"):
                        t_txt = a.get_text(strip=True)
                        if t_txt and t_txt.lower() != "youtube":
                            tags.append(t_txt)

                seen_in_run.add(post_id)
                posts.append({
                    "post_id": post_id,
                    "yt_id": yt_id,
                    "rating": rating,
                    "title": title,
                    "tags": tags[:6],
                    "post_url": f"https://joyreactor.cc/post/{post_id}"
                })

            time.sleep(1.5)

    # Фолбэк через GraphQL API JoyReactor, если HTML вернул SPA-оболочку без postContainer
    if not posts:
        logging.info("Пробуем получить посты через GraphQL API JoyReactor...")
        gql_posts = fetch_joyreactor_graphql(session)
        posts.extend(gql_posts)

    posts.sort(key=lambda x: x["rating"], reverse=True)
    return posts


def fetch_joyreactor_graphql(session):
    results = []
    seen = set()
    gql_url = "https://api.joyreactor.cc/graphql"
    query = """
    query TagPage($name: String!, $page: Int, $type: PostLineType) {
      tag(name: $name) {
        postPager(type: $type) {
          posts(page: $page) {
            id
            rating
            text
            tags { name }
            attributes {
              __typename
              ... on AttributeEmbed { value type }
              ... on AttributePicture { image { id } }
            }
          }
        }
      }
    }
    """
    headers = {
        "Content-Type": "application/json",
        "Origin": "https://joyreactor.cc",
        "Referer": "https://joyreactor.cc/tag/YouTube/best"
    }

    for line_type in ["BEST", "NEW"]:
        for page in range(1, 4):
            payload = {
                "query": query,
                "variables": {"name": "YouTube", "page": page, "type": line_type}
            }
            try:
                resp = session.post(gql_url, json=payload, headers=headers, timeout=30)
                if resp.status_code != 200:
                    logging.warning(f"GraphQL HTTP {resp.status_code} ({line_type}, стр. {page})")
                    continue
                data = resp.json()
                tag_data = (data.get("data") or {}).get("tag")
                if not tag_data:
                    continue
                raw_posts = ((tag_data.get("postPager") or {}).get("posts")) or []
                for p in raw_posts:
                    pid = str(p.get("id", ""))
                    if not pid or pid in seen:
                        continue
                    yt_id = None
                    for attr in (p.get("attributes") or []):
                        val = str(attr.get("value") or "")
                        m = re.search(
                            r"(?:youtube\.com/(?:embed/|watch\?v=|shorts/)|youtu\.be/|^)([A-Za-z0-9_-]{11})(?:$|[?&/"'])",
                            val
                        )
                        if m and ("youtube" in val.lower() or "youtu.be" in val.lower() or attr.get("type") == "YOUTUBE"):
                            yt_id = m.group(1)
                            break
                    if not yt_id:
                        txt_all = str(p.get("text") or "")
                        m = re.search(
                            r"(?:youtube\.com/(?:embed/|watch\?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})",
                            txt_all
                        )
                        if m:
                            yt_id = m.group(1)
                    if not yt_id:
                        continue

                    seen.add(pid)
                    title = re.sub(r"<[^>]+>", " ", str(p.get("text") or "")).strip()
                    title = re.sub(r"\s+", " ", title)
                    if len(title) > 250:
                        title = title[:247] + "..."
                    tags = [
                        t.get("name") for t in (p.get("tags") or [])
                        if t.get("name") and t.get("name").lower() != "youtube"
                    ][:6]
                    results.append({
                        "post_id": pid,
                        "yt_id": yt_id,
                        "rating": float(p.get("rating") or 0),
                        "title": title,
                        "tags": tags,
                        "post_url": f"https://joyreactor.cc/post/{pid}"
                    })
            except Exception as e:
                logging.warning(f"Ошибка GraphQL ({line_type}, стр. {page}): {e}")
            time.sleep(1.0)
    return results


def clean_work_dir():
    if os.path.exists(WORK_DIR):
        shutil.rmtree(WORK_DIR, ignore_errors=True)
    os.makedirs(WORK_DIR, exist_ok=True)


def download_video_adaptive(yt_id, has_cookies):
    yt_url = f"https://www.youtube.com/watch?v={yt_id}"
    qualities = [
        ("1080p", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"),
        ("720p",  "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]"),
        ("480p",  "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=480]+bestaudio/best[height<=480]")
    ]

    for label, fmt in qualities:
        clean_work_dir()
        out_tmpl = os.path.join(WORK_DIR, f"{yt_id}.%(ext)s")
        cookie_note = " (с куками)" if has_cookies else ""
        logging.info(f"Пробуем скачать {yt_id} в качестве {label}{cookie_note}...")

        cmd = [
            "yt-dlp",
            "--no-playlist",
            "--no-warnings",
            "-f", fmt,
            "--merge-output-format", "mp4",
            "--write-thumbnail",
            "--convert-thumbnails", "jpg",
            "-o", out_tmpl,
            yt_url
        ]
        if has_cookies and os.path.exists(COOKIES_TXT_FILE):
            cmd.extend(["--cookies", COOKIES_TXT_FILE])

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            logging.warning(f"Таймаут скачивания {yt_id} ({label})")
            continue

        mp4_files = glob.glob(os.path.join(WORK_DIR, f"{yt_id}*.mp4"))
        if not mp4_files:
            err_tail = (res.stderr or "").strip().splitlines()[-2:]
            logging.warning(f"Не удалось скачать {yt_id} в {label}: {' | '.join(err_tail)}")
            continue

        video_path = mp4_files[0]
        size_bytes = os.path.getsize(video_path)
        size_mb = size_bytes / (1024 * 1024)

        if size_bytes <= MAX_FILE_SIZE_BYTES:
            logging.info(f"Успех! Скачано в {label} ({size_mb:.2f} МБ <= {MAX_FILE_SIZE_MB} МБ).")
            jpg_files = glob.glob(os.path.join(WORK_DIR, f"{yt_id}*.jpg"))
            thumb_path = jpg_files[0] if jpg_files else None
            return video_path, thumb_path, label
        else:
            logging.warning(f"Файл в {label} слишком большой ({size_mb:.2f} МБ > {MAX_FILE_SIZE_MB} МБ). Понижаем качество...")

    logging.warning(f"Ролик {yt_id} превышает {MAX_FILE_SIZE_MB} МБ даже в 480p — пропускаем пост.")
    return None, None, None


def get_video_resolution(video_path):
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "csv=s=x:p=0",
        video_path
    ]
    try:
        out = subprocess.check_output(cmd, text=True, timeout=30).strip()
        if "x" in out:
            w, h = out.split("x")[:2]
            return int(w), int(h)
    except Exception:
        pass
    return None, None


def embed_thumbnail_intro(video_path, thumb_path):
    if not thumb_path or not os.path.exists(thumb_path):
        return video_path

    w, h = get_video_resolution(video_path)
    if not w or not h:
        return video_path

    final_path = os.path.join(WORK_DIR, "final_output.mp4")
    vf = (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,"
        f"setsar=1,fps=30,format=yuv420p"
    )
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-loop", "1", "-t", "1.5", "-i", thumb_path,
        "-f", "lavfi", "-t", "1.5", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-i", video_path,
        "-filter_complex",
        f"[0:v]{vf}[intro_v];"
        f"[2:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,"
        f"setsar=1,fps=30,format=yuv420p[main_v];"
        f"[intro_v][1:a][main_v][2:a]concat=n=2:v=1:a=1[outv][outa]",
        "-map", "[outv]", "-map", "[outa]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        final_path
    ]

    try:
        subprocess.run(cmd, check=True, timeout=900)
        if os.path.exists(final_path) and os.path.getsize(final_path) <= MAX_FILE_SIZE_BYTES:
            size_mb = os.path.getsize(final_path) / (1024 * 1024)
            logging.info(f"Обложка вклеена в исходном разрешении {w}x{h} ({size_mb:.2f} МБ)!")
            return final_path
    except Exception as e:
        logging.warning(f"Не удалось вклеить обложку (отправим оригинал): {e}")

    return video_path


def upload_to_catbox(filepath):
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://catbox.moe/",
        "Origin": "https://catbox.moe"
    }
    data = {"reqtype": "fileupload"}
    if CATBOX_USERHASH:
        data["userhash"] = CATBOX_USERHASH

    with open(filepath, "rb") as f:
        files = {"fileToUpload": (os.path.basename(filepath), f, "video/mp4")}
        resp = requests.post(
            "https://catbox.moe/user/api.php",
            data=data,
            files=files,
            headers=headers,
            timeout=300
        )

    if resp.status_code == 200 and resp.text.strip().startswith("https://"):
        return resp.text.strip()
    raise RuntimeError(f"Catbox HTTP {resp.status_code}: {resp.text.strip()[:120]}")


def upload_to_tmpfiles(filepath):
    headers = {"User-Agent": USER_AGENT}
    with open(filepath, "rb") as f:
        files = {"file": (os.path.basename(filepath), f, "video/mp4")}
        resp = requests.post(
            "https://tmpfiles.org/api/v1/upload",
            files=files,
            headers=headers,
            timeout=300
        )

    if resp.status_code == 200:
        payload = resp.json()
        raw_url = payload.get("data", {}).get("url", "")
        if raw_url.startswith("http"):
            direct_url = raw_url.replace("http://", "https://").replace(
                "tmpfiles.org/", "tmpfiles.org/dl/", 1
            )
            return direct_url
    raise RuntimeError(f"tmpfiles HTTP {resp.status_code}: {resp.text.strip()[:120]}")


def upload_to_0x0(filepath):
    headers = {"User-Agent": "curl/8.5.0"}
    with open(filepath, "rb") as f:
        files = {"file": (os.path.basename(filepath), f, "video/mp4")}
        resp = requests.post(
            "https://0x0.st",
            files=files,
            headers=headers,
            timeout=300
        )

    if resp.status_code == 200 and resp.text.strip().startswith("https://"):
        return resp.text.strip()
    raise RuntimeError(f"0x0.st HTTP {resp.status_code}: {resp.text.strip()[:120]}")


def upload_video_cascade(filepath):
    size_mb = os.path.getsize(filepath) / (1024 * 1024)
    uploaders = [
        ("Catbox.moe", upload_to_catbox),
        ("tmpfiles.org", upload_to_tmpfiles),
        ("0x0.st", upload_to_0x0)
    ]

    last_err = None
    for name, func in uploaders:
        for attempt in range(1, 3):
            logging.info(f"Загружаем файл ({size_mb:.2f} МБ) на {name} (попытка {attempt}/2)...")
            try:
                url = func(filepath)
                logging.info(f"Файл успешно загружен на {name}: {url}")
                return url
            except Exception as e:
                last_err = e
                logging.warning(f"Ошибка загрузки на {name} (попытка {attempt}/2): {e}")
                if "HTTP 412" in str(e) or "HTTP 403" in str(e):
                    break
                time.sleep(3)

    raise RuntimeError(f"Не удалось загрузить файл ни на один хостинг. Последняя ошибка: {last_err}")


def send_to_lolka(post, video_url, quality_label):
    if not LOLKA_WEBHOOK_URL:
        raise RuntimeError("Не задан LOLKA_WEBHOOK_URL")

    lines = []
    if post["title"]:
        lines.append(f"**{post['title']}**")

    meta = [f"📺 {quality_label}", f"⭐ +{int(post['rating'])}", f"🔗 [Пост на JoyReactor](<{post['post_url']}>)"]
    lines.append(" | ".join(meta))

    if post["tags"]:
        tags_str = " ".join(f"#{t.replace(' ', '_')}" for t in post["tags"])
        lines.append(tags_str)

    lines.append(video_url)
    content = "\n".join(lines)

    resp = requests.post(
        LOLKA_WEBHOOK_URL,
        json={"content": content},
        timeout=30
    )
    if resp.status_code not in (200, 204):
        raise RuntimeError(f"Lolka Webhook HTTP {resp.status_code}: {resp.text[:200]}")


def main():
    if not LOLKA_WEBHOOK_URL:
        logging.error("Переменная окружения LOLKA_WEBHOOK_URL не задана!")
        return

    posted_ids = load_posted_ids()
    logging.info(f"В базе уже {len(posted_ids)} отправленных постов.")

    session = cffi_requests.Session(impersonate="chrome")
    cookies_dict = parse_cookies_dict(JR_COOKIES)
    if cookies_dict:
        session.cookies.update(cookies_dict)

    has_cookies_txt = write_netscape_cookies(JR_COOKIES, COOKIES_TXT_FILE)

    all_posts = fetch_joyreactor_posts(session)
    new_posts = [p for p in all_posts if p["post_id"] not in posted_ids]
    logging.info(f"Найдено новых постов с YouTube: {len(new_posts)}. Берем топ-{MAX_POSTS_PER_RUN}.")

    sent_count = 0
    for idx, post in enumerate(new_posts[:MAX_POSTS_PER_RUN], start=1):
        post_id = post["post_id"]
        yt_id = post["yt_id"]
        logging.info(f"[{idx}/{MAX_POSTS_PER_RUN}] Обрабатываем пост {post_id} (yt_id={yt_id}, рейтинг +{int(post['rating'])})...")

        try:
            video_path, thumb_path, quality_label = download_video_adaptive(yt_id, has_cookies_txt)
            if not video_path:
                posted_ids.add(post_id)
                save_posted_ids(posted_ids)
                continue

            ready_path = embed_thumbnail_intro(video_path, thumb_path)
            video_url = upload_video_cascade(ready_path)
            send_to_lolka(post, video_url, quality_label)

            posted_ids.add(post_id)
            save_posted_ids(posted_ids)
            sent_count += 1
            logging.info(f"Пост {post_id} успешно отправлен в Лолку!")

            if idx < MAX_POSTS_PER_RUN:
                pause = random.randint(8, 15)
                time.sleep(pause)

        except Exception as e:
            logging.error(f"Ошибка при обработке поста {post_id}: {e}")
        finally:
            clean_work_dir()

    logging.info(f"Готово! Успешно отправлено роликов: {sent_count}.")


if __name__ == "__main__":
    main()
