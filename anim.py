import json, os, re, shutil
from pathlib import Path

from gradio_client import Client

import bot  # cf(), run(), duration(), post_all()

WORK = Path("work")          # clips dawas kihipayak thissema ithuru wenawa
PLAN = WORK / "plan.json"
STYLE = ("Cute 3D animation, vertical close-up, warm cozy kitchen, same wooden counter and same "
         "chef hands with white sleeves. {action}. Crisp ASMR cooking sounds. "
         "No speech, no music, no text.")


def make_plan(history):
    prompt = f"""Pick one easy, popular recipe NOT in this list: {history[-100:]}.
Return ONLY JSON: {{"dish": "...", "title": "under 80 characters", "caption": "short text with 4 hashtags",
"shots": ["..."]}}
Exactly 6 shots, in cooking order, the last one shows the finished dish. Each shot is one visible action
in English, naming the food, the utensil and the sound it makes."""
    for _ in range(3):
        raw = bot.cf(bot.LLM, {"messages": [{"role": "user", "content": prompt}], "max_tokens": 1000})["response"]
        try:
            p = raw if isinstance(raw, dict) else json.loads(re.search(r"\{.*\}", raw, re.S).group())
            assert len(p["shots"]) == 6 and p["dish"] and p["title"] and p["caption"]
            return p
        except Exception as e:
            print("Bad plan, retrying:", e)
    raise SystemExit("Plan failed")


WORK.mkdir(exist_ok=True)
bot.OUT.mkdir(exist_ok=True)
history = json.loads(bot.HISTORY.read_text()) if bot.HISTORY.exists() else []
plan = json.loads(PLAN.read_text()) if PLAN.exists() else make_plan(history)
PLAN.write_text(json.dumps(plan))
print(json.dumps(plan, indent=2))

client = None
for i, action in enumerate(plan["shots"]):
    clip = WORK / f"clip{i}.mp4"
    if clip.exists():
        continue
    try:
        client = client or Client("LEXEI/ltx-2-3-studio", token=os.environ["HF_TOKEN"])
        video, _ = client.predict(
            input_image=None, prompt=STYLE.format(action=action), duration=5,
            quality="Fast (768p)", aspect="9:16", enhance_prompt=False,
            seed=10, randomize_seed=True, api_name="/generate_video")
        shutil.copy(video["video"] if isinstance(video, dict) else video, clip)
        print("Clip ready:", i + 1)
    except Exception as e:
        print(f"Clip {i + 1} stopped: {e}")
        break

ready = len(list(WORK.glob("clip*.mp4")))
if ready < 6:
    print(f"{ready}/6 clips. Run again later (GPU quota).")
    raise SystemExit(0 if ready else 1)

for i in range(6):
    shutil.copy(WORK / f"clip{i}.mp4", bot.OUT / f"raw{i}.mp4")
    bot.run("ffmpeg", "-y", "-loglevel", "error", "-i", f"raw{i}.mp4", "-vf",
            "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30,format=yuv420p",
            "-c:v", "libx264", "-crf", "20", "-c:a", "aac", "-ar", "44100", "-ac", "2", f"c{i}.mp4")
(bot.OUT / "list.txt").write_text("".join(f"file 'c{i}.mp4'\n" for i in range(6)))
bot.run("ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "list.txt",
        "-c", "copy", "-movflags", "+faststart", "final.mp4")

if bot.DRY_RUN:
    print("DRY_RUN: video ready, not posted.")
else:
    done, failed = bot.post_all(plan)
    if done:  # ilanga video ekata aluth plan ekak
        bot.HISTORY.write_text(json.dumps(history + [plan["dish"]]))
        shutil.rmtree(WORK)
    if failed or not done:
        raise SystemExit(f"Posting problems: {failed or 'no matching channels'}")
