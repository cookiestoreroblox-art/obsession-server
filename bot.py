import asyncio
import logging
import os
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import time

import discord
from discord import app_commands
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")  # Load before db reads OPOSSUM_DB.
import db

COOLDOWN_H = int(os.getenv("RESET_COOLDOWN_H", "168"))  # one HWID reset per week
LAUNCHER_PATH = Path(os.getenv("LAUNCHER_PATH", "Obsession-Setup.exe"))
if not LAUNCHER_PATH.is_absolute():
    LAUNCHER_PATH = BASE / LAUNCHER_PATH
LAUNCHER_URL = os.getenv("LAUNCHER_URL", "")
LOG = logging.getLogger("opossum.bot")
WELCOME = (
    "🎉 Your key is activated - welcome to **Obsession**!\n\n"
    "**1.** Use `/getlauncher` to get `Obsession-Setup.exe`.\n"
    "**2.** Run the setup, pick any folder - it creates an `Obsession` folder with everything inside.\n"
    "**3.** Use `/register` with a new Obsession login and a unique password.\n"
    "**4.** Open `Obsession.exe` and sign in - the executor opens in the same window.\n\n"
    "Do **not** use your Roblox, Discord or Windows password. "
    "Your key belongs to your Discord account and your PC. Changed your PC? Use `/resethwid`."
)


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self._keepalive = None

    async def setup_hook(self):
        await self.tree.sync()

    async def on_ready(self):
        print(f"bot ready as {self.user} (id {self.user.id}); guilds: {len(self.guilds)}",
              flush=True)
        try:
            await self.change_presence(status=discord.Status.online,
                                       activity=discord.Game("Obsession | /help"))
        except Exception:
            pass
        if not self._keepalive or self._keepalive.done():
            self._keepalive = asyncio.create_task(self._keep_alive())

    async def _keep_alive(self):
        """Touch our own health endpoint so a free web service is never considered idle.

        Render stops a free service after 15 minutes without traffic; the Discord gateway
        keeps a WebSocket open but that is not always counted, so the bot pings itself.
        """
        base = (os.getenv("RENDER_EXTERNAL_URL") or "https://obsession-9hxy.onrender.com").rstrip("/")
        url = base + "/health"
        while not self.is_closed():
            try:
                await asyncio.to_thread(urllib.request.urlopen, url, None, 20)
            except Exception:
                pass
            await asyncio.sleep(240)


bot = Bot()


DM_HINT = (
    "**Obsession** works right here in DMs.\n\n"
    "`/key <your key>` - activate the key and get the installer\n"
    "`/getlauncher` - get `Obsession-Setup.exe` again\n"
    "`/register <login> <password>` - create your executor account\n"
    "`/resethwid` - move your key to a new PC (once a week)\n"
    "`/help` - install steps, `/info` - what Obsession is\n\n"
    "Tip: the bot also answers in a server channel, not only in DMs."
)
_dm_seen = {}


@bot.event
async def on_message(message):
    """A direct message that is not a command still gets an answer."""
    if message.author.bot or message.guild is not None:
        return
    import time as _time
    now = _time.monotonic()
    who = message.author.id
    if now - _dm_seen.get(who, 0.0) < 8.0:
        return
    _dm_seen[who] = now
    try:
        await message.channel.send(DM_HINT)
    except discord.HTTPException:
        pass


async def send_launcher(i, text):
    limit = i.guild.filesize_limit if i.guild else 10 * 1024 * 1024
    try:
        if LAUNCHER_PATH.is_file() and LAUNCHER_PATH.stat().st_size < limit:
            with LAUNCHER_PATH.open("rb") as stream:
                await i.followup.send(text, file=discord.File(stream, filename="Obsession-Setup.exe"))
            return
    except OSError:
        pass
    if LAUNCHER_URL:
        await i.followup.send(text + f"\n\nDownload: {LAUNCHER_URL}")
    else:
        await i.followup.send(text + "\n\nPackage unavailable. Contact support or retry `/getlauncher`.")


@bot.tree.command(name="key", description="Activate your key and get the Obsession package")
@app_commands.describe(key="The key you received after purchase")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def key(i: discord.Interaction, key: str):
    await i.response.defer()
    if await asyncio.to_thread(db.redeem_key, key, str(i.user.id)):
        await send_launcher(i, WELCOME)
    else:
        await i.followup.send("❌ Invalid, revoked or already activated by another account.")


@bot.tree.command(name="getlauncher", description="Get the Obsession package again")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def launcher(i: discord.Interaction):
    await i.response.defer()
    if await asyncio.to_thread(db.has_active_key, str(i.user.id)):
        await send_launcher(i, "📦 Here is your Obsession package.")
    else:
        await i.followup.send("❌ Activate your key with `/key` first.")


