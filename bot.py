import asyncio, base64, datetime, json, os, re, subprocess, textwrap
from pathlib import Path

import edge_tts
import requests

CF_ACCOUNT = os.getenv("CF_ACCOUNT_ID")
CF_TOKEN = os.getenv("CF_API_TOKEN")
BUFFER_KEY = os.getenv("BUFFER_API_KEY")
DRY_RUN = os.getenv("DRY_RUN", "true") == "true"

# සිංහල video ඕනේ නම්: LANGUAGE="Sinhala", VOICE="si-LK-ThiliniNeural", FONT="Noto Sans Sinhala"
LANGUAGE = os.getenv("LANGUAGE_NAME", "English")
VOICE = os.getenv("VOICE", "en-US-AriaNeural")
FONT = os.getenv("FONT", "DejaVu Sans")

LLM = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
IMG = "@cf/black-forest-labs/flux-1-schnell"
OUT = Path("out")
HISTORY = Path("history.json")


def cf(model, payload):
    r = requests.post(
        f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT}/ai/run/{model}",
        headers={"Authorization": f"Bearer {CF_TOKEN}"}, json=payload, timeout=180)
    if not r.ok:
        raise RuntimeError(f"Cloudflare {r.status_code}: {r.text[:500]}")
    return r.json()["result"]


# ---------- 1. Recipe ----------
def make_recipe(history):
    prompt = f"""Pick one popular, easy, safe home recipe that is NOT in this list: {history[-100:]}.
Write a 30-second vertical video script in {LANGUAGE}.
Return ONLY JSON:
{{"dish": "English dish name",
 "title": "catchy title under 80 characters",
 "caption": "short post text with 4 hashtags",
 "scenes": [{{"say": "narration, max 12 words", "image": "English prompt for a food photo of this step"}}]}}
Exactly 6 scenes. Scene 1 is a hook showing the finished dish. Include real quantities.
Meat, eggs and seafood must be fully cooked."""
    for _ in range(3):
        res = cf(LLM, {"messages": [{"role": "user", "content": prompt}],
                       "max_tokens": 1500, "temperature": 0.8})
        raw = res.get("response")
        try:
            data = raw if isinstance(raw, dict) else json.loads(re.search(r"\{.*\}", raw, re.S).group())
            assert len(data["scenes"]) == 6 and data["dish"] not in history
            assert all(s["say"] and s["image"] for s in data["scenes"])
            assert data["title"] and data["caption"]
            return data
        except Exception as e:
            print("Bad recipe JSON, retrying:", e)
    raise RuntimeError("Recipe generation failed")


# ---------- 2. Images + voice ----------
def make_image(prompt, path):
    res = cf(IMG, {"prompt": f"{prompt}, professional food photography, close-up, warm light, no text", "steps": 4})
    path.write_bytes(base64.b64decode(res["image"]))


def make_voice(text, path):
    asyncio.run(edge_tts.Communicate(text, VOICE, rate="+8%").save(str(path)))


# ---------- 3. Video ----------
def run(*args):
    subprocess.run(args, check=True, cwd=OUT)


def duration(name):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "csv=p=0", name], cwd=OUT)
    return float(out)


def write_ass(name, text, secs):
    body = r"\N".join(textwrap.wrap(text.replace("{", "").replace("}", ""), 24))
    (OUT / name).write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, Bold, BorderStyle, Outline, Alignment, MarginL, MarginR, MarginV
Style: C,{FONT},64,&H00FFFFFF,&H00000000,1,1,5,2,70,70,330

