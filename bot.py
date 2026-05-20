import discord                  # Main Discord library
import aiohttp                  # Async HTTP for talking to Apps Script
import os                       # For reading environment variables
from dotenv import load_dotenv  # Loads variables from our .env file

# load_dotenv() reads .env and makes its values available via os.getenv().
# We do this so secrets stay out of the source code (and out of git).
load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
APPS_SCRIPT_URL = os.getenv("APPS_SCRIPT_URL")

# Intents declare which event types your bot wants to receive.
# message_content is required to actually read the text of messages.
intents = discord.Intents.default()
intents.message_content = True

client = discord.Client(intents=intents)


@client.event
async def on_ready():
    # Runs once when the bot successfully connects.
    print(f"Logged in as {client.user}")


@client.event
async def on_message(message):
    # Ignore the bot's own messages — otherwise it could trigger itself
    # in a loop if it ever posts something containing a mention.
    if message.author == client.user:
        return

    # Only fire when the bot itself is @mentioned. This is what makes
    # the bot "opt-in" — regular conversations don't trigger it.
    if client.user not in message.mentions:
        return

    # Build the set of people to award stars to.
    # Using a dict keyed by user_id deduplicates automatically — if someone
    # tags themselves, or the same person twice, they only get one star.
    users_to_star = {}

    # The sender always gets a star.
    users_to_star[message.author.id] = {
        "userId": str(message.author.id),
        "username": message.author.display_name,
    }

    # Plus everyone they tagged, skipping bots (including ourselves).
    for user in message.mentions:
        if user.bot:
            continue
        users_to_star[user.id] = {
            "userId": str(user.id),
            "username": user.display_name,
        }

    # dict.values() gives us the user objects; list() converts to a JSON-friendly list.
    payload = {"users": list(users_to_star.values())}

    try:
        # ClientSession manages the underlying HTTP connection.
        # 'async with' ensures it's properly closed even if something errors.
        async with aiohttp.ClientSession() as session:
            async with session.post(APPS_SCRIPT_URL, json=payload) as response:
                # content_type=None disables strict header checking — Apps Script
                # sometimes returns JSON with a text/plain Content-Type.
                result = await response.json(content_type=None)

        if result.get("success"):
            await message.add_reaction("⭐")
        else:
            # Backend ran but returned an error
            print(f"Apps Script error: {result.get('error')}")
            await message.add_reaction("❌")

    except Exception as e:
        # Network failure, JSON parse error, anything unexpected
        print(f"Request failed: {e}")
        await message.add_reaction("❌")


# This call blocks forever, keeping the bot connected to Discord.
client.run(DISCORD_TOKEN)