@bot.tree.command(name="register", description="Register an Obsession account (use a unique password)")
@app_commands.describe(login="3-32 ASCII letters, digits or _", password="Unique Obsession password, 6-128 characters")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def register_command(i: discord.Interaction, login: str, password: str):
    await i.response.defer()
    _, err = await asyncio.to_thread(db.register, str(i.user.id), login, password)
    messages = {
        "no_key": "❌ Activate your key first with `/key`.",
        "already_registered": "❌ This Discord account already has an Obsession account.",
        "login_taken": "❌ Login already taken.",
        "invalid_login": "❌ Use 3-32 ASCII letters, digits or _.",
        "invalid_password": "❌ Use a unique password, 6-128 characters.",
    }
    message = "✅ Account created. Sign in through `Obsession.exe`." if err is None else \
        messages.get(err, "❌ Registration failed. Contact support.")
    await i.followup.send(message)


@bot.tree.command(name="resethwid", description="Reset your Obsession PC binding (once a week)")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def resethwid_command(i: discord.Interaction):
    await i.response.defer()
    result = await asyncio.to_thread(db.reset_hwid, str(i.user.id), COOLDOWN_H)
    if result == "ok":
        message = "✅ PC binding reset; old sessions revoked. Sign in on your new PC."
    elif result == "no_account":
        message = "❌ No active registered account. Use `/key`, then `/register`."
    else:
        seconds = int(result.split(":", 1)[1])
        message = f"⏳ Next reset in approximately {(seconds + 3599) // 3600} hours."
    await i.followup.send(message)


@bot.tree.command(name="info", description="What is Obsession?")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def info(i: discord.Interaction):
    text = (
        "**Obsession** - a Roblox executor with its own interface, license and script engine.\n\n"
        "Runs Luau scripts with a Roblox-like environment (`game`, `workspace`, `Instance`, `task`, ...).\n"
        "100% UNC: the same API names as other executors, so script hubs just work.\n"
        "Raw network layer (`raknet`): read and send game packets.\n"
        "HTTP, files, clipboard, metatable hooks, `loadstring` - everything scripts expect.\n"
        "One window: sign in, loading, executor. Tray icon, single instance, no console spam.\n\n"
        "Your key is personal: it binds to your Discord account and your PC (HWID). "
        "Changed the PC? Use `/resethwid` (once a week)."
    )
    await i.response.send_message(text)


@bot.tree.command(name="help", description="How to install Obsession")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def help_command(i: discord.Interaction):
    text = (
        "**How to install**\n\n"
        "**1.** `/key <key>` - activate the key you bought on FunPay.\n"
        "**2.** `/getlauncher` - the bot sends `Obsession-Setup.exe`.\n"
        "**3.** Run the setup and pick any folder (a `Obsession` folder is created inside it).\n"
        "**4.** `/register <login> <password>` - create your Obsession account.\n"
        "**5.** Open `Obsession.exe`, sign in - `Loading update...`, then the executor opens in the same window.\n\n"
        "**Scripts:** paste code and press **Run**, or paste a direct link to a `.lua` file - Obsession downloads and runs it.\n"
        "**Attach:** connects to the running Roblox client; the lamp in the corner turns green with the PID.\n"
        "**Problems:** changed PC -> `/resethwid`. Key invalid -> check you used `/key` on the right Discord account."
    )
    await i.response.send_message(text)


@bot.tree.error
async def command_error(i: discord.Interaction, error: app_commands.AppCommandError):
    LOG.error("Discord command failed; interaction data omitted.")
    text = "❌ Operation failed. Retry later or contact support."
    if i.response.is_done():
        await i.followup.send(text)
    else:
        await i.response.send_message(text)


def main():
    if not 0 <= COOLDOWN_H <= 8760:
        raise SystemExit("RESET_COOLDOWN_H must be between 0 and 8760.")
    if LAUNCHER_URL:
        url = urlsplit(LAUNCHER_URL)
        if url.scheme != "https" or not url.netloc or url.username or url.password:
            raise SystemExit("LAUNCHER_URL must be an HTTPS download URL.")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    token = os.environ.get("DISCORD_TOKEN", "")
    if not token:
        raise SystemExit("Configure DISCORD_TOKEN in the server .env.")
    for attempt in range(5):
        try:
            db.init()
            break
        except Exception as problem:  # a remote database can be slow to answer on a cold start
            LOG.warning("database init attempt %s failed: %s", attempt + 1, problem)
            time.sleep(3)
    else:
        raise SystemExit("database is unavailable")
    # Disable default library logging to avoid serializing interaction payloads.
    bot.run(token)


if __name__ == "__main__":
    main()
