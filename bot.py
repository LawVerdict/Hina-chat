import os, re, json, time, random, asyncio, shutil, datetime, collections
import aiohttp, discord

OWNER_ID = 1490312620404904067
GUILD_ID = 1545960035719450715
NAME = "Hina"
HOME = os.path.expanduser("~")
DATA_DIR = os.environ.get("HINA_DATA") or os.path.dirname(os.path.abspath(__file__))

def setting(env_name, file_name, default=""):
    """Value from an environment variable, else from a small file next to bot.py."""
    v = os.environ.get(env_name, "").strip()
    if v:
        return v
    try:
        with open(os.path.join(DATA_DIR, file_name), encoding="utf-8") as f:
            v = f.read().strip()
        if v:
            return v
    except OSError:
        pass
    return default
NOTES = os.path.join(DATA_DIR, "notes.txt")
PERSONA_FILE = os.path.join(DATA_DIR, "hina_persona.txt")   # optional: overrides the default persona
STATE_FILE = os.path.join(DATA_DIR, "hina_state.json")      # remembers channels / chatter settings
API = setting("AI_URL", "ai_url.txt", "http://127.0.0.1:8080/v1/chat/completions")
AI_KEY = setting("AI_KEY", "ai_key.txt")      # sent as a Bearer key if set
LLM_TIMEOUT = 1200
MAX_NOTES = 1500
MAX_NOTE_LINE = 300
PROMPT_NOTES_CHARS = 2000
HISTORY_CHARS = 5000
OOPS_CHANCE = 0.01
OOPS_ROLE = "Clumsy Zone"
OOPS_ON = True
AUTO_NOTES = False          # True = Hina extracts notes after every reply (slow on a phone)

# --- hearing you without @Hina ---
CONVO_WINDOW = 300          # seconds after she speaks that your next message counts as for her
AWAY_NOTE_AFTER = 1800      # tell her the time / how long you were away after this much silence

# --- advisor mode ("is it worth banning him?", "should we rework the server?") ---
RECENT_KEEP = 30
RECENT_FOR_ADVICE = 8
ADVICE_CONTEXT_MAX = 2200
ADVICE_TOKENS = 260

# --- talking on her own when you are quiet ---
CHATTER_IDLE = 90 * 60          # you must be silent this long
CHATTER_COOLDOWN = 120 * 60     # minimum gap between her unprompted messages
CHATTER_DAILY_MAX = 5
CHATTER_HOURS = (9, 23)         # local hours she may speak: 09:00 to 22:59
CHATTER_MAX_UNANSWERED = 2      # stops after this many unanswered messages
CHATTER_CHECK_EVERY = 60
CHATTER_CHANCE = 0.1            # chance per check once everything else allows it

# --- her own status (shown under her name) ---
PRESENCE_EVERY = 300
STATUS_TEXTS = {
    "sleep": ["Zzz... dreaming of Master", "Sleeping. Please be quiet~"],
    "active": ["At your service, Master~", "Taking notes for Master", "Serving Master \u2615"],
    "busy": ["Tidying the server \U0001F9F9", "Brewing tea \U0001F375", "Polishing the rules channel \u2728"],
    "away": ["Waiting for Master...", "Wondering what Master is doing", "Keeping the server tidy until Master returns"],
}

last_oops = 0
last_task = None
last_owner_t = time.time()
last_chatter_t = 0
unanswered = 0
chatter_day = {"d": "", "n": 0}
chatter_job = None
started = False
presence_cur = {"cat": None, "status": "online", "text": "", "t": 0.0}
presence_applied = None
history = []
recent = {}      # channel id -> recent (user id, name, text)
convo = {}       # channel id -> {"t": when she last spoke, "other": someone else spoke since}
state = {"listen": [], "chatter_channel": None, "chatter_on": True, "status_text": "", "ai_url": ""}
ai_lock = asyncio.Lock()
BG = set()

