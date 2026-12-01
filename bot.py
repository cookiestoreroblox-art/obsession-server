"""Obsession Discord bot: keys, installer downloads, accounts, PC resets and status.

Every command answers in a server channel *and* in DMs. Nothing is ephemeral, so a
member can follow the install steps together with a friend and never sees the
"only you can see this" hint. Every path sends a message: a database or network
problem gets a friendly retry line instead of a silent "interaction failed".
"""
import asyncio
import json
import logging
import os
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import discord
from discord import app_commands
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")  # Load before db reads OPOSSUM_DB.
import db

LOG = logging.getLogger("obsession.bot")

LAUNCHER_NAME = "Obsession-Setup.exe"
# Public copy of the same installer, used only if the file cannot be uploaded.
FALLBACK_LAUNCHER_URL = (
    "https://github.com/cookiestoreroblox-art/obsession-server/raw/main/" + LAUNCHER_NAME)
API_BASE = (os.getenv("RENDER_EXTERNAL_URL") or "https://obsession-9hxy.onrender.com").rstrip("/")
KEEPALIVE_SECONDS = 240
DM_LIMIT = 10 * 1024 * 1024


def _int_env(name, default, low, high):
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        LOG.warning("%s is not a number; using %s", name, default)
        return default
    if not low <= value <= high:
        LOG.warning("%s is out of range; using %s", name, default)
        return default
    return value


COOLDOWN_H = _int_env("RESET_COOLDOWN_H", 168, 0, 8760)  # one HWID reset per week
LAUNCHER_PATH = Path(os.getenv("LAUNCHER_PATH") or LAUNCHER_NAME)
if not LAUNCHER_PATH.is_absolute():
    LAUNCHER_PATH = BASE / LAUNCHER_PATH
LAUNCHER_URL = (os.getenv("LAUNCHER_URL") or "").strip()

BUSY = ("⚠️ The Obsession service is waking up or briefly unavailable. "
        "Nothing was lost - run the command again in a minute.")
APP_ERROR = ("❌ Something went wrong on our side. Nothing was lost - "
             "try again in a minute or contact support.")

WELCOME = (
    "🎉 Your key is activated - welcome to **Obsession**!\n\n"
    "**1.** Use `/getlauncher` to get `Obsession-Setup.exe`.\n"
    "**2.** Run the setup, pick any folder - it creates an `Obsession` folder with everything inside.\n"
    "**3.** Use `/register` with a new Obsession login and a unique password.\n"
    "**4.** Open `Obsession.exe` and sign in - the executor opens in the same window.\n\n"
    "Do **not** use your Roblox, Discord or Windows password. "
    "Your key belongs to your Discord account and your PC. Changed your PC? Use `/resethwid`."
)

HELP_TEXT = (
    "**How to install Obsession**\n\n"
    "**1.** `/key <key>` - activate the key you bought.\n"
    "**2.** `/getlauncher` - the bot sends `Obsession-Setup.exe` here.\n"
    "**3.** Run the setup and pick any folder (a `Obsession` folder is created inside it).\n"
    "**4.** `/register <login> <password>` - create your Obsession account.\n"
    "**5.** Open `Obsession.exe`, sign in - `Loading update...`, then the executor opens in the same window.\n\n"
    "**Scripts:** paste code and press **Run**, or paste a direct link to a `.lua` file - "
    "Obsession downloads and runs it.\n"
    "**Attach:** connects to the running Roblox client; the lamp in the corner turns green with the PID.\n"
    "**Problems:** changed PC -> `/resethwid`. Key invalid -> check you used `/key` on the right "
    "Discord account.\n\n"
    "**Every command works in DMs too** - just open this bot in your Discord direct messages."
)

INFO_TEXT = (
    "**Obsession** - a Roblox executor with its own interface, license and script engine.\n\n"
    "Runs Luau scripts with a Roblox-like environment (`game`, `workspace`, `Instance`, `task`, ...).\n"
    "100% UNC: the same API names as other executors, so script hubs just work.\n"
    "Raw network layer (`raknet`): read and send game packets.\n"
    "HTTP, files, clipboard, metatable hooks, `loadstring` - everything scripts expect.\n"
    "One window: sign in, loading, executor. Tray icon, single instance, no console spam.\n\n"
    "Your key is personal: it binds to your Discord account and your PC (HWID). "
    "Changed the PC? Use `/resethwid` (once a week)."
)

