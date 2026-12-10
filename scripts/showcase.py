"""Record a narrated showcase video of the running app.

Drives the installed Google Chrome headless over the DevTools protocol (no
Playwright download), records a screencast of scripted scenes, narrates each
scene with macOS `say`, and muxes both with ffmpeg. Captions are drawn inside
the page, so they need no ffmpeg text filters.

    python -m scripts.showcase scenes.json -o demo/showcase.mp4

A scenes file is a list of scenes; each has `narration` (spoken), an optional
`caption` (on-screen title; defaults to none) and `steps`:

    {"goto": "http://localhost:3000/runs/<id>"}
    {"wait_text": "Round 3", "timeout": 20}
    {"click_text": "Approve"}               # first visible button/link/tab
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
WIDTH, HEIGHT = 1440, 900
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
      z-index:2147483647;pointer-events:none;max-width:78%;padding:12px 22px;
      border-radius:14px;background:rgba(10,10,14,.82);color:#fff;
      font:600 22px/1.35 ui-sans-serif,system-ui,-apple-system,sans-serif;
      box-shadow:0 8px 30px rgba(0,0,0,.35);text-align:center;
      border:1px solid rgba(255,255,255,.12);backdrop-filter:blur(6px)`;
    document.body.appendChild(el);
  }
  el.textContent = text;
}
"""

CLICK_TEXT_JS = """
(text) => {
  const wanted = text.trim().toLowerCase();
  const nodes = [...document.querySelectorAll('button,a,[role=tab],[role=button],summary')];
  const visible = (n) => {
    const r = n.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const hit = nodes.find(n => visible(n) && n.innerText.trim().toLowerCase() === wanted)
           || nodes.find(n => visible(n) && n.innerText.trim().toLowerCase().includes(wanted));
  if (!hit) return false;
  hit.scrollIntoView({block: 'center', behavior: 'smooth'});
  setTimeout(() => hit.click(), 450);
  return true;
}
"""


def card_url(title: str, subtitle: str = "", kicker: str = "") -> str:
    page = f"""<!doctype html><html><head><meta charset="utf-8"></head>
    <body style="margin:0;height:100vh;display:flex;
    align-items:center;justify-content:center;background:radial-gradient(1200px 600px at 30% 20%,
    #1d2a4a,#07080c);color:#fff;font-family:ui-sans-serif,system-ui,-apple-system,sans-serif">
    <div style="text-align:center;max-width:1100px;padding:40px">
    <div style="letter-spacing:.3em;text-transform:uppercase;color:#8fb3ff;font-size:18px;
    margin-bottom:18px">{html.escape(kicker)}</div>
    <div style="font-size:76px;font-weight:800;letter-spacing:-.02em">{html.escape(title)}</div>
    <div style="font-size:30px;color:#c8d1e6;margin-top:22px;line-height:1.4">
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
    marks: list[float] = field(default_factory=list)  # scene start times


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
    elif "type" in step:
        target = step["type"]
        await cdp.call("(s) => document.querySelector(s).focus()", target["selector"])
        for char in target["text"]:
            await cdp.send("Input.insertText", {"text": char})
            await asyncio.sleep(0.03)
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


def narrate(text: str, path: Path) -> float:
    subprocess.run(["say", "-v", VOICE, "-r", "182", "-o", str(path), text], check=True)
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


async def record(scenes: list[dict[str, Any]], work: Path, url: str) -> Recording:
    recording = Recording()
    async with websockets.connect(url, max_size=None) as socket:
        cdp = CDP(socket)
        await cdp.send("Page.enable")
        await cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": WIDTH, "height": HEIGHT, "deviceScaleFactor": 1, "mobile": False},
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
            {"format": "jpeg", "quality": 88, "maxWidth": WIDTH, "maxHeight": HEIGHT},
        )
        for index, scene in enumerate(scenes):
            audio = work / f"scene{index:02d}.aiff"
            spoken = narrate(scene["narration"], audio)
            start = loop.time()
            recording.marks.append(start)
            caption["text"] = scene.get("caption", "")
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
            print(f"scene {index + 1}/{len(scenes)}: {loop.time() - start:.1f}s")
        recording.marks.append(loop.time())
        await cdp.send("Page.stopScreencast")
        cdp.reader.cancel()
    return recording


def mux(recording: Recording, work: Path, scenes: int, output: Path) -> None:
    origin = recording.marks[0]
    end = recording.marks[-1]
    frames = [(t, p) for t, p in recording.frames if t >= origin - 0.5]
    lines = []
    for (t, path), following in zip(frames, [*frames[1:], (end, None)], strict=True):
        lines += [f"file '{path}'", f"duration {max(following[0] - max(t, origin), 0.001):.4f}"]
    lines.append(f"file '{frames[-1][1]}'")
    (work / "frames.txt").write_text("\n".join(lines) + "\n")
    inputs, filters = [], []
    for index in range(scenes):
        inputs += ["-i", str(work / f"scene{index:02d}.aiff")]
        delay = int((recording.marks[index] - origin) * 1000)
        filters.append(f"[{index + 1}:a]adelay={delay}|{delay}[a{index}]")
    mix = "".join(f"[a{i}]" for i in range(scenes))
    filters.append(f"{mix}amix=inputs={scenes}:normalize=0,apad[audio]")
    # Screencast frames can differ in size between pages; libx264 needs one even size.
    filters.append(
        f"[0:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=0x0a0a0e,setsar=1,"
        "fps=30,format=yuv420p[video]"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "concat", "-safe", "0", "-i", str(work / "frames.txt"),
            *inputs,
            "-filter_complex", ";".join(filters),
            "-map", "[video]", "-map", "[audio]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-c:a", "aac", "-b:a", "160k", "-shortest",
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
    args = parser.parse_args()
    scenes = json.loads(args.scenes.read_text())
    work = Path(tempfile.mkdtemp(prefix="showcase-"))
    try:
        chrome, url = launch_chrome(work, args.port)
        try:
            recording = asyncio.run(record(scenes, work, url))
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
