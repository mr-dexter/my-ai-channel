"""Automated AI news poster for a Telegram channel.

Each run: read AI news RSS feeds, skip anything already posted, let a free
LLM (Gemini, falling back to Groq) pick the most interesting story and write
a short post, then publish it through the Telegram Bot API.

Standard library only, so it runs on GitHub Actions with no installs.
"""

import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

FEEDS = [
    "https://techcrunch.com/category/artificial-intelligence/feed/",
    "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
    "https://venturebeat.com/category/ai/feed/",
    "https://www.technologyreview.com/topic/artificial-intelligence/feed",
    "https://huggingface.co/blog/feed.xml",
    "https://blog.google/technology/ai/rss/",
    "https://openai.com/news/rss.xml",
    "https://hnrss.org/newest?q=AI+OR+LLM+OR+GPT+OR+Claude&points=150",
]

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "posted.json")
MAX_AGE_HOURS = int(os.getenv("MAX_AGE_HOURS", "48"))
LANGUAGE = os.getenv("POST_LANGUAGE", "English")
CHANNEL_SIGNATURE = os.getenv("CHANNEL_SIGNATURE", "")  # e.g. "@my_ai_channel"
DRY_RUN = os.getenv("DRY_RUN") == "1"
UA = {"User-Agent": "Mozilla/5.0 (compatible; ai-news-telegram-bot/1.0)"}


def http(url, data=None, headers=None, timeout=30):
    body = json.dumps(data).encode() if data is not None else None
    hdrs = dict(UA)
    if body is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def strip_tags(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_date(value):
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def local(tag):
    return tag.rsplit("}", 1)[-1]


IMG_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.I)


def feed_image(node):
    """Find a picture inside an RSS/Atom item (media tags, enclosure, or an <img>)."""
    best, best_w = None, -1
    for c in node.iter():
        tag = local(c.tag)
        url = c.get("url") or c.get("href")
        if tag in ("content", "thumbnail") and url and c.get("medium", "image") == "image":
            w = int(c.get("width") or 0)
            if w > best_w:
                best, best_w = url, w
        elif tag in ("enclosure", "link") and url and (c.get("type") or "").startswith("image"):
            best = best or url
    if best:
        return best
    for c in node.iter():
        m = IMG_RE.search(c.text or "")
        if m:
            return html.unescape(m.group(1))
    return None


OG_RE = re.compile(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)(?::src)?["\'][^>]*>', re.I)


def page_image(link):
    """Fall back to the article's own preview image (og:image)."""
    try:
        page = http(link, timeout=20)[:400000].decode("utf-8", errors="replace")
    except Exception as e:
        print(f"could not open article for image: {e}", file=sys.stderr)
        return None
    for tag in OG_RE.findall(page):
        m = re.search(r'content=["\']([^"\']+)["\']', tag, re.I)
        if m:
            return urllib.parse.urljoin(link, html.unescape(m.group(1)))
    return None


def generate_image(prompt):
    """Free AI picture: Pollinations (no key needed), then Gemini image model if allowed."""
    style = ", ultra detailed digital art, cinematic lighting, vibrant neon colors, 16:9, no text"
    seed = int(time.time()) % 100000
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt + style)
           + f"?width=1280&height=720&nologo=true&model=flux&seed={seed}")
    for attempt in range(2):
        try:
            data = http(url, timeout=150)
            if data[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"\xff\xd8\xff\xdb") or data[:3] == b"\xff\xd8\xff":
                return data
        except Exception as e:
            print(f"pollinations attempt {attempt + 1} failed: {e}", file=sys.stderr)
        time.sleep(5)
    key = os.getenv("GEMINI_API_KEY")
    if key:
        try:
            model = os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
            out = json.loads(http(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                {"contents": [{"parts": [{"text": "Create a wide 16:9 image: " + prompt + style}]}]},
                timeout=120))
            import base64
            for part in out["candidates"][0]["content"]["parts"]:
                if "inlineData" in part:
                    return base64.b64decode(part["inlineData"]["data"])
        except Exception as e:
            print(f"gemini image failed: {e}", file=sys.stderr)
    return None


FONT_PATHS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]