DM_HINT = (
    "**Obsession** works right here in DMs.\n\n"
    "`/key <your key>` - activate the key and get the installer\n"
    "`/getlauncher` - get `Obsession-Setup.exe` again\n"
    "`/register <login> <password>` - create your executor account\n"
    "`/resethwid` - move your key to a new PC (once a week)\n"
    "`/stats` - service status and your account state\n"
    "`/help` - install steps, `/info` - what Obsession is\n\n"
    "The bot answers in a server channel as well, not only in DMs."
)


class Unavailable(Exception):
    """The database or network failed; the user gets a friendly retry message."""


async def in_thread(function, *arguments):
    """Run a blocking database call without freezing the gateway, and report failures."""
    try:
        return await asyncio.to_thread(function, *arguments)
    except Exception as problem:
        LOG.exception("database call %s failed: %s",
                      getattr(function, "__name__", function), problem)
        raise Unavailable() from None


async def reply(interaction, text, *, path=None):
    """Send one public answer. Never ephemeral: no "only you can see this" hint."""
    if path is None:
        try:
            await interaction.followup.send(text, ephemeral=False)
        except discord.HTTPException as problem:
            LOG.warning("could not deliver the answer: %s", problem)
        return
    try:
        with open(path, "rb") as stream:
            await interaction.followup.send(
                text, file=discord.File(stream, filename=LAUNCHER_NAME), ephemeral=False)
        return
    except (OSError, discord.HTTPException) as problem:
        LOG.warning("the installer could not be uploaded from %s: %s", path, problem)
    await reply(interaction, text + "\n\n" + _launcher_fallback(problem_text=str(problem)))


def _launcher_fallback(problem_text=""):
    if LAUNCHER_URL:
        return f"⬇️ Download the setup here: {LAUNCHER_URL}"
    return ("⬇️ Download the setup here: " + FALLBACK_LAUNCHER_URL +
            "\nIf that link expires, run `/getlauncher` again in a minute.")


async def send_launcher(interaction, text):
    """Attach the production installer, or fall back to a download link."""
    limit = interaction.guild.filesize_limit if interaction.guild else DM_LIMIT
    try:
        if not LAUNCHER_PATH.is_file():
            LOG.warning("installer missing at %s", LAUNCHER_PATH)
            await reply(interaction, text + "\n\n" + _launcher_fallback("file missing"))
            return
        size = LAUNCHER_PATH.stat().st_size
        if size <= 0:
            await reply(interaction, text + "\n\n" + _launcher_fallback("empty file"))
            return
        if size > limit:
            LOG.warning("installer is %s bytes, channel allows %s", size, limit)
            await reply(interaction, text + "\n\n" + _launcher_fallback("file too large"))
            return
        await reply(interaction, text, path=LAUNCHER_PATH)
    except OSError as problem:
        LOG.warning("installer could not be read: %s", problem)
        await reply(interaction, text + "\n\n" + _launcher_fallback(str(problem)))


