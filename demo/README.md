# Demo assets

**Bundles.** Each `*.bundle.json.gz` here is a finished run exported with
`python -m scripts.bundle export <run_id> -o demo/<name>.bundle.json.gz`.
Gzip keeps a bundle under the repo's 512 KB file limit (this one: 1.15 MB →
158 KB); uncompressed `*.bundle.json` files are imported too.
`make demo` imports them (idempotently) after seeding the demo scenarios, so a
fresh stack shows finished runs without a single model call. Only the
`.bundle.json[.gz]` suffixes are imported; other JSON here is not a run.

A bundle is tied to the schema revision it was exported at; after a migration,
re-export it from a migrated database (`make demo` reports a mismatch).

`hr-tech-entrant-india.bundle.json.gz` is a live 8-round, 16-agent run of the
"AI HR-tech entrant, India" scenario (Groq `gpt-oss-20b`; 120,341 tokens,
87 calls, $0.0373). Every agent waited: with one model available, no proposal
cleared the evidence gate, and the reasons cite the data-residency circular.

**Showcase video.** `showcase.mp4` is not in git (it is 4.4 MB; publish it as
a release asset). It is a narrated walkthrough recorded from the
running app by `python -m scripts.showcase demo/showcase.scenes.json -o
demo/showcase.mp4` (headless Chrome over DevTools, macOS `say`, ffmpeg). Edit
the scenes file and re-record; it needs the API on :8000 and the web app on
:3000, and macOS.

**Walkthrough video.** `walkthrough.mp4` (3 minutes, 1920×1200, not in git:
publish it as a release asset) walks the redesigned interface end to end:
- creating a scenario;
- the build review;
- the world graph: selecting a node, following a link, the agents view;
- the live run with its console;
- an agent's memory;
- the run configuration.

Every shot is the running app, recorded from `walkthrough.scenes.json`. The
narration is Kokoro (`af_heart` voice, Apache-2.0 model), a local neural
text-to-speech model, so nothing is sent anywhere; there is no music. To
re-record, set Kokoro up as described in `scripts/kokoro_tts.py`, start the API
and the web app, then:

    python -m scripts.showcase demo/walkthrough.scenes.json -o demo/walkthrough.mp4 \
        --tts "$HOME/.cache/kokoro/venv/bin/python -I scripts/kokoro_tts.py"

The scenario typed in the first scene is really created; delete it afterwards.
A scene's `prepare` steps (navigating, waiting for content) run off the record,
so the video has no loading frames. `docs/assets/demo.gif` is the world-graph
segment (24 s at 5 fps, 800 px, under the repo's 512 KB file limit).
