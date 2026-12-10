"""Record a narrated showcase video of the running app.

Drives the installed Google Chrome headless over the DevTools protocol (no
Playwright download), records a screencast of scripted scenes, narrates each
scene, and muxes both with ffmpeg. Captions, the cursor and click rings are
drawn inside the page, so they need no ffmpeg text filters.

    python -m scripts.showcase scenes.json -o demo/showcase.mp4
    python -m scripts.showcase scenes.json -o out.mp4 --tts "python tts.py af_heart"

Narration uses macOS `say` unless `--tts` names a command; it is called as
`<command> <output.wav> <text>` and must write a WAV file (any local
text-to-speech, such as Kokoro, fits).

A scenes file is a list of scenes; each has `narration` (spoken), an optional
`caption` (on-screen title; defaults to none) and `steps`:

    {"goto": "http://localhost:3000/runs/<id>"}
    {"wait_text": "Round 3", "timeout": 20}
    {"click_text": "Approve"}               # first visible button/link/tab
    {"click": "[data-id='Finch HR']"}       # any CSS selector
    {"type": {"selector": "textarea", "text": "Why did you post?"}}
    {"key": "Enter"}
    {"scroll": 600}                          # pixels, smooth
    {"pause": 2.5}
    {"card": {"title": "SimuFish", "subtitle": "..."}}   # full-screen title card

A scene lasts as long as its steps or its narration, whichever is longer, plus
a short breath. Requires the API and web servers to be running.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import html
import json
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import websockets

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
#: The page is laid out at WIDTH x HEIGHT and captured at SCALE, so text stays
#: the size a person sees while the video is 1920 pixels wide.
WIDTH, HEIGHT = 1440, 900
SCALE = 4 / 3
OUT_W, OUT_H = round(WIDTH * SCALE), round(HEIGHT * SCALE)
VOICE = "Samantha"
BREATH = 0.7

CAPTION_JS = """
(text) => {
  let el = document.getElementById('__showcase_caption');
  if (!text) { if (el) el.remove(); return; }
  if (!el) {
    el = document.createElement('div');
    el.id = '__showcase_caption';
    el.style.cssText = `position:fixed;left:50%;bottom:28px;transform:translateX(-50%);
      z-index:2147483647;pointer-events:none;max-width:78%;padding:11px 20px;
      border-radius:8px;background:#0b0b0b;color:#f2f2f2;
      font:500 19px/1.35 ui-sans-serif,system-ui,-apple-system,sans-serif;
      text-align:center;border:1px solid rgba(255,255,255,.16)`;
    document.body.appendChild(el);
  }
  el.textContent = text;
}
"""

#: A visible cursor: headless Chrome draws none, and a viewer needs to see
#: what is being clicked. It glides to the target, rings, then clicks.
POINTER_JS = """
async (hit) => {
  hit.scrollIntoView({block: 'center', behavior: 'smooth'});
  await new Promise(r => setTimeout(r, 450));
  const r = hit.getBoundingClientRect();
  const x = r.left + Math.min(r.width / 2, 60), y = r.top + r.height / 2;
  let c = document.getElementById('__showcase_cursor');
  if (!c) {
    c = document.createElement('div');
    c.id = '__showcase_cursor';
    c.style.cssText = `position:fixed;left:0;top:0;width:16px;height:16px;margin:-8px 0 0 -8px;
      border-radius:50%;background:#fff;border:2px solid #111;z-index:2147483647;
      pointer-events:none;transition:transform .55s cubic-bezier(.3,.7,.2,1)`;
    c.style.transform = `translate(${innerWidth / 2}px, ${innerHeight / 2}px)`;
    document.body.appendChild(c);
    await new Promise(r => setTimeout(r, 30));
  }
  c.style.transform = `translate(${x}px, ${y}px)`;
  await new Promise(r => setTimeout(r, 600));
  const ring = document.createElement('div');
  ring.style.cssText = `position:fixed;left:${x - 18}px;top:${y - 18}px;width:36px;height:36px;
    border-radius:50%;border:2px solid #e0457b;z-index:2147483646;pointer-events:none;
    transition:transform .45s ease-out,opacity .45s ease-out`;
  document.body.appendChild(ring);
  requestAnimationFrame(() => { ring.style.transform = 'scale(1.8)'; ring.style.opacity = '0'; });
  setTimeout(() => ring.remove(), 500);
  hit.click();
  return true;
}
"""

CLICK_TEXT_JS = (
    """
