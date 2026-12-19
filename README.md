# Postini (TYB Academy checkpoint)

Discord DM agent that drafts social posts. Core (agent/llm/tools/db) is separate from the Discord adapter (bot.py).

## Run
1. Put the folder OUTSIDE OneDrive. Copy `.env.example` to `.env` and fill:
   `DISCORD_TOKEN`, `LLM_API_KEY`, `LLM_MODEL` (exact ID copied from Google AI Studio), `TIMEZONE`.
2. `pip install -r requirements.txt`
3. `python tests/test_postini.py`   (no keys needed, should end with "All ... checks passed")
4. `python bot.py`  then DM the bot `!start`.

## Files
bot.py (Discord) | agent.py (context + tool loop) | llm.py (only file that calls the model)
tools.py (what the model may do) | db.py (SQLite, every query filters by user_id)
onboarding.py (4 scripted button questions) | prompts/system_prompt.md