def make_cover(image_bytes, hook):
    """Crop to 1280x720 and stamp a bold headline on a dark gradient. Needs Pillow."""
    try:
        import io
        from PIL import Image, ImageDraw, ImageFont, ImageOps
    except ImportError:
        return image_bytes
    try:
        import io
        img = ImageOps.fit(Image.open(io.BytesIO(image_bytes)).convert("RGB"), (1280, 720))
        if hook:
            shade = Image.new("L", (1, 720))
            for y in range(720):
                shade.putpixel((0, y), int(max(0, (y - 300) / 420) ** 1.3 * 235))
            black = Image.new("RGB", img.size, (8, 4, 20))
            img = Image.composite(black, img, shade.resize(img.size))
            draw = ImageDraw.Draw(img)
            text = hook.upper().strip()
            size = 92
            while True:
                font = next((ImageFont.truetype(p, size) for p in FONT_PATHS if os.path.exists(p)), None) \
                    or ImageFont.load_default(size=size)
                words, lines, line = text.split(), [], ""
                for w in words:
                    trial = f"{line} {w}".strip()
                    if draw.textlength(trial, font=font) > 1160 and line:
                        lines.append(line)
                        line = w
                    else:
                        line = trial
                lines.append(line)
                if len(lines) <= 2 or size <= 56:
                    break
                size -= 8
            y = 690 - len(lines) * (size + 12)
            draw.rectangle([60, y - 22, 200, y - 12], fill=(255, 62, 201))
            for ln in lines:
                draw.text((60, y), ln, font=font, fill=(255, 255, 255),
                          stroke_width=4, stroke_fill=(0, 0, 0))
                y += size + 12
            if CHANNEL_SIGNATURE:
                small = next((ImageFont.truetype(p, 30) for p in FONT_PATHS if os.path.exists(p)), None) \
                    or ImageFont.load_default(size=30)
                draw.text((1220, 40), CHANNEL_SIGNATURE, font=small, fill=(255, 255, 255),
                          anchor="ra", stroke_width=3, stroke_fill=(0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=90)
        return buf.getvalue()
    except Exception as e:
        print(f"cover overlay failed: {e}", file=sys.stderr)
        return image_bytes


def download(url):
    try:
        data = http(url, timeout=30)
        return data if len(data) > 5000 else None
    except Exception as e:
        print(f"image download failed: {e}", file=sys.stderr)
        return None


def read_feed(url):
    """Return items as dicts with title, link, summary, published, source."""
    root = ET.fromstring(http(url))
    source = urllib.parse.urlparse(url).netloc.replace("www.", "")
    items = []
    for node in root.iter():
        if local(node.tag) not in ("item", "entry"):
            continue
        fields = {local(c.tag): c for c in node}
        link = ""
        if "link" in fields:
            link = (fields["link"].text or "").strip() or fields["link"].get("href", "")
        for c in node:  # Atom may have several <link>, prefer rel=alternate
            if local(c.tag) == "link" and c.get("rel", "alternate") == "alternate" and c.get("href"):
                link = c.get("href")
                break
        image = feed_image(node)
        summary = ""
        for key in ("description", "summary", "content", "encoded"):
            if key in fields and (fields[key].text or "").strip():
                summary = strip_tags(fields[key].text)
                break
        date = None
        for key in ("pubDate", "published", "updated", "date"):
            if key in fields:
                date = parse_date(fields[key].text)
                if date:
                    break
        title = strip_tags(fields["title"].text) if "title" in fields else ""
        if title and link:
            items.append({"title": title, "link": link, "summary": summary[:800],
                          "published": date, "source": source, "image": image})
    return items


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"posted": []}


def save_state(state):
    state["posted"] = state["posted"][-500:]
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1)


def normalize(link):
    p = urllib.parse.urlparse(link)
    return f"{p.netloc.replace('www.', '')}{p.path.rstrip('/')}"


def collect_candidates(posted):
    now = datetime.now(timezone.utc)
    seen_titles, candidates = set(), []
    for url in FEEDS:
        try:
            items = read_feed(url)
        except Exception as e:  # one broken feed should never stop the run
            print(f"feed failed: {url}: {e}", file=sys.stderr)
            continue
        for it in items:
            key = normalize(it["link"])
            tkey = it["title"].lower()[:60]
            if key in posted or tkey in seen_titles:
                continue
            if it["published"] and (now - it["published"]).total_seconds() > MAX_AGE_HOURS * 3600:
                continue
            seen_titles.add(tkey)
            candidates.append(it)
    candidates.sort(key=lambda i: i["published"] or now, reverse=True)
    return candidates[:25]