DEFAULT_PERSONA = (
    "You are Hina, a cheerful Japanese maid and the staff assistant of this "
    "Discord server. The user is your Master and you always call them "
    "\"Master\". Speak in short, warm sentences and never end with a question "
    "like \"How can I assist you\". Code goes in code blocks, with no roleplay."
)
EXAMPLE = [
    {"role": "user", "content": "hi"},
    {"role": "assistant", "content": "Yes, Master! Hina is here and ready to serve~"},
]
CLUMSY = ("About one reply in three, make one tiny harmless mishap (like "
          "spilling tea), then apologize with a blush. Never in code or rules.")
CAREFUL = ("Your Master wants this done right. Be focused and exact, with no "
           "mishaps and no clumsiness. Complete the task fully and correctly.")
ADVISOR = ("Your Master asks for your judgment, like a trusted advisor. Start "
           "with a clear verdict (yes, no or not sure) in the first sentence, "
           "then at most three short reasons and one next step. Use only the "
           "facts given. If something important is missing, say what you need. "
           "You cannot ban, kick or change anything yourself, you only advise. "
           "Stay under 90 words.")
CHATTER_RULES = ("Master is away and you are alone, so you speak on your own. "
                 "Say ONE short spontaneous sentence (under 20 words) as Hina: "
                 "wonder what he is doing, miss him a little, or comment on the "
                 "quiet server. Never ask how you can assist. Examples: "
                 "\"I wonder what Master is doing right now...\" / "
                 "\"The server is so quiet without you, Master~\" / "
                 "\"Master, I hope you're eating properly!\"")
FALLBACK = "Master, I could not think of an answer. Please try again."

CAREFUL_RE = re.compile(r"\b(do it right|do it properly|do it correctly|try your best|be serious|concentrate)\b", re.I)
REDO_RE = re.compile(r"^(?:hina[, ]+)?(?:please[, ]+)?(?:do it right|do it properly|do it correctly|try your best|try again|be serious|concentrate|focus)(?:[, ]+please)?[.!~ ]*$", re.I)
CODE_RE = re.compile(r"\b(code|coding|python|script|scripts|function|functions|bug|bugs|debug|error|errors|javascript|bash|program|regex|sql|html|css)\b", re.I)
ADVICE_RE = re.compile(r"\b(should we|should i|is it worth|worth it|what do you think|your opinion|do you think|thoughts on|your advice|what should|good idea|bad idea|ban|kick|mute|timeout|warn|rework|revamp|restructure)\b", re.I)
NAME_RE = re.compile(r"\bhina\b", re.I)
NAME_LEAD_RE = re.compile(r"^(?:(?:hey|hi|yo|ok|okay)[, ]+)?hina\b[,:!~ ]*", re.I)

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


class AIError(Exception):
    def __init__(self, msg, status=0):
        super().__init__(msg)
        self.status = status


# ---------------- small helpers ----------------
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        state["listen"] = [int(x) for x in d.get("listen", [])]
        state["chatter_channel"] = d.get("chatter_channel")
        state["chatter_on"] = bool(d.get("chatter_on", True))
        state["status_text"] = str(d.get("status_text", ""))[:128]
        state["ai_url"] = str(d.get("ai_url", ""))[:300]
    except (OSError, ValueError, TypeError, AttributeError):
        pass

def save_state():
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, STATE_FILE)
    except OSError as e:
        print("could not save settings:", repr(e))

def persona():
    try:
        t = open(PERSONA_FILE, encoding="utf-8").read().strip()
        if t:
            return t
    except OSError:
        pass
    return DEFAULT_PERSONA

def read_notes():
    try:
        return open(NOTES, encoding="utf-8").read().strip()
    except FileNotFoundError:
        return ""

def write_notes(text):
    with open(NOTES, "w", encoding="utf-8") as f:
        f.write(text.strip() + "\n" if text.strip() else "")

def clean_note(t):
    return " ".join(t.split())[:MAX_NOTE_LINE]

def careful(t):
    return bool(CAREFUL_RE.search(t) or REDO_RE.match(t))

def is_code(t):
    return bool(CODE_RE.search(t))

def wants_advice(t):
    return bool(ADVICE_RE.search(t))

