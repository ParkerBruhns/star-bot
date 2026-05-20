import discord
import aiohttp
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
APPS_SCRIPT_URL = os.getenv("APPS_SCRIPT_URL")

# Where we save our "last seen" timestamp between runs.
# pathlib.Path is the modern way to handle file paths in Python —
# cleaner than string concatenation and works on any OS.
STATE_FILE = Path("bot_state.json")

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


# ──────────────────────────────────────────────────────────────────────
# State persistence
# We save a "last seen" timestamp so that when the bot reconnects,
# it can scan back through any messages it missed while offline.
# ──────────────────────────────────────────────────────────────────────

def load_last_seen():
    """Return the datetime of the last message we saw, or None if no state yet."""
    if not STATE_FILE.exists():
        return None
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
        ts = data.get("last_seen")
        # fromisoformat parses our ISO-format timestamp back into a datetime
        return datetime.fromisoformat(ts) if ts else None
    except Exception as e:
        print(f"Could not load state file: {e}")
        return None


def save_last_seen(dt):
    """Write a timestamp to disk so it survives restarts."""
    with open(STATE_FILE, "w") as f:
        json.dump({"last_seen": dt.isoformat()}, f)


# ──────────────────────────────────────────────────────────────────────
# Talking to the Apps Script web app
# ──────────────────────────────────────────────────────────────────────

async def call_apps_script(users):
    """Send a list of user dicts to Apps Script. Returns the parsed response."""
    payload = {"users": users}
    async with aiohttp.ClientSession() as session:
        async with session.post(APPS_SCRIPT_URL, json=payload) as response:
            return await response.json(content_type=None)


async def award_stars_for_message(message):
    """Process a Discord message that mentioned the bot — award stars to
    the sender plus everyone they tagged."""
    users_to_star = {}

    users_to_star[message.author.id] = {
        "userId": str(message.author.id),
        "username": message.author.display_name,
    }
    for user in message.mentions:
        if user.bot:
            continue
        users_to_star[user.id] = {
            "userId": str(user.id),
            "username": user.display_name,
        }

    try:
        result = await call_apps_script(list(users_to_star.values()))
        if result.get("success"):
            await message.add_reaction("⭐")
        else:
            print(f"Apps Script error: {result.get('error')}")
            await message.add_reaction("❌")
    except Exception as e:
        print(f"Error processing message: {e}")
        # The reaction call itself can fail (e.g., we lost permission).
        # Wrap it in its own try so a failure there doesn't mask the real error.
        try:
            await message.add_reaction("❌")
        except Exception:
            pass


# ──────────────────────────────────────────────────────────────────────
# Catch-up: scan for missed mentions after a disconnect
# ──────────────────────────────────────────────────────────────────────

async def catch_up_missed_messages():
    """Read each accessible channel since our last_seen timestamp,
    processing any mentions we missed while offline."""
    last_seen = load_last_seen()

    if last_seen is None:
        # No prior state — this is the bot's first ever run.
        # We *don't* want to scan all of Discord history; just set "now"
        # as our baseline and move on.
        now = datetime.now(timezone.utc)
        save_last_seen(now)
        print("No previous state — starting fresh from now.")
        return

    print(f"Checking for missed messages since {last_seen.isoformat()}...")
    processed = 0
    latest_seen = last_seen

    for guild in client.guilds:
        for channel in guild.text_channels:
            # Make sure the bot has permission to read this channel's history.
            # Skip silently if not — could be a private channel we weren't invited to.
            perms = channel.permissions_for(guild.me)
            if not perms.read_message_history or not perms.view_channel:
                continue

            try:
                # channel.history() is an async iterator over past messages.
                # `after=last_seen` filters to only messages newer than that timestamp.
                # `oldest_first=True` gives us chronological order, so if the bot
                # crashes mid-catchup, we resume from the right place.
                async for msg in channel.history(
                    after=last_seen, limit=None, oldest_first=True
                ):
                    # Track the latest timestamp we've seen, regardless of
                    # whether we act on this message. This avoids re-scanning
                    # the same range of history on the next reconnect.
                    if msg.created_at > latest_seen:
                        latest_seen = msg.created_at

                    if msg.author.bot:
                        continue
                    if client.user not in msg.mentions:
                        continue

                    print(f"  → Catch-up: {msg.author.display_name} in #{channel.name}")
                    await award_stars_for_message(msg)
                    processed += 1

            except discord.Forbidden:
                # Permission denied on this channel — skip and continue.
                continue
            except Exception as e:
                print(f"Error reading #{channel.name}: {e}")
                continue

    save_last_seen(latest_seen)
    print(f"Catch-up complete: processed {processed} missed mention(s).")


