"""Daily anime/gaming Short: news -> script -> voice -> video -> upload."""
import asyncio, json, os, random, re, subprocess, textwrap, time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

FEEDS = [
    "https://www.animenewsnetwork.com/all/rss.xml?ann-edition=w",
    "https://www.gamespot.com/feeds/game-news/",
    "https://www.polygon.com/rss/index.xml",
]
MODEL = os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite"
VOICE = os.getenv("VOICE") or "en-US-GuyNeural"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
HISTORY = Path("history.json")
OUT = Path("build")


def fetch_news(used):
    items = []
    for url in FEEDS:
        try:
            r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            found = []
            for node in ET.fromstring(r.content).iter():
                if node.tag.split("}")[-1] not in ("item", "entry"):
                    continue
                f = {c.tag.split("}")[-1]: c for c in node}
                title = (f["title"].text or "").strip()
                link = (f["link"].text or f["link"].get("href") or "").strip()
                body = f.get("description", f.get("summary", f.get("content")))
                text = re.sub("<[^>]+>", " ", (body.text or "") if body is not None else "")
                if link and link not in used:
                    found.append({"title": title, "link": link, "summary": text[:1200]})
            items += found[:8]
        except Exception as e:
            print(f"Feed failed: {url}: {e}")
    if not items:
        raise SystemExit("No new stories found.")
    random.shuffle(items)
    return items


def write_script(items):
    listing = "\n\n".join(f"[{i}] {x['title']}\n{x['summary']}" for i, x in enumerate(items))
    prompt = f"""You write YouTube Shorts for an anime and gaming channel.
Pick the ONE most interesting story below. Use ONLY facts stated in it; never invent.
Skip stories about crime, death, or adult content.
Write in your own words: a strong hook, the facts, a short original opinion, then a question.
5 to 8 sentences, 70 to 110 words in total.
Return JSON: {{"index": int, "title": str (max 80 chars), "sentences": [str],
"description": str, "tags": [str]}}

STORIES:
{listing}"""
    for attempt in range(4):
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
                headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                json={"contents": [{"parts": [{"text": prompt}]}],
                      "generationConfig": {"responseMimeType": "application/json"}},
                timeout=90)
            r.raise_for_status()
            data = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
            data["source"] = items[data["index"]]["link"]
            assert data["sentences"] and data["title"]
            return data
        except Exception as e:
            print(f"Script attempt {attempt + 1} failed: {e}")
            time.sleep(20 * (attempt + 1))
    raise SystemExit("Could not write a script.")


async def speak(text, path):
    import edge_tts
    await edge_tts.Communicate(text, VOICE, rate="+8%").save(str(path))


def draw(sentence, header, hue, path):
    img = Image.new("RGB", (1080, 1920))
    d = ImageDraw.Draw(img)
    for y in range(1920):
        t = y / 1919
        d.line([(0, y), (1080, y)],
               fill=tuple(int(a * (1 - t) + b * t) for a, b in zip(hue, (10, 10, 24))))
    small = ImageFont.truetype(FONT, 44)
    big = ImageFont.truetype(FONT, 72)
    d.multiline_text((540, 300), textwrap.fill(header, 30), font=small,
                     fill=(255, 214, 10), anchor="ma", align="center", spacing=12)
    d.multiline_text((540, 900), textwrap.fill(sentence, 20), font=big, fill="white",
                     anchor="mm", align="center", spacing=24,
                     stroke_width=5, stroke_fill="black")
    img.save(path)


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


def make_video(data):
    OUT.mkdir(exist_ok=True)
    hue = random.choice([(120, 30, 160), (20, 90, 170), (170, 40, 60), (15, 120, 100)])
    parts = []
    for i, sentence in enumerate(data["sentences"]):
        audio, image, clip = OUT / f"{i}.mp3", OUT / f"{i}.png", OUT / f"{i}.mp4"
        asyncio.run(speak(sentence, audio))
        draw(sentence, data["title"], hue, image)
        ffmpeg("-loop", 1, "-framerate", 30, "-i", image, "-i", audio,
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
               "-ar", 44100, "-shortest", clip)
        parts.append(f"file '{clip.name}'")
    (OUT / "list.txt").write_text("\n".join(parts))
    video = OUT / "short.mp4"
    ffmpeg("-f", "concat", "-safe", 0, "-i", OUT / "list.txt", "-c", "copy", video)
    return video


def upload(video, data):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    creds = Credentials(
        None, refresh_token=os.environ["YT_REFRESH_TOKEN"],
        client_id=os.environ["YT_CLIENT_ID"], client_secret=os.environ["YT_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token")
    body = {
        "snippet": {
            "title": data["title"][:90].replace("<", "").replace(">", "") + " #Shorts",
            "description": f"{data.get('description', '')}\n\nSource: {data['source']}"
                           .replace("<", "").replace(">", ""),
            "tags": data.get("tags", [])[:10],
            "categoryId": "20",
        },
        "status": {"privacyStatus": os.getenv("PRIVACY") or "public",
                   "selfDeclaredMadeForKids": False},
    }
    result = build("youtube", "v3", credentials=creds).videos().insert(
        part="snippet,status", body=body,
        media_body=MediaFileUpload(str(video), resumable=True)).execute()
    print("Uploaded: https://youtube.com/shorts/" + result["id"])


if __name__ == "__main__":
    used = json.loads(HISTORY.read_text()) if HISTORY.exists() else []
    data = write_script(fetch_news(set(used)))
    upload(make_video(data), data)
    HISTORY.write_text(json.dumps((used + [data["source"]])[-500:], indent=1))
