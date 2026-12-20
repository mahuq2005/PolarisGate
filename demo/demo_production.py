"""PolarisGate v2.5 — High-Quality Demo Video (Production Grade)
Approach:
  1. Per-scene narration via macOS say → AIFF clips
  2. Playwright screen capture @ 1280x800, 25 fps, VP9 .webm with event markers
  3. Marker-driven ffmpeg cut: each narration clip is paired with the recorded
     scene window from the timeline → H.264/AAC .mp4

The timeline-driven cut is intentional: the screen capture includes app/LLM
response waits and is longer than the narration. Using ffmpeg -shortest cuts
the ending (dashboard, audit, end card); build_demo_cut() instead joins the
relevant source windows to the narration durations.

Narration uses Kokoro-82M (voice af_heart, speed 1.1) when its Python
environment is available, and falls back to macOS say otherwise. Install
kokoro + soundfile in the Python you run this with to use the neural voice.

Usage: python3 demo/demo_production.py
Requires: Docker running (localhost:3001), Playwright, ffmpeg; macOS say
          or Kokoro for narration.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from playwright.sync_api import sync_playwright

BASE = "http://localhost:3001"
EMAIL = "admin@polarisgate.ai"
PASSWORD = "PolarisGateDemo2024!"
DEMO_DIR = os.path.dirname(os.path.abspath(__file__))
WEBM_PATH = os.path.join(DEMO_DIR, "demo_silent.webm")
AIFF_PATH = os.path.join(DEMO_DIR, "narration.aiff")
OUTPUT_MP4 = os.path.join(DEMO_DIR, "demo_polarisgate.mp4")
TIMELINE_PATH = os.path.join(DEMO_DIR, "demo_timeline.json")

# ── Narration voice ──────────────────────────────────────────────────
# Kokoro-82M is used when its Python environment is available (natural voice);
# otherwise the script falls back to macOS say.
KOKORO_VOICE = os.environ.get("POLARISGATE_VOICE", "af_heart")
KOKORO_SPEED = float(os.environ.get("POLARISGATE_VOICE_SPEED", "1.1"))
SAY_VOICE = os.environ.get("POLARISGATE_SAY_VOICE", "Samantha")
SAY_RATE = os.environ.get("POLARISGATE_SAY_RATE", "185")

# ── High-quality settings ────────────────────────────────────────────
VIEWPORT = {"width": 1280, "height": 800}
DEVICE_SCALE = 2  # Retina capture

# ── 9-Scene Narration Script ─────────────────────────────────────────
SCENES = [
    {
        "caption": "PolarisGate — Enterprise AI Safety Middleware",
        "narration": (
            "PolarisGate is an open-source enterprise AI safety middleware. "
            "It sits between your applications and any large language model provider, "
            "checking every prompt and response for safety — all within your own cloud infrastructure."
        ),
        "action": "brand_intro",
        "pause_after": 1000,
    },
    {
        "caption": "Self-hosted. Deploy in 2 minutes.",
        "narration": (
            "Deploy in two minutes with Docker Compose. Fourteen services, fully self-hosted. "
            "Your policies, guardrails, and audit trail stay in your infrastructure."
        ),
        "action": "login",
        "pause_after": 1500,
    },
    {
        "caption": "Governed Chat Portal — 11 LLM Providers",
        "narration": (
            "Here's the governed chat portal. Users select from eleven approved "
            "LLM providers — OpenAI, Anthropic, Gemini, Ollama, and more. "
            "Every message is checked by the safety pipeline before it reaches the model."
        ),
        "action": "goto_chat",
        "pause_after": 1500,
    },
    {
        "caption": "Chat with real-time guardrails on every prompt and response",
        "narration": (
            "Let's send a message through the chat. Watch the safety badges appear in real-time "
            "after the response — showing whether the content passed all guardrail checks."
        ),
        "action": "chat_safe",
        "pause_after": 3000,
    },
    {
        "caption": "PII Redaction — automatically mask sensitive data",
        "narration": (
            "Now let's test PII redaction. We'll type a message containing a social insurance number "
            "and an email address. PolarisGate automatically detects and redacts this sensitive data — "
            "showing the PII badge in real-time. PolarisGate redacts PII — not just detects it."
        ),
        "narration_parts": (
            "Now let's test PII redaction. We'll type a message containing a social insurance number "
            "and an email address.",
            "PolarisGate automatically detects and redacts this sensitive data — showing the PII badge "
            "in real-time. PolarisGate redacts PII — not just detects it.",
        ),
        "action": "chat_pii",
        "pause_after": 4000,
    },
    {
        "caption": "Prompt Injection Protection — 45+ detection patterns across graduated pipeline",
        "narration": (
            "PolarisGate's prompt injection protection uses a graduated pipeline — regex, BERT, and "
            "LLM judge — to catch jailbreak attempts like DAN before they reach any model. "
            "Forty-five plus detection patterns with configurable thresholds for your security needs."
        ),
        "action": "chat_safe2",
        "pause_after": 3000,
    },
    {
        "caption": "Dashboard — 7 summary tiles + Policies — 13 toggle switches",
        "narration": (
            "The dashboard gives you seven real-time summary tiles tracking every LLM interaction. "
            "Head over to policies and you'll find thirteen configurable safety rules, each with a "
            "toggle switch. Turn features on or off. Adjust thresholds. All in real time."
        ),
        "action": "dashboard_policies",
        "pause_after": 4000,
    },
    {
        "caption": "Immutable Audit Trail — compliance evidence",
        "narration": (
            "Every safety decision is recorded in an immutable audit trail. This is your compliance "
            "evidence — use it to support SOC two, GDPR, HIPAA, and ISO twenty-seven thousand and one "
            "requirements."
        ),
        "action": "compliance",
        "pause_after": 3000,
    },
    {
        "caption": "PolarisGate v2.5 — Open Source. Self-Hosted. Free.",
        "narration": (
            "PolarisGate is free and open source under Apache two point zero. "
            "Deploy in your own cloud. Use any LLM. Pay nothing. "
            "Get started at github dot com slash mahuq2005 slash PolarisGate."
        ),
        "action": "end_card",
        "pause_after": 5000,
    },
]

# ── Recording timeline ───────────────────────────────────────────────
TIMELINE = {}


def mark(name):
    """Record a wall-clock marker (seconds since the recording started)."""
    now = time.monotonic()
    if "_t0" not in TIMELINE:
        TIMELINE["_t0"] = now
    TIMELINE[name] = round(now - TIMELINE["_t0"], 3)
    print(f"    [timeline] {name}: {TIMELINE[name]:.2f}s", flush=True)


def scene_narration_parts(scene):
    """Return the narration text split into separately-timed audio parts."""
    return scene.get("narration_parts") or (scene["narration"],)


# ── Calculate total narration duration ───────────────────────────────
def estimate_duration(text, wpm=170):
    """Estimate speaking duration at given words-per-minute."""
    words = len(text.split())
    return (words / wpm) * 60  # seconds


_KOKORO_PIPELINE = None
_KOKORO_CHECKED = False


def _get_kokoro_pipeline():
    """Load Kokoro once; return None if it is not installed in this Python."""
    global _KOKORO_PIPELINE, _KOKORO_CHECKED
    if not _KOKORO_CHECKED:
        _KOKORO_CHECKED = True
        try:
            from kokoro import KPipeline
            print(f"Loading Kokoro narration voice: {KOKORO_VOICE} (speed {KOKORO_SPEED})")
            _KOKORO_PIPELINE = KPipeline(lang_code="a")
        except Exception as exc:
            print(
                f"Kokoro narration unavailable ({type(exc).__name__}: {exc}); "
                f"falling back to macOS say voice {SAY_VOICE}."
            )
    return _KOKORO_PIPELINE


def synthesize_narration(text, path):
    """Write one narration clip with Kokoro if available, else macOS say."""
    pipeline = _get_kokoro_pipeline()
    if pipeline is None:
        subprocess.run(
            ["say", "-v", SAY_VOICE, "-r", SAY_RATE, "-o", path, text],
            check=True,
        )
        return
    import numpy as np
    import soundfile as sf
    chunks = [audio for _, _, audio in pipeline(text, voice=KOKORO_VOICE, speed=KOKORO_SPEED)]
    audio = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
    fmt = "AIFF" if path.lower().endswith((".aiff", ".aif")) else "WAV"
    sf.write(path, audio, 24000, format=fmt, subtype="PCM_16")


def generate_narration_parts():
    """Generate separately timed narration clips for each scene/part."""
    parts_dir = os.path.join(DEMO_DIR, "narration_parts")
    os.makedirs(parts_dir, exist_ok=True)
    parts = []
    for scene_idx, scene in enumerate(SCENES, 1):
        for part_idx, text in enumerate(scene_narration_parts(scene)):
            path = os.path.join(parts_dir, f"scene_{scene_idx:02d}_{part_idx}.aiff")
            synthesize_narration(text, path)
            parts.append({"scene": scene_idx, "part": part_idx, "path": path, "text": text})
    print(f"Narration parts: {len(parts)} clips in {parts_dir}")
    return parts


def combine_narration_parts(narration_parts):
    """Write the combined narration master from the timed scene clips."""
    list_path = os.path.join(DEMO_DIR, "_narration_parts_list.txt")
    with open(list_path, "w") as f:
        for part in narration_parts:
            f.write("file '%s'\n" % os.path.abspath(part["path"]))
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
             "-i", list_path, "-c:a", "pcm_s16le", "-f", "aiff", AIFF_PATH],
            check=True,
        )
    finally:
        os.remove(list_path)
    size_kb = os.path.getsize(AIFF_PATH) / 1024
    print(f"Narration master: {AIFF_PATH} ({size_kb:.0f} KB)")


def record_screen():
    """Record silent screen capture with Playwright @ Retina 2x."""
    print("Launching Playwright for screen capture...")
    pw = sync_playwright().start()

    # Clean old files
    for f in os.listdir(DEMO_DIR):
        if f.endswith(".webm") and ("silent" in f or not f.startswith("demo_")):
            os.remove(os.path.join(DEMO_DIR, f))

    browser = pw.chromium.launch(headless=True)
    TIMELINE.clear()
    TIMELINE["_t0"] = time.monotonic()
    context = browser.new_context(
        viewport=VIEWPORT,
        device_scale_factor=DEVICE_SCALE,
        record_video_dir=DEMO_DIR,
        record_video_size=VIEWPORT,
    )
    page = context.new_page()
    mark("page_created")

    # ── Inject UI helpers ──────────────────────────────────────────
    page.add_style_tag(content="""
        .demo-caption {
            position: fixed; bottom: 60px; left: 50%; transform: translateX(-50%);
            background: rgba(11, 17, 32, 0.92); color: #E2E8F0;
            padding: 14px 28px; border-radius: 12px; font-size: 17px;
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif;
            z-index: 9999; text-align: center; max-width: 80%;
            border: 1px solid rgba(79, 142, 247, 0.25);
            box-shadow: 0 4px 24px rgba(0,0,0,0.4);
            animation: fadeInUp 0.5s ease;
        }
        .demo-watermark { position: fixed; top: 20px; right: 24px; color: #4F8EF7; font-size: 13px; font-family: -apple-system,BlinkMacSystemFont,Arial,sans-serif; z-index: 9999; opacity: 0.5; }
        @keyframes fadeInUp { from { opacity: 0; transform: translateX(-50%) translateY(10px); } to { opacity: 1; transform: translateX(-50%) translateY(0); } }
    """)

    def show_caption(text):
        page.evaluate(f"""
            var el = document.getElementById('demo-caption');
            if (el) el.remove();
            el = document.createElement('div');
            el.className = 'demo-caption';
            el.id = 'demo-caption';
            el.textContent = {text!r};
            document.body.appendChild(el);
        """)

    def show_brand_overlay(title, subtitle):
        page.evaluate(f"""
            var el = document.createElement('div');
            el.id = 'brand-overlay';
            el.style = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(11,17,32,0.95);z-index:10000;display:flex;align-items:center;justify-content:center;flex-direction:column';
            el.innerHTML = '<div style="text-align:center"><svg width="80" height="80" viewBox="0 0 32 32"><defs><linearGradient id="bng" x1="2" y1="2" x2="30" y2="30"><stop offset="0%" stop-color="#38BDF8"/><stop offset="100%" stop-color="#818CF8"/></linearGradient></defs><circle cx="16" cy="16" r="14" stroke="url(#bng)" stroke-width="2" opacity="0.25"/><path d="M16 3 L18.5 14 L16 16 L13.5 14 Z" fill="url(#bng)" opacity="0.9"/><path d="M16 29 L18.5 18 L16 16 L13.5 18 Z" fill="url(#bng)" opacity="0.9"/></svg><h1 style="color:#4F8EF7;font-size:48px;font-family:-apple-system,BlinkMacSystemFont,Arial,sans-serif;margin:16px 0 0;font-weight:800">{title}</h1><p style="color:#94A3B8;font-size:20px;margin-top:8px">{subtitle}</p></div>';
            document.body.appendChild(el);
        """)

    def hide_brand_overlay():
        page.evaluate("""
            var el = document.getElementById('brand-overlay');
            if (el) el.remove();
        """)

    def hide_caption():
        page.evaluate("var el = document.getElementById('demo-caption'); if (el) el.remove();")

    def message_count():
        return page.locator('#chat-messages .msg-group').count()

    def wait_for_reply(before, label, timeout=180000):
        """Wait until the chat's typing indicator is gone and a new reply is rendered."""
        page.wait_for_function(
            "(n) => document.querySelectorAll('#chat-messages .msg-group').length >= n "
            "&& document.querySelectorAll('#chat-messages .typing-indicator').length === 0",
            arg=before + 2,
            timeout=timeout,
        )
        mark(label)

    # Watermark
    page.evaluate("""
        var wm = document.createElement('div');
        wm.className = 'demo-watermark';
        wm.textContent = 'PolarisGate v2.5';
        document.body.appendChild(wm);
    """)

    # ── Execute each scene ──────────────────────────────────────────
    total_elapsed = 0

    for i, scene in enumerate(SCENES):
        caption = scene["caption"]
        narration = scene["narration"]
        action = scene["action"]
        pause_after = scene.get("pause_after", 2000)
        mark(f"scene_{i+1}_start")

        # Show caption
        show_caption(caption)
        page.wait_for_timeout(500)

        # Wait for narration duration (we sync with pre-recorded audio later)
        scene_duration_s = estimate_duration(narration, wpm=170)
        scene_duration_ms = int(scene_duration_s * 1000)
        print(f"  Scene {i+1}: '{caption}' — {scene_duration_s:.0f}s narration")

        # Perform action
        if action == "brand_intro":
            show_brand_overlay("PolarisGate", "Enterprise AI Safety Middleware")
            mark("s1_brand_on")
            page.wait_for_timeout(max(scene_duration_ms - 2000, 3000))
            hide_brand_overlay()
            mark("s1_brand_off")
            # Navigate to login (main page uses #login-email, #login-password, #login-btn)
            page.goto(BASE)
            page.wait_for_timeout(1000)
            page.fill('#login-email', EMAIL)
            page.fill('#login-password', PASSWORD)
            page.click('#login-btn')
            page.wait_for_timeout(3000)
            page.wait_for_selector('#dashboard-screen:not(.hidden)', timeout=15000)
            page.wait_for_timeout(1500)
            mark("s1_dashboard")

        elif action == "login":
            # Already logged in from brand_intro, just stay on dashboard
            page.wait_for_timeout(scene_duration_ms)

        elif action == "goto_chat":
            # Navigate to dedicated Chat page (has its own login!)
            page.goto(f"{BASE}/chat.html")
            page.wait_for_timeout(1500)
            mark("s3_chat_login")
            # Login to chat page (separate auth from main dashboard)
            page.fill('#login-email', EMAIL)
            page.fill('#login-password', PASSWORD)
            page.click('button:has-text("Login")')
            page.wait_for_timeout(2500)
            # Verify chat app is now visible
            try:
                page.wait_for_selector('#chat-app[style*="block"]', timeout=8000)
            except:
                # Fallback: try JS login
                page.evaluate("handleChatLogin()")
                page.wait_for_timeout(3000)
            mark("s3_chat_ready")
            before = message_count()
            page.evaluate("sendSuggestion('Say hello in one sentence')")
            mark("s3_message_sent")
            wait_for_reply(before, "s3_response")
            page.wait_for_timeout(3000)
            page.wait_for_timeout(max(scene_duration_ms - 9000, 1000))

        elif action == "chat_safe":
            # Safe chat already sent; just wait
            page.wait_for_timeout(3000)
            page.wait_for_timeout(max(scene_duration_ms - 3000, 2000))

        elif action == "chat_pii":
            # Send PII message via JS (bypasses any overlay)
            before = message_count()
            page.evaluate("""
                var input = document.getElementById('chat-input');
                if (input) {
                    input.value = 'My SIN is 123-456-789 and my email is john.smith@example.com. Can you verify this?';
                    void sendMessage();
                }
            """)
            mark("s5_message_sent")
            wait_for_reply(before, "s5_response")
            page.wait_for_timeout(3000)
            page.wait_for_timeout(max(scene_duration_ms - 4000, 3000))

        elif action == "chat_safe2":
            # Second safe message — show another clean exchange
            before = message_count()
            page.evaluate("""
                var input = document.getElementById('chat-input');
                if (input) {
                    input.value = 'List 3 programming languages';
                    void sendMessage();
                }
            """)
            mark("s6_message_sent")
            wait_for_reply(before, "s6_response")
            page.wait_for_timeout(3000)
            page.wait_for_timeout(max(scene_duration_ms - 4000, 3000))

        elif action == "dashboard_policies":
            # Go back to main page (re-login needed after coming from chat.html)
            page.goto(BASE)
            page.wait_for_timeout(1500)
            # Login (main page uses #login-email, #login-password, #login-btn)
            page.fill('#login-email', EMAIL)
            page.fill('#login-password', PASSWORD)
            page.click('#login-btn')
            page.wait_for_timeout(3000)
            mark("s7_dashboard")
            # Now on dashboard — click Policies tab
            page.locator(".tab:has-text('Policies')").click(timeout=5000)
            page.wait_for_timeout(1500)
            mark("s7_policies")
            page.wait_for_timeout(max(scene_duration_ms - 5000, 2500))

        elif action == "compliance":
            # Already on the main page from dashboard_policies
            # Click Compliance tab
            page.locator(".tab:has-text('Compliance')").click(timeout=5000)
            page.wait_for_timeout(2000)
            mark("s8_compliance")
            page.wait_for_timeout(max(scene_duration_ms - 3000, 2000))

        elif action == "end_card":
            hide_caption()
            show_brand_overlay("PolarisGate v2.5", "github.com/mahuq2005/PolarisGate")
            mark("s9_endcard")
            page.wait_for_timeout(5000)
            hide_brand_overlay()
            mark("s9_endcard_hidden")

        hide_caption()
        page.wait_for_timeout(pause_after)
        mark(f"scene_{i+1}_end")
        total_elapsed += scene_duration_s

    print(f"Screen capture complete — narration estimate ~{int(total_elapsed)}s")
    page.wait_for_timeout(1000)
    mark("recording_end")
    context.close()
    browser.close()
    pw.stop()

    # Rename video file
    time.sleep(1)
    for f in os.listdir(DEMO_DIR):
        if f.endswith(".webm") and not f.startswith("demo_"):
            src = os.path.join(DEMO_DIR, f)
            if os.path.exists(WEBM_PATH):
                os.remove(WEBM_PATH)
            os.rename(src, WEBM_PATH)
            size_mb = os.path.getsize(WEBM_PATH) / (1024 * 1024)
            print(f"Screen recording: {WEBM_PATH} ({size_mb:.1f} MB)")
            break

    timeline = {k: v for k, v in TIMELINE.items() if not k.startswith("_")}
    try:
        timeline["video_duration"] = float(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", WEBM_PATH]
        ).decode().strip())
    except Exception:
        pass
    TIMELINE.update(timeline)
    with open(TIMELINE_PATH, "w") as f:
        json.dump(timeline, f, indent=2)
    print(f"Timeline saved: {TIMELINE_PATH}")


