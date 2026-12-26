import asyncio, importlib.util, itertools, json, os, queue, random, re, string, subprocess, sys, tempfile, threading, urllib.request, zipfile

import discord
from discord.ext import commands

HOME = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
CFG = os.path.join(HOME, "lyly.json")  # shortcut: token stored in plain text locally, same as most selfbots
SCRIPTS = os.path.join(HOME, "scripts")
logq = queue.Queue()
log = logq.put


def make_bot(cfg):
    bot = commands.Bot(command_prefix=cfg["prefix"], self_bot=True, help_command=None)
    keywords = [k.strip().lower() for k in cfg["keywords"].split(",") if k.strip()]
    state = {"anim": None, "snipe_task": None}

    def snipe_candidates():
        pats = cfg.get("snipe_patterns") or []
        pools = []
        if "l3" in pats: pools.append(itertools.product(string.ascii_lowercase, repeat=3))
        if "l4" in pats: pools.append(itertools.product(string.ascii_lowercase, repeat=4))
        if "n3" in pats: pools.append(itertools.product(string.digits, repeat=3))
        if "n4" in pats: pools.append(itertools.product(string.digits, repeat=4))
        if "a3" in pats: pools.append(itertools.product(string.ascii_lowercase + string.digits, repeat=3))
        names = ["".join(p) for pool in pools for p in pool]
        names += [w.strip().lower() for w in (cfg.get("snipe_words") or "").split(",") if w.strip()]
        random.shuffle(names)
        return names

    async def run_sniper():
        # wrapped in one big try/except: this task is never awaited, so without this an
        # unexpected error (anything beyond plain HTTPException) would die silently and
        # leave the toggle stuck on with nothing ever showing in the notification list
        try:
            names = snipe_candidates()  # shortcut: builds the whole list on the event loop; fine unless every pattern is ticked at once
            if not names:
                logq.put(("snipe_status", "No patterns or words picked in Settings — check a box or add a word, then Save"))
                return
            if not cfg.get("password"):
                logq.put(("snipe_status", "Add your account password in Settings first, then Save"))
                return
            for name in names:
                if not cfg.get("usersniper"):
                    return
                logq.put(("snipe_status", f"Checking '{name}'…"))
                try:
                    taken = await bot.check_pomelo_username(name)
                except discord.HTTPException as e:
                    logq.put(("snipe_status", "Rate limited, waiting…" if e.status == 429 else f"'{name}' — check failed: {e}"))
                    await asyncio.sleep(20 if e.status == 429 else 2)  # shortcut: fixed backoff, no adaptive rate limiting
                    continue
                if not taken:
                    logq.put(("snipe_status", f"'{name}' is free — claiming…"))
                    try:
                        await bot.user.edit(username=name, password=cfg["password"])
                        logq.put(("snipe", f"Claimed username: {name}"))
                    except Exception as e:
                        logq.put(("snipe_status", f"'{name}' was free but could not be claimed: {e}"))
                        continue
                    return
                logq.put(("snipe_status", f"'{name}' is taken"))
                await asyncio.sleep(1.2)  # shortcut: fixed delay to stay under Discord's rate limit, not measured against it
            logq.put(("snipe_status", "Checked every option, nothing was free"))
        except Exception as e:
            logq.put(("snipe_status", f"Sniper stopped: {e}"))
        finally:
            cfg["usersniper"] = False
            logq.put(("toggleoff", "usersniper"))

    async def sniper_watch():
        while True:
            await asyncio.sleep(1)
            if state["snipe_task"] and state["snipe_task"].done():
                state["snipe_task"] = None  # the task finished (or crashed) on its own; let it be restarted
            if cfg.get("usersniper") and not state["snipe_task"]:
                state["snipe_task"] = asyncio.ensure_future(run_sniper())
            elif not cfg.get("usersniper") and state["snipe_task"]:
                state["snipe_task"].cancel()
                state["snipe_task"] = None

    @bot.event
    async def on_ready():
        log(f"Logged in as {bot.user}")
        logq.put(("ready", str(bot.user), bot.user.id, len(bot.guilds), len(getattr(bot, "friends", [])), str(getattr(getattr(bot.user, "display_avatar", None), "url", "") or "")))
        asyncio.ensure_future(sniper_watch())

    @bot.listen("on_command")
    async def count(ctx):
        logq.put(("cmd",))

    @bot.event
    async def on_command_error(ctx, error):
        # the packaged app has no console (--noconsole), so without this a command error vanishes with nothing shown anywhere
        log(f"[ALERT] .{ctx.command} failed: {error}")

    # actions are shared by prefix commands and the menu; each returns a status string
    afk = {"on": None}
    seen_gifts = set()
    gift_re = re.compile(r"(?:discord\.gift/|discordapp\.com/gifts/|discord\.com/gifts/)([A-Za-z0-9]{16,24})")

    async def a_ping():
        return f"pong {round(bot.latency * 1000)}ms"

    async def a_purge(channel_id, n=10):
        ch = bot.get_channel(int(channel_id))
        if not ch:
            return "channel not found"
        done, n = 0, int(n)
        async for m in ch.history(limit=500):
            if done >= n:
                break
            if m.author == bot.user:
                await m.delete()
                done += 1
                await asyncio.sleep(1)  # shortcut: fixed delay, use real rate-limit handling if you push volume
        return f"deleted {done} messages"

    async def a_afk(reason="afk"):
        afk["on"] = None if afk["on"] else reason
        return f"afk on: {afk['on']}" if afk["on"] else "afk off"

    async def a_animate(texts="off"):
        """Cycle your custom status through a|b|c every 10s (Discord rate-limits faster)."""
        if state["anim"]:
            state["anim"].cancel()
            state["anim"] = None
        if texts == "off":
            await bot.change_presence(activity=None)
            return "animation off"
        frames = texts.split("|")

        async def loop():
            while True:
                for f in frames:
                    await bot.change_presence(activity=discord.CustomActivity(name=f))
                    await asyncio.sleep(10)

        state["anim"] = asyncio.ensure_future(loop())
        return "animation on"

    async def a_backup():
        data = {
            "friends": [{"id": u.id, "name": str(u)} for u in getattr(bot, "friends", [])],
            "guilds": [{"id": g.id, "name": g.name} for g in bot.guilds],
        }
        with open(os.path.join(HOME, "backup.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        return f"backup.json saved ({len(data['friends'])} friends, {len(data['guilds'])} servers)"

    async def a_clone(guild_id):
        """Copy roles + channels of a server you are in into a new server you own."""
        src = bot.get_guild(int(guild_id))
        if not src:
            return "server not found"
        new = await bot.create_guild(name=f"{src.name} clone")
        for c in new.channels:
            await c.delete()
        for r in reversed(src.roles):
            if not r.is_default() and not r.managed:
                await new.create_role(name=r.name, permissions=r.permissions, colour=r.colour,
                                      hoist=r.hoist, mentionable=r.mentionable)
                await asyncio.sleep(1)
        for cat, chans in src.by_category():
            nc = await new.create_category(cat.name) if cat else None
            for ch in chans:
                if isinstance(ch, discord.TextChannel):
                    await new.create_text_channel(ch.name, category=nc, topic=ch.topic)
                elif isinstance(ch, discord.VoiceChannel):
                    await new.create_voice_channel(ch.name, category=nc)
                await asyncio.sleep(1)
        return f"cloned into {new.name}"

    async def a_claim(code):
        gift = await bot.fetch_gift(code)
        await gift.redeem()
        return f"claimed {code}"

    bot.actions = {"ping": a_ping, "purge": a_purge, "afk": a_afk, "animate": a_animate, "backup": a_backup, "clone": a_clone, "claim": a_claim}

    async def reply(ctx, text):
        await ctx.message.edit(content=text)

    @bot.command()
    async def help(ctx):
        await reply(ctx, "ping | purge N | afk [reason] | animate a|b|c / off | backup | clone <guild_id>")

    @bot.command()
    async def ping(ctx):
        await reply(ctx, await a_ping())

    @bot.command()
    async def purge(ctx, n: int = 10):
        log(f"[purge] {await a_purge(ctx.channel.id, n)}")  # the command message itself gets deleted, so no edit

    @bot.command(name="afk")
    async def afk_cmd(ctx, *, reason="afk"):
        await reply(ctx, await a_afk(reason))

    @bot.command()
    async def animate(ctx, *, texts="off"):
        await reply(ctx, await a_animate(texts))

    @bot.command()
    async def backup(ctx):
        await reply(ctx, await a_backup())

    @bot.command()
    async def clone(ctx, guild_id: int):
        await reply(ctx, await a_clone(guild_id))

    @bot.listen("on_message")
    async def on_msg(m):
        if m.author == bot.user:
            return
        if afk["on"] and m.guild is None and not m.author.bot:
            await m.channel.send(f"[auto] I'm away: {afk['on']}")
        text = (m.content + " ".join(f"{e.title} {e.description}" for e in m.embeds)).lower()
        if cfg["giveaway"] and "giveaway" in text and any(str(r.emoji) == "🎉" for r in m.reactions):
            await asyncio.sleep(random.uniform(3, 10))  # human-ish delay
            await m.add_reaction("🎉")
            log(f"[giveaway] joined in {m.guild}/{m.channel}")
        if cfg.get("gifts"):
            for code in gift_re.findall(m.content):
                if code in seen_gifts:
                    continue
                seen_gifts.add(code)
                try:
                    gift = await bot.fetch_gift(code)
                    if gift.is_claimed() or gift.is_expired():
                        continue
                    logq.put(("gift", code, f"Gift available from {m.author} in {m.guild or 'DM'}"))
                except discord.NotFound:
                    pass  # fake or already-used code, normal and very common
                except Exception as e:
                    log(f"[gift] {code} check failed: {e}")
        if any(k in text for k in keywords):
            log(f"[ALERT] {m.author} in {m.guild or 'DM'}: {m.content[:100]}")

    @bot.listen("on_message_delete")
    async def on_del(m):
        if cfg["logger"] and m.author != bot.user:
            line = f"[deleted] {m.author} in {m.guild or 'DM'}: {m.content}"
            log(line)
            with open(os.path.join(HOME, "deleted.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")

    # custom scripts: scripts/*.py each define setup(bot)
    if os.path.isdir(SCRIPTS):
        for fn in os.listdir(SCRIPTS):
            if fn.endswith(".py"):
                try:
                    spec = importlib.util.spec_from_file_location(fn[:-3], os.path.join(SCRIPTS, fn))
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    mod.setup(bot)
                    log(f"script loaded: {fn}")
                except Exception as e:
                    log(f"script {fn} failed: {e}")
    return bot


import webview

VERSION = "1.0.7"
DEFAULT_REPO = "4k1v1lol-alt/heart"  # "owner/name" of the GitHub repo that publishes releases; also editable in Settings


def ver(v):
    return tuple(int(x) for x in re.findall(r"\d+", v))
COMMANDS = [("help", "Show commands"), ("ping", "Latency"), ("purge N", "Delete your last N messages"),
            ("afk [reason]", "Toggle AFK auto-reply in DMs"), ("animate a|b|c", "Cycle custom status (off to stop)"),
            ("backup", "Save friends and servers to backup.json"), ("clone <guild_id>", "Copy a server's roles and channels")]


def res(name):
    return os.path.join(getattr(sys, "_MEIPASS", HOME), name)


class Api:
    # underscore attrs are hidden from the JS bridge
    def __init__(self):
        self._cfg = {"token": "", "prefix": ".", "keywords": "", "giveaway": False, "logger": True, "gifts": False,
                     "usersniper": False, "password": "", "snipe_patterns": [], "snipe_words": "", "repo": ""}
        if os.path.exists(CFG):
            self._cfg.update(json.load(open(CFG)))
        self._bot = self._loop = self._window = self._update_url = None

    def _save(self):
        json.dump(self._cfg, open(CFG, "w"))

    def init(self):
        return {"cfg": self._cfg, "version": VERSION, "commands": COMMANDS}

    def poll(self):
        out = []
        while not logq.empty():
            it = logq.get()
            if isinstance(it, tuple) and it[0] == "ready":
                out.append({"t": "ready", "name": it[1], "id": str(it[2]), "servers": it[3], "friends": it[4], "avatar": it[5]})
            elif isinstance(it, tuple) and it[0] == "gift":
                out.append({"t": "notify", "text": it[2], "kind": "gift", "code": it[1]})
            elif isinstance(it, tuple) and it[0] == "snipe":
                out.append({"t": "notify", "text": it[1], "kind": "name"})
            elif isinstance(it, tuple) and it[0] == "snipe_status":
                out.append({"t": "snipe_status", "text": it[1]})
            elif isinstance(it, tuple) and it[0] == "toggleoff":
                out.append({"t": "toggleoff", "key": it[1]})
            elif isinstance(it, tuple):
                out.append({"t": "cmd"})
            else:
                kind = "warn" if "[ALERT]" in it else "ok" if "[giveaway]" in it else "del" if "[deleted]" in it else "info"
                out.append({"t": "notify", "text": it, "kind": kind})
        return out

    def save(self, c):
        g = lambda k: c.get(k, self._cfg.get(k, ""))
        self._cfg.update(token=c["token"], prefix=c["prefix"], keywords=c["keywords"], repo=g("repo"),
                          password=g("password"), snipe_patterns=c.get("snipe_patterns", self._cfg.get("snipe_patterns", [])),
                          snipe_words=g("snipe_words"))
        self._save()

    def set_toggle(self, key, val):
        if key in ("giveaway", "logger", "gifts", "usersniper"):
            self._cfg[key] = bool(val)  # bot shares this dict, so it applies live
            self._save()

    def connect(self, c):
        self.save(c)
        if not self._cfg["token"]:
            return {"error": "Enter a token in Settings first"}
        if self._bot:
            return {}
        self._bot = bot = make_bot(self._cfg)
        self._loop = loop = asyncio.new_event_loop()

        def run():
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(bot.start(self._cfg["token"]))
            except Exception as e:
                log(f"error: {e}")
            if self._bot is bot:  # ended on its own (bad token, network), not via disconnect()
                self._bot = None
                log("Disconnected")

        threading.Thread(target=run, daemon=True).start()
        log("Connecting...")
        return {}

    def disconnect(self):
        if self._bot:
            asyncio.run_coroutine_threadsafe(self._bot.close(), self._loop)
            self._bot = None
            log("Disconnected")

    def servers(self):
        return [{"id": str(g.id), "name": g.name} for g in self._bot.guilds] if self._bot else []

    def channels(self, gid):
        g = self._bot.get_guild(int(gid)) if self._bot else None
        return [{"id": str(c.id), "name": "#" + c.name} for c in g.text_channels] if g else []

    def action(self, name, args=None):
        """Run a command from the menu, same code path as the prefix commands."""
        if not self._bot:
            return {"error": "Connect first"}
        fut = asyncio.run_coroutine_threadsafe(self._bot.actions[name](**(args or {})), self._loop)

        def done(f):
            try:
                log(f"[{name}] {f.result()}")
                logq.put(("cmd",))
            except Exception as e:
                log(f"[{name}] failed: {e}")

        fut.add_done_callback(done)
        return {}

    def check_update(self):
        repo = (self._cfg.get("repo") or DEFAULT_REPO).strip()
        if not repo:
            return {"error": "Set the GitHub repo (owner/name) first"}
        try:
            req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest", headers={"User-Agent": "heart-updater"})
            r = json.load(urllib.request.urlopen(req, timeout=15))
        except Exception as e:
            return {"error": f"Could not check for updates: {e}"}
        asset = next((a["browser_download_url"] for a in r.get("assets", []) if a["name"].endswith(".zip")), None)
        newer = bool(asset) and ver(r["tag_name"]) > ver(VERSION)
        self._update_url = asset if newer else None
        return {"current": VERSION, "latest": r["tag_name"], "newer": newer}

    def install_update(self):
        # shortcut: no signature check on the zip, it is trusted because it comes from your own repo over https
        if not getattr(sys, "frozen", False):
            return {"error": "Updates only work in the built app"}
        if not (self._update_url or "").startswith("https://"):
            return {"error": "Check for updates first"}
        tmp = tempfile.mkdtemp(prefix="heart-update-")
        new = os.path.join(tmp, "new")
        try:
            urllib.request.urlretrieve(self._update_url, os.path.join(tmp, "u.zip"))
            with zipfile.ZipFile(os.path.join(tmp, "u.zip")) as z:
                z.extractall(new)
        except Exception as e:
            return {"error": f"Download failed: {e}"}
        items = os.listdir(new)
        if len(items) == 1 and os.path.isdir(os.path.join(new, items[0])):
            new = os.path.join(new, items[0])
        pid, exe = os.getpid(), os.path.join(HOME, os.path.basename(sys.executable))
        bat = os.path.join(tmp, "update.bat")
        # wait for this app to exit, copy the new files over it (lyly.json and scripts are not in the zip, so they survive), relaunch
        # note: no `timeout` (needs a console) and text mode (adds the CRs itself), both broke the first version of this script
        lines = ["@echo off", ":w", f'tasklist /FI "PID eq {pid}" /NH | find "{pid}" >nul',
                 "if not errorlevel 1 (ping -n 2 127.0.0.1 >nul & goto w)",
                 f'robocopy "{new}" "{HOME}" /E /NFL /NDL /NJH /NJS >nul', f'start "" "{exe}"']
        open(bat, "w").write("\n".join(lines) + "\n")
        subprocess.Popen(["cmd", "/c", bat], creationflags=0x08000000, close_fds=True)  # CREATE_NO_WINDOW (can't be combined with DETACHED_PROCESS)
        self._window.destroy()
        return {}

    def open_scripts(self):
        os.makedirs(SCRIPTS, exist_ok=True)
        os.startfile(SCRIPTS)

    def minimize(self):
        self._window.minimize()

    def close(self):
        self._window.destroy()


if __name__ == "__main__":
    api = Api()
    api._window = webview.create_window("<3", res("ui.html"), js_api=api, width=1000, height=620,
                                        frameless=True, resizable=False, background_color="#050505")
    webview.start()