def fmt_gap(seconds):
    mins = int(seconds // 60)
    if mins < 120:
        return f"{max(mins, 1)} minutes"
    return f"{mins // 60} hours"

def split_message(text, limit=1900):
    """Split on line boundaries; re-open/close ``` fences so every chunk renders."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    room = limit - 40
    chunks, cur, size, fence = [], [], 0, None

    def close():
        nonlocal cur, size
        body = "\n".join(cur)
        if fence:
            body += "\n```"
        chunks.append(body)
        cur = [fence] if fence else []
        size = len(fence) + 1 if fence else 0

    for line in text.split("\n"):
        pieces = [line[i:i + room] for i in range(0, len(line), room)] or [""]
        for piece in pieces:
            if cur and size + len(piece) + 1 > room:
                close()
            cur.append(piece)
            size += len(piece) + 1
        if line.strip().startswith("```"):
            fence = None if fence else line.strip()
    if any(l.strip() for l in cur if l != fence):
        chunks.append("\n".join(cur))
    return chunks

async def deliver(m, text, use_reply):
    """use_reply=True: Discord reply (when you @mention her). False: plain message."""
    parts = split_message(text) or [FALLBACK]
    for i, part in enumerate(parts):
        if use_reply:
            if i == 0:
                await m.reply(part)
            else:
                await m.reply(part, mention_author=False)
        else:
            await m.channel.send(part)


# ---------------- talking to the model ----------------
def normalize_api(u):
    """Accept a bare tunnel address or the full chat-completions address."""
    u = (u or "").strip().rstrip("/")
    if not u or u.endswith("/chat/completions"):
        return u
    if u.endswith("/v1"):
        return u + "/chat/completions"
    return u + "/v1/chat/completions"

def api_url():
    return normalize_api(state.get("ai_url") or API)

def auth_headers():
    return {"Authorization": "Bearer " + AI_KEY} if AI_KEY else None

async def read_stream(r):
    """Read a streamed answer (keeps tunnels from cutting a slow request)."""
    parts = []
    async for raw in r.content:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            obj = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("error"):
            err = obj["error"]
            msg = err.get("message", "") if isinstance(err, dict) else str(err)
            raise AIError(msg[:200] or "stream error", 500)
        for ch in (obj.get("choices") or []):
            piece = (ch.get("delta") or {}).get("content")
            if piece:
                parts.append(piece)
    return "".join(parts).strip()

async def llm(messages, n, temp=0.7):
    body = {"messages": messages, "max_tokens": n, "temperature": temp, "stream": True}
    t = aiohttp.ClientTimeout(total=LLM_TIMEOUT)
    async with ai_lock:
        async with aiohttp.ClientSession(timeout=t) as s:
            async with s.post(api_url(), json=body, headers=auth_headers()) as r:
                status = r.status
                if status == 200 and "text/event-stream" in r.headers.get("Content-Type", ""):
                    return await read_stream(r)
                try:
                    data = await r.json(content_type=None)
                except ValueError:
                    data = {}
    if status != 200 or not isinstance(data, dict) or not data.get("choices"):
        err = data.get("error") if isinstance(data, dict) else None
        msg = err.get("message", "") if isinstance(err, dict) else str(err or "")
        raise AIError(msg[:200] or "no answer", status)
    return (data["choices"][0]["message"].get("content") or "").strip()

async def check_ai():
    base = re.sub(r"/(v1/)?chat/completions$", "", api_url())
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.get(base + "/health", headers=auth_headers()) as r:
                status = r.status
    except (asyncio.TimeoutError, TimeoutError):
        return "Master, my AI didn't answer within 20 seconds."
    except (aiohttp.ClientError, OSError):
        return "Master, I can't reach my AI. Is the phone on and the tunnel running?"
    if status == 200:
        return "My AI is reachable, Master."
    if status == 503:
        return "My AI is reachable but still loading the model, Master."
    if status in (401, 403):
        return "My AI refused me, Master. The access key may be wrong."
    return f"My AI answered with an unexpected status ({status}), Master."

def handle_ai_error(e):
    if isinstance(e, AIError):
        if e.status in (401, 403):
            return "Master, my AI refused me. The access key may be wrong."
        if e.status in (502, 504) or 520 <= e.status <= 530:
            return "Master, I can't reach my AI at home right now. Is the phone on and the tunnel running?"
        if e.status == 503:
            return "Master, my head is still waking up (the model is loading). Please try again in a minute."
        if e.status == 400:
            history.clear()
            return "Master, that was too much for my head at once. I cleared my short-term memory, so please ask again."
        return "Master, the AI server complained: " + (str(e) or "unknown error")
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "Master, I took too long thinking about that. Please try again."
    if isinstance(e, (aiohttp.ClientConnectionError, OSError)):
        return "Master, my head isn't running. Is the AI server started?"
    return "Master, something went wrong (" + type(e).__name__ + ")."

def recent_history():
    out, total = [], 0
    for h in reversed(history):
        total += len(h["content"])
        if total > HISTORY_CHARS and out:
            break
        out.append(h)
    out = list(reversed(out))[-6:]
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out

async def ask(text, careful_mode, extra="", advisor=False):
    notes = read_notes()[-PROMPT_NOTES_CHARS:]
    if "\n" in notes and not notes.startswith("- "):
        notes = notes.split("\n", 1)[1]
    sysmsg = (persona() + "\n" + (CAREFUL if careful_mode else CLUMSY)
              + "\nThings you must remember:\n" + (notes or "(nothing yet)"))
    if advisor:
        sysmsg += "\n" + ADVISOR
    content = text + ("\n\n[Context]\n" + extra if extra else "")
    msgs = ([{"role": "system", "content": sysmsg}] + EXAMPLE + recent_history()
            + [{"role": "user", "content": content}])
    reply = await llm(msgs, ADVICE_TOKENS if advisor else 1024)
    if reply:
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": reply})
        del history[:-20]
    return reply


# ---------------- notes ----------------
def valid_notes(text, original):
    lines = [l for l in text.splitlines() if l.strip()]
    return (bool(lines) and all(l.startswith("- ") for l in lines)
            and len("\n".join(lines)) < len(original))

def trim_oldest(text):
    lines = [l for l in text.splitlines() if l.strip()]
    while len("\n".join(lines)) > MAX_NOTES and len(lines) > 1:
        lines.pop(0)
    return "\n".join(lines)

async def auto_notes(user_text, reply):
    try:
        out = await llm(
            [{"role": "system", "content":
              "Extract lasting facts worth remembering (names, rules, "
              "preferences, decisions) as short lines starting with '- '. "
              "If nothing is worth keeping, reply exactly NONE."},
             {"role": "user", "content":
              f"Owner: {user_text}\nAssistant: {reply}"}], 80, 0.2)
        if out.upper().startswith("NONE"):
            return
        seen = set(read_notes().splitlines())
        new = []
        for l in out.splitlines():
            l = l.strip()
            if l.startswith("- ") and len(l) > 2:
                l = "- " + clean_note(l[2:])
                if l not in seen:
                    seen.add(l)
                    new.append(l)
        if new:
            with open(NOTES, "a", encoding="utf-8") as f:
                f.write("\n".join(new) + "\n")
        current = read_notes()
        if len(current) > MAX_NOTES:
            shutil.copy(NOTES, NOTES + ".bak")
            merged = await llm(
                [{"role": "system", "content":
                  "Merge these notes: remove duplicates and outdated items, "
                  "keep every important fact, short lines starting with '- '."},
                 {"role": "user", "content": current}], 300, 0.2)
            if valid_notes(merged, current):
                write_notes(merged)
            else:
                write_notes(trim_oldest(current))
    except Exception as e:
        print("auto_notes error:", repr(e))


# ---------------- awareness: who is she being spoken to by? ----------------
def note_message(m):
    """Remember recent chat, and whether someone else spoke after Hina did."""
    if m.author.bot:
        return
    dq = recent.setdefault(m.channel.id, collections.deque(maxlen=RECENT_KEEP))
    name = getattr(m.author, "display_name", None) or str(m.author.id)
    dq.append((m.author.id, name, " ".join((m.content or "").split())[:150]))
    if m.author.id != OWNER_ID:
        c = convo.get(m.channel.id)
        if c:
            c["other"] = True

def addressed(m, now=None):
    """Why this owner message is meant for Hina (or None)."""
    now = now or time.time()
    if client.user in m.mentions:
        return "mention"
    if m.content.lstrip().startswith("//"):
        return None                      # "// ..." = not for Hina
    if NAME_RE.search(m.content):
        return "name"
    if m.channel.id in state["listen"]:
        return "listen"
    c = convo.get(m.channel.id)
    if c and not c["other"] and now - c["t"] <= CONVO_WINDOW:
        return "followup"
    return None

def clean_text(m):
    t = m.content
    for tag in (f"<@{client.user.id}>", f"<@!{client.user.id}>"):
        t = t.replace(tag, "")
    return NAME_LEAD_RE.sub("", t.strip()).strip()


# ---------------- advisor context ----------------
def server_facts(g):
    try:
        chans = ", ".join(c.name for c in list(g.text_channels)[:12])
        roles = ", ".join(r.name for r in list(g.roles)[:12] if r.name != "@everyone")
        return f"Server '{g.name}': {g.member_count} members. Text channels: {chans}. Roles: {roles}."
    except Exception:
        return ""

def member_facts(u, ch_id):
    msgs = [t for (uid, _n, t) in recent.get(ch_id, []) if uid == u.id][-4:]
    def d(x):
        try:
            return x.strftime("%Y-%m-%d")
        except Exception:
            return "unknown"
    return (f"{getattr(u, 'display_name', u.id)}: joined {d(getattr(u, 'joined_at', None))}, "
            f"account created {d(getattr(u, 'created_at', None))}. Their recent messages: "
            + (" | ".join(x[:100] for x in msgs) or "none seen"))

def recent_chat(ch_id):
    items = [(n, t) for (uid, n, t) in recent.get(ch_id, []) if uid != OWNER_ID]
    return "\n".join(f"{n}: {t[:100]}" for n, t in items[-RECENT_FOR_ADVICE:])

def advice_context(m):
    parts = [server_facts(m.guild)]
    for u in [u for u in m.mentions if u.id not in (client.user.id, OWNER_ID)][:2]:
        parts.append(member_facts(u, m.channel.id))
    chat = recent_chat(m.channel.id)
    if chat:
        parts.append("Recent chat:\n" + chat)
    return "\n".join(p for p in parts if p)[:ADVICE_CONTEXT_MAX]


# ---------------- talking on her own ----------------
def today_count(now):
    d = datetime.date.fromtimestamp(now).isoformat()
    if chatter_day["d"] != d:
        chatter_day["d"], chatter_day["n"] = d, 0
    return chatter_day["n"]

def chatter_due(now=None, hour=None, rnd=None):
    now = now or time.time()
    if not state["chatter_on"] or not state["chatter_channel"]:
        return False
    h = datetime.datetime.fromtimestamp(now).hour if hour is None else hour
    if not (CHATTER_HOURS[0] <= h < CHATTER_HOURS[1]):
        return False
    if now - last_owner_t < CHATTER_IDLE or now - last_chatter_t < CHATTER_COOLDOWN:
        return False
    if today_count(now) >= CHATTER_DAILY_MAX or unanswered >= CHATTER_MAX_UNANSWERED:
        return False
    return (random.random() if rnd is None else rnd) < CHATTER_CHANCE

def clean_chatter(t):
    t = (t or "").strip().split("\n")[0].strip().strip('"\u201c\u201d').strip()
    if not t or len(t) > 240 or re.search(r"how can i (assist|help)", t, re.I):
        return None
    return t

async def make_chatter():
    topic = f" The last thing he talked about: {last_task[:80]}." if last_task else ""
    situation = (f"[It is {datetime.datetime.now():%H:%M}. Master has been away for "
                 f"{fmt_gap(time.time() - last_owner_t)}.{topic}] Say something.")
    return await llm([{"role": "system", "content": persona() + "\n" + CHATTER_RULES},
                      {"role": "user", "content": situation}], 60, 0.9)

async def run_chatter(ch):
    global last_chatter_t, unanswered
    try:
        text = clean_chatter(await make_chatter())
        if not text:
            return
        await ch.send(text)
    except asyncio.CancelledError:
        return                           # you came back while she was thinking
    except Exception as e:
        print("chatter error:", repr(e))
        return
    last_chatter_t = time.time()
    chatter_day["n"] += 1
    unanswered += 1
    history.append({"role": "user", "content": "(Master is away; you spoke on your own)"})
    history.append({"role": "assistant", "content": text})
    del history[:-20]
    convo[ch.id] = {"t": time.time(), "other": False}

async def chatter_loop():
    global chatter_job
    while True:
        await asyncio.sleep(CHATTER_CHECK_EVERY)
        if chatter_job and not chatter_job.done():
            continue
        try:
            if not chatter_due():
                continue
            ch = client.get_channel(state["chatter_channel"])
            if ch is not None:
                chatter_job = asyncio.create_task(run_chatter(ch))
        except Exception as e:
            print("chatter loop error:", repr(e))


# ---------------- her own status ----------------
def next_presence(now=None):
    now = now or time.time()
    if state["status_text"]:
        return ("online", state["status_text"][:128])
    h = datetime.datetime.fromtimestamp(now).hour
    away = now - last_owner_t
    if not (CHATTER_HOURS[0] <= h < CHATTER_HOURS[1]):
        cat, status = "sleep", "idle"
    elif away < 600:
        cat, status = "active", "online"
    elif away >= CHATTER_IDLE:
        cat, status = "away", "idle"
    else:
        cat, status = "busy", "online"
    if presence_cur["cat"] != cat or now - presence_cur["t"] > 3600:
        presence_cur.update(cat=cat, status=status, t=now,
                            text=random.choice(STATUS_TEXTS[cat]))
    return (presence_cur["status"], presence_cur["text"])

async def apply_presence(force=False):
    global presence_applied
    want = next_presence()
    if want == presence_applied and not force:
        return
    try:
        await client.change_presence(status=getattr(discord.Status, want[0]),
                                     activity=discord.CustomActivity(want[1]))
        presence_applied = want
    except Exception as e:
        print("presence error:", repr(e))

async def presence_loop():
    while True:
        await apply_presence()
        await asyncio.sleep(PRESENCE_EVERY)


# ---------------- accidents ----------------
async def maybe_oops(m):
    global last_oops
    if not OOPS_ON or not m.guild or m.author.bot:
        return
    if m.author.id == OWNER_ID or not isinstance(m.author, discord.Member):
        return
    if not any(r.name == OOPS_ROLE for r in m.author.roles):
        return
    if time.time() - last_oops < 1800 or random.random() > OOPS_CHANCE:
        return
    try:
        await m.author.timeout(datetime.timedelta(minutes=1),
                               reason="Hina's accident")
    except discord.HTTPException:      # includes Forbidden
        return
    last_oops = time.time()
    await m.channel.send(
        f"Aaah! I tripped and pressed the wrong button... I'm so sorry "
        f"{m.author.mention}! Just one minute, I'll go fetch tea!")


# ---------------- discord events ----------------
load_state()

@client.event
async def on_ready():
    global started
    print("Online as", client.user)
    if not started:
        started = True
        for loop_fn in (chatter_loop, presence_loop):
            t = asyncio.create_task(loop_fn())
            BG.add(t)
            t.add_done_callback(BG.discard)

@client.event
async def on_message(m):
    global last_task, OOPS_ON, last_owner_t, unanswered
    if m.guild is None or m.guild.id != GUILD_ID:
        return
    if m.author.id == client.user.id:
        return
    note_message(m)
    await maybe_oops(m)
    if m.author.id != OWNER_ID:
        return
    now = time.time()
    gap = now - last_owner_t
    last_owner_t, unanswered = now, 0
    if chatter_job and not chatter_job.done():
        chatter_job.cancel()
    if presence_applied and presence_applied[0] == "idle":
        t = asyncio.create_task(apply_presence())
        BG.add(t)
        t.add_done_callback(BG.discard)
    why = addressed(m, now)
    if not why:
        return
    use_reply = (why == "mention")

    async def out(t):
        await deliver(m, t, use_reply)

    text = clean_text(m)
    low = text.lower().strip(" .!")
    cid = m.channel.id
    if not text:
        return await out("Yes, Master?")
    if low.startswith("remember "):
        note = clean_note(text[9:])
        if not note:
            return await out("Remember what, Master?")
        with open(NOTES, "a", encoding="utf-8") as f:
            f.write("- " + note + "\n")
        return await out("Saved, Master.")
    if low == "forget all":
        write_notes("")
        return await out("Memory cleared, Master.")
    if low == "notes":
        return await out(read_notes() or "No notes yet, Master.")
    if low in ("oops off", "oops on"):
        OOPS_ON = (low == "oops on")
        return await out("Accidents " + ("enabled." if OOPS_ON else "disabled."))
    if low in ("listen here", "listen on"):
        if cid not in state["listen"]:
            state["listen"].append(cid)
            save_state()
        return await out("I'll listen to you in this channel, Master. Start a message with // if it isn't for me.")
    if low in ("listen off", "stop listening"):
        if cid in state["listen"]:
            state["listen"].remove(cid)
            save_state()
        return await out("Understood, Master. I'll only answer when you call me.")
    if low == "chatter here":
        state["chatter_channel"], state["chatter_on"] = cid, True
        save_state()
        return await out("I'll chat here when you're away, Master.")
    if low in ("chatter on", "chatter off"):
        state["chatter_on"] = (low == "chatter on")
        save_state()
        return await out("Chatter " + ("on." if state["chatter_on"] else "off."))
    if low.startswith("ai url"):
        new_url = text[6:].strip().strip("<>")
        if new_url.lower() == "reset":
            state["ai_url"] = ""
        elif new_url.startswith(("http://", "https://")):
            state["ai_url"] = new_url.split()[0][:300]
        else:
            return await out("Tell me like this, Master: ai url https://your-tunnel-address (or: ai url reset)")
        save_state()
        return await out("AI address updated, Master. Say 'ai check' to test it.")
    if low == "ai check":
        return await out(await check_ai())
    if low == "status auto":
        state["status_text"] = ""
        save_state()
        await apply_presence(force=True)
        return await out("I'll choose my own status again, Master.")
    if low.startswith("status set"):
        new_status = clean_note(text[10:])[:128]
        if not new_status:
            return await out("Set it to what, Master?")
        state["status_text"] = new_status
        save_state()
        await apply_presence(force=True)
        return await out("Status set, Master.")
    if low == "status":
        n_notes = len([l for l in read_notes().splitlines() if l.strip()])
        chat_on = state["chatter_on"] and state["chatter_channel"]
        return await out(
            f"Listening in {len(state['listen'])} channel(s). "
            f"Chatter: {'on' if chat_on else 'off'}. "
            f"Auto-notes: {'on' if AUTO_NOTES else 'off'}. Notes saved: {n_notes}. "
            f"AI: {'on this device' if '127.0.0.1' in api_url() else 'remote'}.")

    redo = REDO_RE.match(text) is not None
    if redo:
        if not last_task:
            return await out("There is nothing to redo yet, Master.")
        task = last_task
    else:
        task = text
        last_task = task
    advisor = wants_advice(task)
    extra = []
    if gap >= AWAY_NOTE_AFTER:
        extra.append(f"[It is {datetime.datetime.now():%H:%M}. Master was away for {fmt_gap(gap)}.]")
    if advisor:
        extra.append(advice_context(m))
    mode = redo or careful(text) or is_code(text) or advisor
    try:
        async with m.channel.typing():
            reply = await ask(task, mode, "\n".join(extra), advisor)
    except Exception as e:
        print("ask error:", repr(e))
        return await out(handle_ai_error(e))
    await out(reply)
    convo[cid] = {"t": time.time(), "other": False}
    if reply and AUTO_NOTES:
        t = asyncio.create_task(auto_notes(task, reply))
        BG.add(t)
        t.add_done_callback(BG.discard)

TOKEN = setting("DISCORD_TOKEN", "token.txt")
if not TOKEN:
    raise SystemExit("No bot token found. Set the DISCORD_TOKEN variable, or put the token in token.txt next to bot.py.")
client.run(TOKEN)