[Events]
Format: Layer, Start, End, Style, Text
Dialogue: 0,0:00:00.00,0:00:{secs:05.2f},C,{body}
""", encoding="utf-8")


def make_scene(i):
    secs = duration(f"v{i}.mp3") + 0.25
    frames = int(secs * 30) + 1
    graph = (
        "[0:v]split[a][b];"
        "[a]scale=1920:1920,crop=1080:1920,boxblur=30:2,eq=brightness=-0.15[bg];"
        f"[b]scale=2160:2160,zoompan=z='1+0.12*on/{frames}':x='iw/2-(iw/zoom/2)':"
        f"y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1080:fps=30[fg];"
        f"[bg][fg]overlay=0:360,ass=s{i}.ass,format=yuv420p[v];"
        "[1:a]apad[au]")
    write_ass(f"s{i}.ass", SCENES[i]["say"], secs)
    run("ffmpeg", "-y", "-loglevel", "error", "-i", f"i{i}.jpg", "-i", f"v{i}.mp3",
        "-filter_complex", graph, "-map", "[v]", "-map", "[au]", "-t", f"{secs:.2f}",
        "-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", f"c{i}.mp4")


def join():
    (OUT / "list.txt").write_text("".join(f"file 'c{i}.mp4'\n" for i in range(len(SCENES))))
    run("ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "list.txt",
        "-c", "copy", "-movflags", "+faststart", "final.mp4")


# ---------- 4. Buffer ----------
def gql(query, variables=None):
    r = requests.post("https://api.buffer.com", headers={"Authorization": f"Bearer {BUFFER_KEY}"},
                      json={"query": query, "variables": variables or {}}, timeout=60)
    body = r.json()
    if not r.ok or body.get("errors"):
        raise RuntimeError(f"Buffer: {body}")
    return body["data"]


def upload(org_id, path):
    b64 = lambda s: base64.b64encode(s.encode()).decode()
    data = path.read_bytes()
    r = requests.post("https://uploads.buffer.com/uploads", data=data, timeout=300, headers={
        "Authorization": f"Bearer {BUFFER_KEY}", "Tus-Resumable": "1.0.0",
        "Content-Type": "application/offset+octet-stream", "Upload-Length": str(len(data)),
        "Upload-Metadata": f"filename {b64(path.name)},organizationId {b64(org_id)}"})
    if not r.ok:
        raise RuntimeError(f"Upload {r.status_code}: {r.text}")
    return r.json()["id"]


def post_all(recipe):
    org = gql("query { account { organizations { id } } }")["account"]["organizations"][0]["id"]
    channels = gql("query($i: ChannelsInput!) { channels(input: $i) { id service } }",
                   {"i": {"organizationId": org}})["channels"]
    asset = upload(org, OUT / "final.mp4")
    meta = {
        "youtube": {"title": recipe["title"][:100], "categoryId": "26", "type": "short",
                    "privacy": "public", "madeForKids": False, "isAiGenerated": True},
        "tiktok": {"isAiGenerated": True},
        "facebook": {"type": "reel", "isAiGenerated": True},
    }
    failed = []
    done = 0
    for ch in channels:
        service = ch["service"]
        if service not in meta:
            continue
        query = """mutation($i: CreatePostInput!) { createPost(input: $i) {
            ... on PostActionSuccess { post { id } }
            ... on MutationError { message } } }"""
        try:
            res = gql(query, {"i": {
                "channelId": ch["id"], "text": recipe["caption"], "schedulingType": "automatic",
                "mode": "addToQueue", "assets": [{"video": {"id": asset}}],
                "metadata": {service: meta[service]}}})["createPost"]
            if "message" in res:
                raise RuntimeError(res["message"])
            done += 1
            print("Queued:", service)
        except Exception as e:
            failed.append(f"{service}: {e}")
    return done, failed


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    history = json.loads(HISTORY.read_text()) if HISTORY.exists() else []
    recipe = make_recipe(history)
    SCENES = recipe["scenes"]
    print(json.dumps(recipe, ensure_ascii=False, indent=2))
    for i, scene in enumerate(SCENES):
        make_image(scene["image"], OUT / f"i{i}.jpg")
        make_voice(scene["say"], OUT / f"v{i}.mp3")
        make_scene(i)
    join()
    print(f"Video length: {duration('final.mp4'):.1f}s")

    if DRY_RUN:
        print("DRY_RUN: not posting. Download the video from the run's Artifacts.")
    else:
        done, failed = post_all(recipe)
        if done:
            HISTORY.write_text(json.dumps(history + [recipe["dish"]], ensure_ascii=False, indent=1))
        if failed or not done:
            raise SystemExit(f"Posting problems: {failed or 'no matching channels'}")
