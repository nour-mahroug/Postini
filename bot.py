import asyncio
import logging
import os
import time
from collections import defaultdict, deque

import discord
from dotenv import load_dotenv

import agent
import db
import onboarding
from onboarding import OTHER, SKIP, Question

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s", level=logging.INFO
)
log = logging.getLogger("postini")

FALLBACK = "I'm having trouble thinking right now, try again in a minute 🌸"

# --- simple per-user rate limit (protects your LLM quota when many people use the bot)
RATE_LIMIT = 10      # messages ...
RATE_WINDOW = 60     # ... per 60 seconds, per user
_recent = defaultdict(deque)

# --- small in-memory state (lost on restart, which is fine: onboarding just resumes)
awaiting = {}                      # user_id -> (field, in_onboarding): next text is that answer
skipped = defaultdict(set)         # user_id -> fields skipped this session


def _rate_limited(user_id: int) -> bool:
    now = time.monotonic()
    q = _recent[user_id]
    while q and now - q[0] > RATE_WINDOW:
        q.popleft()
    if len(q) >= RATE_LIMIT:
        return True
    q.append(now)
    return False


def split_message(text: str, limit: int = 1900) -> list:
    """Discord refuses messages over 2000 characters: cut at line breaks."""
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks or [""]


# ---------------------------------------------------------------- buttons
class ConfirmDelete(discord.ui.View):
    """Yes/No buttons. Only the person who asked can press them."""

    def __init__(self, user_id: int):
        super().__init__(timeout=60)
        self.user_id = user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "This button isn't yours.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Yes, delete everything", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        db.delete_user_data(interaction.user.id)      # identity = the person who clicked
        awaiting.pop(interaction.user.id, None)
        skipped.pop(interaction.user.id, None)
        log.info("User data deleted (id=%s)", interaction.user.id)
        self.stop()
        await interaction.response.edit_message(
            content="Done. Everything about you is deleted. Send `!start` any time to begin again 🌸",
            view=None,
        )

    @discord.ui.button(label="No, keep it", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Okay, nothing was deleted 💌", view=None)


class DraftButtons(discord.ui.View):
    """Approve / Edit / Skip under a draft. Logged as feedback (the learning signal)."""

    def __init__(self, user_id: int, post_id: int):
        super().__init__(timeout=3600)
        self.user_id, self.post_id = user_id, post_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("This draft isn't yours.", ephemeral=True)
            return False
        return True

    async def _log(self, interaction, action, status, label):
        db.add_feedback(self.user_id, self.post_id, action)
        db.set_post_status(self.user_id, self.post_id, status)
        self.stop()
        await interaction.response.edit_message(view=None)
        await interaction.followup.send(label)

    @discord.ui.button(label="✅ Approve", style=discord.ButtonStyle.success)
    async def approve(self, interaction, button):
        await self._log(interaction, "approve", "approved",
                        "Approved ✅ It's yours to post. I never publish anything myself 💌")

    @discord.ui.button(label="✏️ Edit", style=discord.ButtonStyle.primary)
    async def edit(self, interaction, button):
        await self._log(interaction, "edit", "edited",
                        "Okay ✏️ Tell me what to change and I'll redo it.")

    @discord.ui.button(label="⏭ Skip", style=discord.ButtonStyle.secondary)
    async def skip(self, interaction, button):
        await self._log(interaction, "skip", "skipped",
                        "Skipped ⏭ I'll remember it wasn't your thing.")


# ---------------------------------------------------------------- onboarding flow
async def ask_question(send, user_id, field, question, options,
                       onboarding_flow, allow_skip=True):
    """Show one question. send(content, view=None) is how to post it."""
    if options is None:                       # free-text question
        awaiting[user_id] = (field, onboarding_flow)
        await send(question)
        return

    async def on_answer(interaction, fld, value):
        await handle_answer(interaction, user_id, fld, value, onboarding_flow)

    await send(question, view=Question(user_id, field, options, on_answer,
                                       allow_skip=allow_skip))


async def _ai_question_for(send, user_id, field, allow_skip=True):
    business = db.get_profile_field(user_id, "business")
    business_text = business["value"] if business else "a small business"

    prompt = (
        f"ONBOARDING STEP (not a chat reply). The user's business: {business_text}. "
        f"Call the ask_options tool exactly ONCE with field=\"{field}\" to ask about their {field}. "
        f"Generate 2-3 short button labels (max 5 words each) SPECIFIC to this business. "
        f"Do not draft a post. Do not write any other text."
    )
    try:
        result = await asyncio.to_thread(agent.respond, user_id, prompt, save_history=False)
    except Exception:
        log.exception("AI onboarding question failed (user=%s)", user_id)
        result = None

    if result and result.questions:
        q = result.questions[0]
        await ask_question(send, user_id, field, q["question"], q["options"],
                           onboarding_flow=True, allow_skip=allow_skip)
        return

    await ask_question(send, user_id, field, f"Quick question about your {field} ✨",
                       onboarding.FALLBACK_OPTIONS.get(field, []),
                       onboarding_flow=True, allow_skip=allow_skip)


async def next_onboarding_step(send, user_id):
    answered = {r["field"] for r in db.get_profile(user_id)}
    field = onboarding.next_missing_field(answered, skipped[user_id])
    if field is None:
        await send("All set ✨ Ask me for post ideas, e.g. *\"give me 3 post ideas for this week\"*.")
        return
    await _ai_question_for(send, user_id, field,
                           allow_skip=(field != "business"))

async def handle_answer(interaction, user_id, field, value, onboarding_flow):
    """A button was pressed on a question card."""
    send = interaction.followup.send
    if value == SKIP:
        skipped[user_id].add(field)
        await interaction.response.edit_message(content=f"~~{field}~~ ⏭ skipped", view=None)
    elif value == OTHER:
        awaiting[user_id] = (field, onboarding_flow)
        await interaction.response.edit_message(content=f"{field}: something else ✍️", view=None)
        await send("Type your answer in a few words 🌸")
        return
    else:
        db.set_profile(user_id, field, value, "stated", 1.0)     # tapped = stated
        await interaction.response.edit_message(content=f"✅ {field}: {value}", view=None)

    if onboarding_flow:
        await next_onboarding_step(send, user_id)
    elif value != SKIP:
        await send("Saved 💌")


# ---------------------------------------------------------------- commands
async def cmd_start(message: discord.Message):
    user = message.author
    send = message.channel.send
    if db.register_user(user.id, user.name):
        log.info("New user registered (id=%s)", user.id)
        await send(
            "Hi, I'm Postini 💌 your social media sidekick.\n\n"
            "🔒 This chat is private: I only store what you tell me "
            "(your business, preferences, drafts) and only you can see it.\n"
            "• `!profile` shows everything I know about you\n"
            "• `!forget <field>` removes one thing\n"
            "• `!deletemydata` erases it all\n"
            "My AI brain is connected, so your messages are sent to the AI "
            "provider to write replies.\n\n"
            "Let me learn about you first (4 quick questions) 👇"
        )
    else:
        await send("Welcome back! 💌")
    skipped[user.id].clear()                 # skipped questions can be asked again
    await next_onboarding_step(send, user.id)


async def cmd_profile(message: discord.Message):
    rows = db.get_profile(message.author.id)     # ONLY this user's rows
    if not rows:
        await message.channel.send("I don't know anything about you yet 🌸")
        return
    lines = ["Here's everything I know about you:"]
    for r in rows:
        tag = "you said" if r["source"] == "stated" else "my guess"
        lines.append(f"• {r['field']}: {r['value']} ({tag})")
    await message.channel.send("\n".join(lines))


async def cmd_forget(message: discord.Message, arg: str):
    field = arg.strip().lower().replace(" ", "_")
    if not field:
        await message.channel.send("Tell me which one, e.g. `!forget style` (see `!profile`).")
    elif db.delete_profile_field(message.author.id, field):
        await message.channel.send(f"Forgot **{field}** 🌸")
    else:
        await message.channel.send(f"I don't have **{field}** saved.")


async def cmd_trend(message: discord.Message, arg: str):
    text = arg.strip()[:300]
    if not text:
        await message.channel.send(
            "Paste what you're seeing, e.g. `!trend sound: <name> on TikTok` 📌\n"
            "I have no live access to the apps, so I only use what you give me.")
        return
    db.add_trend(message.author.id, text, "user")
    await message.channel.send("Saved 📌 (from you). I'll use it when I plan and draft.")


async def cmd_delete(message: discord.Message):
    await message.channel.send(
        "This erases your profile, drafts, trends, reminders, check-ins and chat history. Are you sure?",
        view=ConfirmDelete(message.author.id),
    )


async def save_awaited_answer(message: discord.Message, text: str):
    """The user typed the answer we were waiting for (business, or 'something else')."""
    user_id = message.author.id
    field, onboarding_flow = awaiting.pop(user_id)
    db.set_profile(user_id, field, text[:300], "stated", 1.0)    # typed = stated
    send = message.channel.send
    await send(f"✅ {field}: {text[:300]}")
    if onboarding_flow:
        await next_onboarding_step(send, user_id)


async def run_agent(message: discord.Message, text: str):
    user_id = message.author.id
    try:
        async with message.channel.typing():
            result = await asyncio.to_thread(agent.respond, user_id, text)
    except Exception:
        log.exception("agent failed (user=%s)", user_id)      # never logs keys or tokens
        await message.channel.send(FALLBACK)
        return

    if result.plan:
        for chunk in split_message(result.plan):
            await message.channel.send(chunk)
    if result.text:
        for chunk in split_message(result.text):
            await message.channel.send(chunk)
    for post_id, card in result.drafts:
        await message.channel.send(card, view=DraftButtons(user_id, post_id))
    for q in result.questions:
        await ask_question(message.channel.send, user_id, q["field"], q["question"],
                           q["options"], onboarding_flow=False)
# ---------------------------------------------------------------- bot
intents = discord.Intents.default()   # DMs work without any privileged intent
client = discord.Client(intents=intents)


@client.event
async def on_ready():
    log.info("Postini is online as %s. Press Ctrl+C to stop.", client.user)


@client.event
async def on_message(message: discord.Message):
    # Private DMs only: ignore bots and anything written in servers.
    if message.author.bot or message.guild is not None:
        return
    text = (message.content or "").strip()
    if not text:
        return

    user_id = message.author.id

    # gate 1: rate limit (saves your LLM quota)
    if _rate_limited(user_id):
        await message.channel.send("Whoa, slow down a little 🌸 Try again in a minute.")
        return

    parts = text.split(maxsplit=1)
    command = parts[0].lower()
    arg = parts[1] if len(parts) > 1 else ""

    # gate 2: unregistered users can only use !start
    if command != "!start" and db.get_user(user_id) is None:
        await message.channel.send("Send `!start` to meet Postini 💌")
        return

    if command.startswith("!"):
        awaiting.pop(user_id, None)          # a command cancels a pending answer

    if command == "!start":
        await cmd_start(message)
    elif command == "!profile":
        await cmd_profile(message)
    elif command == "!forget":
        await cmd_forget(message, arg)
    elif command == "!trend":
        await cmd_trend(message, arg)
    elif command == "!deletemydata":
        await cmd_delete(message)
    elif command.startswith("!"):
        await message.channel.send("I don't know that command. Try `!profile`, `!trend`, `!forget` or `!deletemydata` 🌸")
    elif user_id in awaiting:
        await save_awaited_answer(message, text)
    else:
        await run_agent(message, text)


def main():
    if not TOKEN:
        raise SystemExit("DISCORD_TOKEN is missing. Put it in your .env file.")
    db.init()
    client.run(TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