PROMPT = """You run a popular Telegram channel about AI news and trends.
From the candidate stories below, pick the ONE that is most interesting and
useful for a broad audience (big launches, major research, industry moves,
practical new tools). Avoid stories very similar to these recent posts:
{recent}

CRITICAL: Write the entire post and hook ONLY in {language}. Translate the story if needed. Do not use English words.:
- First line: a catchy headline with one fitting emoji at the start.
- 2 to 4 short sentences: what happened and why it matters.
- Optionally one line starting with "💡" giving a practical takeaway.
- Plain text only, no markdown, no hashtags, no links, under 600 characters.

Also create the cover picture for the post:
- "image_prompt": a vivid, eye-catching scene that shows what the story is about
  (cinematic, bold colors, dramatic lighting, futuristic). Describe objects and people,
  never ask for text, letters, logos or brand marks in the image. 1-2 sentences in English.
- "hook": 2 to 6 punchy words in {language} for a thumbnail headline, e.g. "GPT-6 IS HERE".

Answer ONLY with JSON:
{{"index": <number>, "post": "<text>", "image_prompt": "<text>", "hook": "<text>"}}

Candidates:
{items}"""


def build_prompt(candidates, recent):
    lines = [f"[{i}] {c['title']} ({c['source']}) - {c['summary'][:300]}"
             for i, c in enumerate(candidates)]
    return PROMPT.format(recent="\n".join(f"- {t}" for t in recent[-10:]) or "- none",
                         language=LANGUAGE, items="\n".join(lines))


def gemini_models(key):
    """Text models to try: an explicit GEMINI_MODEL, the 'latest' alias, then whatever
    flash models this key can actually use (model names change over time)."""
    names = [os.getenv("GEMINI_MODEL"), "gemini-flash-latest"]
    try:
        listed = json.loads(http(f"https://generativelanguage.googleapis.com/v1beta/models?key={key}&pageSize=200"))
        found = [m["name"].split("/", 1)[1] for m in listed.get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])
                 and "flash" in m["name"]
                 and not re.search(r"image|tts|audio|live|preview|exp|lite|thinking", m["name"])]
        names += sorted(found, reverse=True)
    except Exception as e:
        print(f"could not list gemini models: {e}", file=sys.stderr)
    names += ["gemini-2.5-flash", "gemini-2.0-flash"]
    return list(dict.fromkeys(n for n in names if n))


_GEMINI_MODEL = None


def ask_gemini(prompt):
    global _GEMINI_MODEL
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        return None
    data = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.7}}
    last = None
    for model in ([_GEMINI_MODEL] if _GEMINI_MODEL else gemini_models(key)):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
        try:
            out = json.loads(http(url, data, timeout=25))
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 404):  # model retired or not available to this key: try the next one
                print(f"gemini model {model} unavailable ({e.code})", file=sys.stderr)
                continue
            raise
        _GEMINI_MODEL = model
        print(f"using gemini model {model}", file=sys.stderr)
        return out["candidates"][0]["content"]["parts"][0]["text"]
    raise last or RuntimeError("no gemini model available")


def ask_groq(prompt):
    key = os.getenv("GROQ_API_KEY")
    if not key:
        return None
    data = {"model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"}, "temperature": 0.7}
    out = json.loads(http("https://api.groq.com/openai/v1/chat/completions", data,
                          headers={"Authorization": f"Bearer {key}"}, timeout=60))
    return out["choices"][0]["message"]["content"]

def translate_ru(text):
    try:
        url = "https://api.mymemory.translated.net/get?q=" + urllib.parse.quote(text) + "&langpair=en|ru"
        data = json.loads(http(url, timeout=15))
        if data.get("responseStatus") == 200:
            return data["responseData"]["translatedText"]
    except Exception:
        pass
    return text
        