async (text) => {
  const wanted = text.trim().toLowerCase();
  const nodes = [...document.querySelectorAll('button,a,[role=tab],[role=button],summary')];
  const visible = (n) => {
    const r = n.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const hit = nodes.find(n => visible(n) && n.innerText.trim().toLowerCase() === wanted)
           || nodes.find(n => visible(n) && n.innerText.trim().toLowerCase().includes(wanted));
  if (!hit) return false;
  return await ("""
    + POINTER_JS
    + """)(hit);
}
"""
)

CLICK_JS = (
    """
async (selector) => {
  const hit = document.querySelector(selector);
  if (!hit) return false;
  return await ("""
    + POINTER_JS
    + """)(hit);
}
"""
)


def card_url(title: str, subtitle: str = "", kicker: str = "") -> str:
    page = f"""<!doctype html><html><head><meta charset="utf-8"></head>
    <body style="margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
    background:#0a0a0a;color:#f5f5f5;font-family:ui-sans-serif,system-ui,-apple-system,sans-serif">
    <div style="position:fixed;top:36px;left:44px;display:flex;align-items:center;gap:12px;
    font:600 15px ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.3em">
    <span style="width:12px;height:12px;background:#f5f5f5;border-radius:2px"></span>SIMUFISH</div>
    <div style="max-width:1100px;padding:40px">
    <div style="font:500 15px ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.22em;
    text-transform:uppercase;color:#8a8a8a;margin-bottom:26px">{html.escape(kicker)}</div>
    <div style="font-size:80px;font-weight:650;letter-spacing:-.03em;line-height:1.02">
    {html.escape(title)}</div>
    <div style="font-size:27px;color:#a3a3a3;margin-top:26px;line-height:1.45;max-width:900px">
    {html.escape(subtitle)}</div></div></body></html>"""
    return "data:text/html;base64," + base64.b64encode(page.encode()).decode()


class CDP:
    """The smallest useful DevTools client: commands, plus one event handler."""

    def __init__(self, socket: Any) -> None:
        self.socket, self.next_id = socket, 0
        self.pending: dict[int, asyncio.Future[Any]] = {}
        self.handlers: dict[str, Any] = {}
        self.tasks: set[asyncio.Task[Any]] = set()
        self.reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        async for raw in self.socket:
            message = json.loads(raw)
            if "id" in message and message["id"] in self.pending:
                future = self.pending.pop(message["id"])
                if "error" in message:
                    future.set_exception(RuntimeError(message["error"]))
                else:
                    future.set_result(message.get("result", {}))
            elif (handler := self.handlers.get(message.get("method", ""))) is not None:
                # A handler that sends a command waits for a reply only this
                # reader delivers; awaiting it here would deadlock.
                task = asyncio.create_task(handler(message["params"]))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)

    async def send(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.next_id += 1
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.pending[self.next_id] = future
        await self.socket.send(
            json.dumps({"id": self.next_id, "method": method, "params": params or {}})
        )
        return await asyncio.wait_for(future, 60)

    async def call(self, function: str, *args: Any) -> Any:
        result = await self.send(
            "Runtime.evaluate",
            {
                "expression": f"({function})(...{json.dumps(list(args))})",
                "awaitPromise": True,
                "returnByValue": True,
            },
        )
        return result.get("result", {}).get("value")


@dataclass
class Recording:
    frames: list[tuple[float, Path]] = field(default_factory=list)
    #: (start, end) of each scene. Anything between scenes (a `prepare` step,
    #: a page loading) is left out of the video.
    spans: list[tuple[float, float]] = field(default_factory=list)


async def page_text(cdp: CDP) -> str:
    return str(await cdp.call("() => document.body ? document.body.innerText : ''") or "")


async def run_step(cdp: CDP, step: dict[str, Any]) -> None:
    if "goto" in step:
        await cdp.send("Page.navigate", {"url": step["goto"]})
        await asyncio.sleep(step.get("settle", 1.5))
    elif "card" in step:
        card = step["card"]
        await cdp.send(
            "Page.navigate",
            {"url": card_url(card["title"], card.get("subtitle", ""), card.get("kicker", ""))},
        )
        await asyncio.sleep(0.4)
    elif "wait_text" in step:
        deadline = asyncio.get_running_loop().time() + step.get("timeout", 20)
        while step["wait_text"] not in await page_text(cdp):
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError(f"text not found: {step['wait_text']!r}")
            await asyncio.sleep(0.25)
    elif "click_text" in step:
        if not await cdp.call(CLICK_TEXT_JS, step["click_text"]):
            raise LookupError(f"nothing clickable says {step['click_text']!r}")
        await asyncio.sleep(step.get("settle", 1.2))
    elif "click" in step:
        if not await cdp.call(CLICK_JS, step["click"]):
            raise LookupError(f"no element matches {step['click']!r}")
        await asyncio.sleep(step.get("settle", 1.2))
    elif "type" in step:
        target = step["type"]
        await cdp.call("(s) => document.querySelector(s).focus()", target["selector"])
        for char in target["text"]:
            await cdp.send("Input.insertText", {"text": char})
            await asyncio.sleep(target.get("delay", 0.03))
    elif "key" in step:
        for kind in ("keyDown", "keyUp"):
            await cdp.send(
                "Input.dispatchKeyEvent",
                {
                    "type": kind,
                    "key": step["key"],
                    "code": step["key"],
                    "windowsVirtualKeyCode": 13,
                },
            )
    elif "scroll" in step:
        await cdp.call(
            "(y) => { const m = document.querySelector('main') || document.scrollingElement;"
            " (m.scrollHeight > m.clientHeight ? m : document.scrollingElement)"
            ".scrollBy({top: y, behavior: 'smooth'}); }",
            step["scroll"],
        )
        await asyncio.sleep(step.get("settle", 1.2))
    elif "eval" in step:
        await cdp.call(f"() => {{ {step['eval']} }}")
    elif "pause" in step:
        await asyncio.sleep(step["pause"])
    else:
        raise ValueError(f"unknown step {step}")


def narrate(text: str, path: Path, tts: str | None = None) -> float:
    if tts:
        subprocess.run([*shlex.split(tts), str(path), text], check=True, capture_output=True)
    else:
        subprocess.run(
            ["say", "-v", VOICE, "-r", "182", "--data-format=LEI16@24000", "-o", str(path), text],
            check=True,
        )
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(probe.stdout.strip())


def launch_chrome(work: Path, port: int) -> tuple[subprocess.Popen[bytes], str]:
    """Start headless Chrome and return it with its first page's DevTools URL."""
    chrome = subprocess.Popen(
        [
            CHROME,
            "--headless=new",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={work / 'profile'}",
            f"--window-size={WIDTH},{HEIGHT}",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            "--no-first-run",
            "--autoplay-policy=no-user-gesture-required",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(300):  # a cold Chrome profile can take several seconds
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list") as response:
                pages = [p for p in json.load(response) if p["type"] == "page"]
            if pages:
                return chrome, str(pages[0]["webSocketDebuggerUrl"])
        except OSError:
            pass
        time.sleep(0.1)
    chrome.terminate()
    raise RuntimeError("Chrome did not expose a DevTools page")


async def record(
    scenes: list[dict[str, Any]], work: Path, url: str, tts: str | None = None
) -> Recording:
    recording = Recording()
    # All narration first: synthesis blocks, and between scenes it froze the
    # screen and left seconds of silence in the video.
    durations = []
    for index, scene in enumerate(scenes):
        durations.append(narrate(scene["narration"], work / f"scene{index:02d}.wav", tts))
        print(f"narrated {index + 1}/{len(scenes)}: {durations[-1]:.1f}s")
    async with websockets.connect(url, max_size=None) as socket:
        cdp = CDP(socket)
        await cdp.send("Page.enable")
        await cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": WIDTH, "height": HEIGHT, "deviceScaleFactor": SCALE, "mobile": False},
        )
        frames = work / "frames"
        frames.mkdir()
        loop = asyncio.get_running_loop()

        async def on_frame(params: dict[str, Any]) -> None:
            path = frames / f"{len(recording.frames):06d}.jpg"
            path.write_bytes(base64.b64decode(params["data"]))
            recording.frames.append((loop.time(), path))
            await cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})

        cdp.handlers["Page.screencastFrame"] = on_frame
        # Keep the caption across navigations within a scene.
        caption: dict[str, str] = {"text": ""}

        async def on_load(_: dict[str, Any]) -> None:
            if caption["text"]:
                await cdp.call(CAPTION_JS, caption["text"])

        cdp.handlers["Page.loadEventFired"] = on_load
        await cdp.send(
            "Page.startScreencast",
            {"format": "jpeg", "quality": 90, "maxWidth": OUT_W, "maxHeight": OUT_H},
        )
        for index, scene in enumerate(scenes):
            spoken = durations[index]
            # Off the record: navigation and waiting that a viewer should not sit through.
            for step in scene.get("prepare", []):
                await run_step(cdp, step)
            caption["text"] = scene.get("caption", "")
            # The new caption from the first frame, not after the scene's steps.
            await cdp.call(CAPTION_JS, caption["text"])
            await cdp.call("() => document.body && (document.body.dataset.t = Date.now())")
            await asyncio.sleep(0.15)
            start = loop.time()
            for step in scene["steps"]:
                await run_step(cdp, step)
                if caption["text"] and "goto" in step:
                    await cdp.call(CAPTION_JS, caption["text"])
            if caption["text"]:
                await cdp.call(CAPTION_JS, caption["text"])
            # A static screen emits no frames; nudge one so the scene has a tail.
            await cdp.call("() => document.body && (document.body.dataset.t = Date.now())")
            remaining = spoken + BREATH - (loop.time() - start)
            if remaining > 0:
                await asyncio.sleep(remaining)
            recording.spans.append((start, loop.time()))
            print(f"scene {index + 1}/{len(scenes)}: {loop.time() - start:.1f}s")
        await cdp.send("Page.stopScreencast")
        cdp.reader.cancel()
    return recording