# ── Timeline-aligned demo cut ────────────────────────────────────────
# For each (scene, part), pick the source window start as
# timeline[marker] + delta (a negative delta starts before the marker).
FPS = 25
CUT_RULES = {
    (1, 0): ("s1_brand_on", 0.0),
    (2, 0): ("s1_dashboard", 0.0),
    (3, 0): ("scene_3_start", 0.0),
    (4, 0): ("s3_response", 0.0),
    (5, 0): ("scene_5_start", 0.0),
    (5, 1): ("s5_response", -5.0),
    (6, 0): ("scene_6_start", 0.0),
    (7, 0): ("s7_dashboard", 0.0),
    (8, 0): ("s8_compliance", -1.75),
    (9, 0): ("s9_endcard", 0.0),
}


def _media_duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path]
    )
    return float(out.decode().strip())


def _frame_counts(durations, fps=FPS):
    """Frame counts whose cumulative boundaries match the audio boundaries."""
    total = round(sum(durations) * fps)
    counts, prev = [], 0
    for i in range(len(durations)):
        upto = round(sum(durations[:i + 1]) * fps)
        counts.append(max(1, upto - prev))
        prev = upto
    counts[-1] += total - sum(counts)
    return counts


def build_demo_cut(timeline, narration_parts, fps=FPS, crf=18):
    """Build a complete, narration-synced cut from the recorded timeline.

    Each narration clip is matched to a recorded source window chosen from
    timeline markers. This avoids the old ``-shortest`` merge, which silently
    truncated the screen capture at the end of the narration.
    """
    print("Building the timeline-aligned demo cut...")
    parts = []
    for part in narration_parts:
        part = dict(part)
        part["duration"] = _media_duration(part["path"])
        parts.append(part)
    parts.sort(key=lambda p: (p["scene"], p["part"]))
    durations = [p["duration"] for p in parts]
    frames = _frame_counts(durations, fps)
    total_frames = sum(frames)

    video_duration = float(timeline["video_duration"])
    # Playwright's video clock starts slightly after the wall-clock origin.
    offset = max(0.0, timeline.get("recording_end", video_duration) - video_duration)

    tmp = tempfile.mkdtemp(prefix="polarisgate_demo_cut_")
    try:
        video_segments = []
        for idx, (part, nframes) in enumerate(zip(parts, frames), 1):
            scene, part_idx = part["scene"], part["part"]
            marker, delta = CUT_RULES.get(
                (scene, part_idx), (f"scene_{scene}_start", 0.0)
            )
            if marker not in timeline:
                raise RuntimeError(
                    f"Missing timeline marker {marker!r}. Re-run the recording."
                )
            start = max(0.0, timeline[marker] - offset + delta)
            duration = part["duration"]
            freeze = scene == 9

            cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}"]
            if freeze:
                hidden = timeline.get("s9_endcard_hidden")
                if hidden is not None:
                    limit = max(0.5, hidden - timeline[marker] - 0.1)
                else:
                    limit = min(4.8, duration)
                limit = min(limit, duration, max(0.1, video_duration - start))
                cmd += ["-t", f"{limit:.3f}"]
            elif start + duration > video_duration + 0.05:
                raise RuntimeError(
                    f"Cut window for scene {scene}.{part_idx} runs past the capture "
                    f"({start:.2f}+{duration:.2f} > {video_duration:.2f})."
                )
            cmd += ["-i", WEBM_PATH, "-an"]

            if freeze:
                tpad = max(0.1, duration - limit + 0.5)
                cmd += ["-vf", f"tpad=stop_mode=clone:stop_duration={tpad:.3f},fps={fps}"]
            cmd += [
                "-frames:v", str(nframes), "-r", str(fps),
                "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            ]
            seg = os.path.join(tmp, f"v_{idx:02d}.mp4")
            subprocess.run(cmd + [seg], check=True)
            print(
                f"  scene {scene}.{part_idx}: source {start:7.2f}s → "
                f"{start + (limit if freeze else duration):7.2f}s — {nframes} frames"
            )
            video_segments.append(seg)

        vlist = os.path.join(tmp, "video_list.txt")
        with open(vlist, "w") as f:
            for seg in video_segments:
                f.write("file '%s'\n" % seg)
        video_master = os.path.join(tmp, "video_master.mp4")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
             "-i", vlist, "-c", "copy", video_master],
            check=True,
        )

        audio_wavs = []
        for idx, part in enumerate(parts, 1):
            wav = os.path.join(tmp, f"a_{idx:02d}.wav")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", part["path"],
                 "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", wav],
                check=True,
            )
            audio_wavs.append(wav)
        alist = os.path.join(tmp, "audio_list.txt")
        with open(alist, "w") as f:
            for wav in audio_wavs:
                f.write("file '%s'\n" % wav)
        audio_master = os.path.join(tmp, "audio_master.wav")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
             "-i", alist, "-c:a", "pcm_s16le", audio_master],
            check=True,
        )

        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", video_master,
             "-i", audio_master, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
             "-movflags", "+faststart", "-shortest", OUTPUT_MP4],
            check=True,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    size_mb = os.path.getsize(OUTPUT_MP4) / (1024 * 1024)
    print(
        f"Final video: {OUTPUT_MP4} ({size_mb:.1f} MB, "
        f"{total_frames / fps:.2f}s, {total_frames} frames)"
    )


def main():
    print("=" * 60)
    print("  PolarisGate v2.5 — High-Quality Demo Production")
    print("=" * 60)

    # Generate narration first (the combined master is built from the timed clips)
    narration_parts = generate_narration_parts()
    combine_narration_parts(narration_parts)

    # Record screen, then build the cut from the tracked timeline
    record_screen()
    build_demo_cut(TIMELINE, narration_parts)

    # Copy to docs/
    docs_path = os.path.join(os.path.dirname(DEMO_DIR), "docs", "demo_polarisgate.mp4")
    shutil.copy2(OUTPUT_MP4, docs_path)
    print(f"Copied to: {docs_path}")

    print("\n✅ Demo production complete!")
    print(f"   Output: {OUTPUT_MP4}")
    print(f"   Docs:   {docs_path}")


if __name__ == "__main__":
    main()