def probe_api(timeout=5.0):
    """Round-trip to our own /health so /stats can show the API as the app sees it."""
    started = time.monotonic()
    try:
        with urllib.request.urlopen(API_BASE + "/health", timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        elapsed = int((time.monotonic() - started) * 1000)
        return payload.get("ok") is True, elapsed
    except Exception as problem:
        LOG.warning("health probe failed: %s", problem)
        return False, None


def _snapshot(discord_id):
    started = time.monotonic()
    totals = db.usage_stats()
    state = db.account_status(discord_id, COOLDOWN_H)
    return totals, state, int((time.monotonic() - started) * 1000)


def human_gap(seconds):
    if seconds <= 0:
        return "ready now"
    hours = (seconds + 3599) // 3600
    if hours < 24:
        return f"in {hours} h"
    days, hours = divmod(hours, 24)
    return f"in {days} d {hours} h" if hours else f"in {days} d"


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self._keepalive = None

    async def setup_hook(self):
        # One background task for the whole process; it starts before the gateway is ready
        # so the free instance never sees 15 idle minutes even while Discord reconnects.
        self._keepalive = asyncio.create_task(self._keep_alive())
        try:
            synced = await self.tree.sync()
            LOG.info("synced %d slash commands (guild, DM and user install)", len(synced))
        except discord.HTTPException as problem:
            LOG.warning("command sync failed, retrying on the next start: %s", problem)

    async def on_ready(self):
        print(f"bot ready as {self.user} (id {self.user.id}); guilds: {len(self.guilds)}",
              flush=True)
        LOG.info("bot ready as %s; %d guilds", self.user, len(self.guilds))
        try:
            await self.change_presence(status=discord.Status.online,
                                       activity=discord.Game("Obsession | /help"))
        except discord.HTTPException:
            pass

    async def on_error(self, event, *args, **kwargs):
        LOG.exception("unhandled error in the %s event", event)

    async def _keep_alive(self):
        """Touch our own health endpoint so the free web service is never idle.

        Render stops a free service after 15 minutes without traffic. The Discord
        gateway keeps an outbound socket open, which is not counted as traffic, so the
        bot pings itself every 240 s. One summary line an hour keeps the log readable
        while still proving the loop is alive; every failure is logged immediately.
        """
        url = API_BASE + "/health"
        pings, failures, last_log = 0, 0, 0.0
        LOG.info("keep-alive started, pinging %s every %ss", url, KEEPALIVE_SECONDS)
        while not self.is_closed():
            try:
                await asyncio.to_thread(urllib.request.urlopen, url, None, 20)
                pings += 1
            except asyncio.CancelledError:
                raise
            except Exception as problem:
                failures += 1
                LOG.warning("keep-alive ping %d failed: %s", pings + failures, problem)
            now = time.monotonic()
            if now - last_log >= 3600 or (last_log == 0.0 and pings):
                last_log = now
                LOG.info("keep-alive: %d pings ok, %d failed so far", pings, failures)
            await asyncio.sleep(KEEPALIVE_SECONDS)


bot = Bot()
_dm_seen = {}


@bot.event
async def on_message(message):
    """A direct message that is not a command still gets an answer."""
    if message.author.bot or message.guild is not None:
        return
    now = time.monotonic()
    who = message.author.id
    if now - _dm_seen.get(who, 0.0) < 8.0:
        return
    _dm_seen[who] = now
    if len(_dm_seen) > 5000:  # keep the de-duplication table small on a long-lived process
        for stale in [k for k, v in _dm_seen.items() if now - v > 60.0]:
            _dm_seen.pop(stale, None)
    try:
        await message.channel.send(DM_HINT)
    except discord.HTTPException as problem:
        LOG.warning("could not answer a DM: %s", problem)


@bot.tree.command(name="key", description="Activate your key and get the Obsession package")
@app_commands.describe(key="The key you received after purchase")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def key_command(interaction: discord.Interaction, key: str):
    await interaction.response.defer()
    try:
        ok = await in_thread(db.redeem_key, key, str(interaction.user.id))
    except Unavailable:
        await reply(interaction, BUSY)
        return
    if ok:
        await send_launcher(interaction, WELCOME)
    else:
        await reply(
            interaction,
            "❌ This key does not work: it is unknown, revoked, or already used by another "
            "Discord account.\nKeys look like `OBSENS-XXXXX-XXXXX-XXXXX-XXXXX`. "
            "Check the key you received and run `/key` again.")


@bot.tree.command(name="getlauncher", description="Get the Obsession package again")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def launcher_command(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        active = await in_thread(db.has_active_key, str(interaction.user.id))
    except Unavailable:
        await reply(interaction, BUSY)
        return
    if active:
        await send_launcher(interaction, "📦 Here is your Obsession package. Run the setup, "
                                        "then open `Obsession.exe`.")
    else:
        await reply(interaction, "❌ No active key on this Discord account yet. "
                                 "Activate one with `/key <your key>` and the package comes with it.")


@bot.tree.command(name="register", description="Register an Obsession account (use a unique password)")
@app_commands.describe(login="3-32 ASCII letters, digits or _",
                       password="Unique Obsession password, 6-128 characters")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def register_command(interaction: discord.Interaction, login: str, password: str):
    await interaction.response.defer()
    try:
        _, error = await in_thread(db.register, str(interaction.user.id), login, password)
    except Unavailable:
        await reply(interaction, BUSY)
        return
    messages = {
        "no_key": "❌ Activate your key first with `/key <your key>`.",
        "already_registered": "❌ This Discord account already has an Obsession account. "
                              "Sign in through `Obsession.exe`; forgotten the password? Contact support.",
        "login_taken": "❌ That login is already taken. Try another one.",
        "invalid_login": "❌ Use 3-32 ASCII letters, digits or `_`.",
        "invalid_password": "❌ Use a unique password of 6-128 characters.",
    }
    if error is None:
        text = (f"✅ Account `{login}` created. Open `Obsession.exe` and sign in with it.\n"
                "Keep this password private and never reuse your Discord password.")
    else:
        text = messages.get(error, "❌ Registration failed. Contact support.")
    await reply(interaction, text)


@bot.tree.command(name="resethwid", description="Reset your Obsession PC binding (once a week)")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def resethwid_command(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        result = await in_thread(db.reset_hwid, str(interaction.user.id), COOLDOWN_H)
    except Unavailable:
        await reply(interaction, BUSY)
        return
    if result == "ok":
        text = "✅ PC binding reset and old sessions closed. Sign in on the new PC."
    elif result == "no_account":
        text = "❌ No active account to reset. Use `/key <your key>`, then `/register`."
    elif result.startswith("cooldown:"):
        left = int(result.split(":", 1)[1])
        text = (f"⏳ You already reset this week. Next reset {human_gap(left)}. "
                f"Each account gets one reset every {COOLDOWN_H // 24} days.")
    else:
        text = "❌ Reset failed. Contact support."
    await reply(interaction, text)


@bot.tree.command(name="stats", description="Service status, client build and your account state")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def stats_command(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        totals, state, latency = await in_thread(_snapshot, str(interaction.user.id))
    except Unavailable:
        await reply(interaction, BUSY)
        return
    api_ok, api_ms = await asyncio.to_thread(probe_api)
    try:
        release = await in_thread(db.latest_client_version)
    except Unavailable:
        release = None

    backend = "Turso/libSQL" if db.use_remote() else "local SQLite"
    lines = ["📊 **Obsession status**", ""]
    lines.append(f"🟢 Service: online and answering")
    lines.append(f"🛰️ Licence API: {'ok (' + str(api_ms) + ' ms)' if api_ok else 'not answering'}"
                 f" · Database: {backend} ({latency} ms)")
    lines.append(f"🗝️ Keys activated: {totals['keys_active']} of {totals['keys_total']}"
                 f" · 👤 Accounts: {totals['accounts']}"
                 f" · ⚡ Active sessions: {totals['sessions']}")
    if release:
        lines.append(f"🧩 Client build: `{release['client_version']}` "
                     f"for Roblox `{release['roblox_version']}`")
    else:
        lines.append("🧩 Client build: no release published yet")

    lines.append("")
    if not state["key"] and not state["login"]:
        lines.append("**You:** no key yet - start with `/key <your key>`.")
    else:
        you = [f"key {'✅' if state['key'] else '❌'}",
               f"login `{state['login']}`" if state["login"] else "no account yet - use `/register`"]
        if state["login"]:
            you.append(f"PC {'bound ✅' if state['bound'] else 'not bound yet'}")
            if state["revoked"]:
                you.append("key revoked ❌")
            else:
                you.append(f"HWID reset {human_gap(state['next_reset'] - int(time.time()))}")
        lines.append("**You:** " + " · ".join(you))
    await reply(interaction, "\n".join(lines))


@bot.tree.command(name="info", description="What is Obsession?")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def info_command(interaction: discord.Interaction):
    await interaction.response.defer()
    await reply(interaction, INFO_TEXT)


@bot.tree.command(name="help", description="How to install Obsession")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def help_command(interaction: discord.Interaction):
    await interaction.response.defer()
    await reply(interaction, HELP_TEXT)


@bot.tree.error
async def command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    LOG.error("slash command failed: %r", error)
    try:
        if interaction.response.is_done():
            await reply(interaction, APP_ERROR)
        else:
            await interaction.response.send_message(APP_ERROR, ephemeral=False)
    except discord.HTTPException as problem:
        LOG.warning("could not report a command failure: %s", problem)


def init_database():
    """Turso can be cold or rate-limited at boot, so retry with backoff before dying."""
    attempts = _int_env("DB_INIT_ATTEMPTS", 10, 1, 30)
    delay = 2.0
    for attempt in range(1, attempts + 1):
        try:
            db.init()
            LOG.info("database ready (%s)", "Turso/libSQL" if db.use_remote() else "local SQLite")
            return
        except Exception as problem:
            LOG.warning("database init attempt %d/%d failed: %s", attempt, attempts, problem)
            if attempt == attempts:
                break
            time.sleep(delay)
            delay = min(delay * 1.5, 8.0)
    raise SystemExit("database is unavailable after %d attempts" % attempts)


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    if LAUNCHER_URL:
        url = urlsplit(LAUNCHER_URL)
        if url.scheme != "https" or not url.netloc or url.username or url.password:
            raise SystemExit("LAUNCHER_URL must be an HTTPS download URL.")
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Configure DISCORD_TOKEN in the server .env.")
    try:
        size = LAUNCHER_PATH.stat().st_size
        LOG.info("installer %s (%s bytes)", LAUNCHER_PATH.name, size)
    except OSError:
        LOG.warning("installer missing at %s; /getlauncher will send a download link",
                    LAUNCHER_PATH)
    init_database()
    # log_handler=None: this module already configures one timestamped handler, so the
    # library would otherwise print every record twice.
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