def write_post(candidates, recent):
    prompt = build_prompt(candidates, recent)
    for name, fn in (("groq", ask_groq), ("gemini", ask_gemini)):
        for attempt in range(2):
            try:
                raw = fn(prompt)
                if raw is None:
                    break
                match = re.search(r"\{.*\}", raw, re.S)
                result = json.loads(match.group(0) if match else raw)
                idx = int(result["index"])
                if 0 <= idx < len(candidates) and result.get("post", "").strip():
                    return candidates[idx], result["post"].strip(), result
            except Exception as e:
                print(f"{name} attempt {attempt + 1} failed: {e}", file=sys.stderr)
                time.sleep(3)
    # No LLM available: post the newest story as-is so the channel never goes quiet.
    # No LLM available: translate newest story so the channel stays in Russian.
    c = candidates[0]
    title_ru = translate_ru(c["title"])
    summary = c["summary"][:400].rsplit(" ", 1)[0] + "…" if len(c["summary"]) > 400 else c["summary"]
    summary_ru = translate_ru(summary)
    hook_ru = " ".join(title_ru.split()[:6]).upper()
    return c, f"🤖 {title_ru}\n\n{summary_ru}", {"hook": hook_ru, "image_prompt": c["title"]}


def telegram(method, data):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        out = json.loads(http(f"https://api.telegram.org/bot{token}/{method}", data))
    except urllib.error.HTTPError as e:
        return {"ok": False, "description": f"{e.code}: {e.read().decode(errors='replace')}"}
    return out


def telegram_upload(method, fields, file_field, file_bytes):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    boundary = f"----bot{int(time.time() * 1000)}"
    parts = []
    for k, v in fields.items():
        v = json.dumps(v) if isinstance(v, (dict, list)) else str(v)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="cover.jpg"\r\n'
                 f'Content-Type: image/jpeg\r\n\r\n'.encode() + file_bytes + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=b"".join(parts),
                                 headers={**UA, "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return {"ok": False, "description": f"{e.code}: {e.read().decode(errors='replace')}"}


def send_telegram(text, link, cover, image_url):
    chat = os.environ["TELEGRAM_CHANNEL_ID"]
    body = html.escape(text)
    if CHANNEL_SIGNATURE:
        body += f"\n\n{html.escape(CHANNEL_SIGNATURE)}"
    btn_text = "📖 Читать полностью" if LANGUAGE.lower() in ("russian", "русский") else "📖 Read full article"
    button = {"inline_keyboard": [[{"text": btn_text, "url": link}]]}
    photo = {"chat_id": chat, "caption": body, "parse_mode": "HTML", "reply_markup": button}
    if len(body) <= 1024:  # photo captions are limited to 1024 characters
        if cover:
            out = telegram_upload("sendPhoto", photo, "photo", cover)
            if out.get("ok"):
                return
            print(f"cover upload failed ({out.get('description')})", file=sys.stderr)
        if image_url:
            out = telegram("sendPhoto", {**photo, "photo": image_url})
            if out.get("ok"):
                return
            print(f"photo url failed ({out.get('description')})", file=sys.stderr)
    out = telegram("sendMessage", {"chat_id": chat, "text": body, "parse_mode": "HTML",
                                   "reply_markup": button,
                                   "link_preview_options": {"url": link, "prefer_large_media": True,
                                                            "show_above_text": True}})
    if not out.get("ok"):
        raise SystemExit(f"Telegram error: {out}")


def main():
    state = load_state()
    posted = set(state["posted"])
    candidates = collect_candidates(posted)
    if not candidates:
        print("No new stories found; nothing posted.")
        return
    story, text, extra = write_post(candidates, state.get("recent_titles", []))
    image_url = story.get("image") or page_image(story["link"])
    hook = extra.get("hook") or " ".join(story["title"].split()[:6])
    base = generate_image(extra.get("image_prompt") or story["title"])
    print(f"AI picture: {'yes' if base else 'no, using article image'}", file=sys.stderr)
    if not base and image_url:
        base = download(image_url)
    cover = make_cover(base, hook) if base else None
    print(f"Chosen: {story['title']}\n{story['link']}\nHook: {hook}\n"
          f"Image prompt: {extra.get('image_prompt')}\n\n{text}\n")
    if DRY_RUN:
        if cover:
            with open("preview_cover.jpg", "wb") as f:
                f.write(cover)
            print("Saved preview_cover.jpg")
        print("DRY_RUN=1, not sending.")
        return
    send_telegram(text, story["link"], cover, image_url)
    state["posted"].append(normalize(story["link"]))
    state["recent_titles"] = (state.get("recent_titles", []) + [story["title"]])[-20:]
    save_state(state)
    print("Posted.")


if __name__ == "__main__":
    main()