# ──────────────────────────────────────────────────────────────────────
# Terminal admin interface
# ──────────────────────────────────────────────────────────────────────

HELP_TEXT = """\
Available commands:
  add <name> [<name> ...]   Award one star to each named person
  help                       Show this message
  quit                       Stop the bot
"""


async def handle_admin_command(line):
    """Parse and execute one line of terminal input."""
    parts = line.split()
    if not parts:
        return

    command, *args = parts  # unpack: first word is command, rest are args
    command = command.lower()

    if command == "help":
        print(HELP_TEXT)

    elif command == "quit":
        print("Shutting down...")
        await client.close()

    elif command == "add":
        if not args:
            print("Usage: add <name> [<name> ...]")
            return
        # Build a payload with just usernames (no userId).
        # Apps Script will look these up by name instead of by ID.
        users = [{"username": name} for name in args]
        try:
            result = await call_apps_script(users)
            if result.get("success"):
                for r in result.get("results", []):
                    new_marker = " (new entry)" if r.get("isNew") else ""
                    print(f"  ⭐ {r['username']}: {r['total']}{new_marker}")
            else:
                print(f"  Error from Apps Script: {result.get('error')}")
        except Exception as e:
            print(f"  Request failed: {e}")

    else:
        print(f"Unknown command: {command}. Type 'help' for options.")


async def stdin_listener():
    """Read from terminal and dispatch commands without blocking the event loop."""
    # When the bot runs as a background service (systemd, etc.) there's no
    # interactive terminal. In that case we just exit this task cleanly.
    if not sys.stdin.isatty():
        print("No interactive terminal — admin commands disabled.")
        return

    print("Admin terminal ready. Type 'help' for commands.")
    loop = asyncio.get_event_loop()

    while not client.is_closed():
        try:
            # input() and sys.stdin.readline() are *blocking* — they freeze
            # whatever thread calls them. discord.py is async and would grind
            # to a halt. run_in_executor pushes the blocking read to a separate
            # thread, freeing the event loop to keep handling Discord events.
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                # EOF (someone closed stdin). Stop the listener gracefully.
                break
            line = line.strip()
            if line:
                await handle_admin_command(line)
        except Exception as e:
            print(f"Admin listener error: {e}")
            await asyncio.sleep(1)


# ──────────────────────────────────────────────────────────────────────
# Discord events
# ──────────────────────────────────────────────────────────────────────

@client.event
async def on_ready():
    print(f"Logged in as {client.user}")
    # on_ready fires on initial connect AND on every reconnect, which is
    # exactly when we want to check for missed messages.
    await catch_up_missed_messages()


@client.event
async def on_message(message):
    if message.author == client.user:
        return

    # Update last_seen on every message we observe, not just mentions.
    # This keeps catch-up efficient: if no one tags the bot for a week,
    # we still don't have to re-scan a week of chatter on next reconnect.
    save_last_seen(message.created_at)

    if client.user not in message.mentions:
        return

    await award_stars_for_message(message)


# ──────────────────────────────────────────────────────────────────────
# Startup
# ──────────────────────────────────────────────────────────────────────

async def main():
    # Launch the stdin listener as a background task. It runs concurrently
    # with the Discord client in the same event loop.
    asyncio.create_task(stdin_listener())
    # client.start() runs until the bot is disconnected/closed.
    await client.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