FPS = 30


def resample(
    frames: list[tuple[float, Path]], spans: list[tuple[float, float]]
) -> list[tuple[Path, int]]:
    """Captured frames → (frame, how many output frames it is shown for).

    The screencast delivers frames in bursts, often well under 1/30 s apart,
    and fed to ffmpeg's concat demuxer with per-image durations the video
    outran its narration by a third. This puts the capture on a fixed 30 fps
    clock instead, scene by scene: each output frame shows the newest capture
    at or before its moment, and time between scenes is skipped.
    """
    ordered = sorted(frames, key=lambda f: f[0])
    runs: list[tuple[Path, int]] = []
    index = 0
    for start, end in spans:
        for tick in range(max(1, round((end - start) * FPS))):
            moment = start + tick / FPS
            while index + 1 < len(ordered) and ordered[index + 1][0] <= moment:
                index += 1
            path = ordered[index][1]
            if runs and runs[-1][0] == path:
                runs[-1] = (path, runs[-1][1] + 1)
            else:
                runs.append((path, 1))
    return runs


def mux(recording: Recording, work: Path, scenes: int, output: Path) -> None:
    # One symlink per output frame: an image sequence at a fixed rate has an
    # exact length, which the concat demuxer's per-image durations did not.
    sequence = work / "sequence"
    sequence.mkdir()
    tick = 0
    for path, count in resample(recording.frames, recording.spans):
        for _ in range(count):
            (sequence / f"{tick:06d}.jpg").symlink_to(path)
            tick += 1
    inputs, filters = [], []
    for index in range(scenes):
        inputs += ["-i", str(work / f"scene{index:02d}.wav")]
        # Each scene's audio starts where its span starts on the joined timeline.
        offset = sum(round((e - s) * FPS) for s, e in recording.spans[:index]) / FPS
        delay = int(offset * 1000)
        filters.append(f"[{index + 1}:a]adelay={delay}|{delay}[a{index}]")
    mix = "".join(f"[a{i}]" for i in range(scenes))
    # Speech loudness for online video: -16 LUFS integrated, -1.5 dBTP peaks.
    filters.append(
        f"{mix}amix=inputs={scenes}:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11,apad[audio]"
    )
    # Screencast frames can differ in size between pages; libx264 needs one even size.
    filters.append(
        f"[0:v]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=decrease,"
        f"pad={OUT_W}:{OUT_H}:(ow-iw)/2:(oh-ih)/2:color=0x0a0a0a,setsar=1,"
        f"fps={FPS},format=yuv420p[video]"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-framerate", str(FPS), "-i", str(sequence / "%06d.jpg"),
            *inputs,
            "-filter_complex", ";".join(filters),
            "-map", "[video]", "-map", "[audio]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-shortest",
            "-movflags", "+faststart",
            str(output),
        ],
        check=True,
    )  # fmt: skip


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("scenes", type=Path)
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=9333)
    parser.add_argument("--keep", action="store_true", help="keep the frames directory")
    parser.add_argument("--tts", help="narration command, called as <cmd> <out.wav> <text>")
    parser.add_argument("--only", help="record only these scene indexes, e.g. 4,5 (a pilot)")
    args = parser.parse_args()
    scenes = json.loads(args.scenes.read_text())
    if args.only:
        scenes = [scenes[int(i)] for i in args.only.split(",")]
    work = Path(tempfile.mkdtemp(prefix="showcase-"))
    try:
        chrome, url = launch_chrome(work, args.port)
        try:
            recording = asyncio.run(record(scenes, work, url, args.tts))
        finally:
            chrome.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                chrome.wait(5)
        mux(recording, work, len(scenes), args.output)
        print(f"wrote {args.output}")
    finally:
        if args.keep:
            print(f"frames kept in {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    cli()
