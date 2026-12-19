import discord

OTHER = "__other__"
SKIP = "__skip__"

# Only the free-text Q1 is scripted now; Q2–Q4 come from the AI.
BUSINESS_QUESTION = "Tell me about your business or idea 💼 (one or two sentences)"

CORE_FIELDS = ["business", "camera", "weekly_time", "style"]
AI_FIELDS = ["camera", "weekly_time", "style"]  # these are AI-generated after business

# Fallback scripted options if the AI fails to call ask_options
FALLBACK_OPTIONS = {
    "camera": ["Love it", "Okay with short clips", "Rather stay behind the scenes"],
    "weekly_time": ["Under 3 hours", "3 to 7 hours", "8+ hours"],
    "style": ["Funny and energetic", "Calm and expert", "Creative and visual"],
}


def next_missing_field(answered_fields: set, skipped_fields: set):
    """First core field not yet answered and not skipped this session."""
    for field in CORE_FIELDS:
        if field not in answered_fields and field not in skipped_fields:
            return field
    return None


# Kept as a thin alias so the existing tests (tests/test_postini.py) still pass.
def next_core_question(answered_fields: set, skipped_fields: set):
    field = next_missing_field(answered_fields, skipped_fields)
    return (field, "", []) if field else None


class Question(discord.ui.View):
    """Buttons for 1–3 AI options + 'Something else' (+ optional Skip).
    Only the asked user can press them."""

    def __init__(self, user_id: int, field: str, options: list, on_answer,
                 allow_skip: bool = True):
        super().__init__(timeout=600)
        self.user_id, self.field, self.on_answer = user_id, field, on_answer
        for text in options[:3]:
            self.add_item(self._button(text[:80], text))
        self.add_item(self._button("✏️ Something else", OTHER))
        if allow_skip:
            self.add_item(self._button("Skip", SKIP, discord.ButtonStyle.secondary))

    def _button(self, label, value, style=discord.ButtonStyle.primary):
        btn = discord.ui.Button(label=label[:80], style=style)

        async def callback(interaction: discord.Interaction):
            self.stop()
            await self.on_answer(interaction, self.field, value)

        btn.callback = callback
        return btn

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("This button isn't yours.", ephemeral=True)
            return False
        return True