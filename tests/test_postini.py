"""Run:  python tests/test_postini.py     (no tokens or API keys needed)"""
import asyncio, importlib, os, sys, tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("TIMEZONE", "Africa/Tunis")

import db
db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
db.init()

import agent, llm, tools, onboarding
from tools import Ctx, run_tool

A, B = 111, 222
db.register_user(A, "alice"); db.register_user(B, "bob")
passed = 0
def ok(name, cond):
    global passed
    assert cond, f"FAIL: {name}"
    passed += 1
    print(f"  ok  {name}")

# ------------------------------------------------------------------ DB
print("DB isolation")
db.set_profile(A, "business", "cafe in Tunis"); db.set_profile(B, "business", "clothing brand")
pid = db.add_post(A, "Instagram", "hook", "cap", "#a", "Fri 18:00", "why")
db.add_trend(A, "sound X", "user"); db.add_message(A, "user", "secret-A")
ok("B sees only own profile", [r["value"] for r in db.get_profile(B)] == ["clothing brand"])
ok("B cannot read A's post", db.get_post(B, pid) is None)
ok("B cannot change A's post", db.set_post_status(B, pid, "approved") is False and db.get_post(A, pid)["status"] == "draft")
ok("B has no trends / messages of A", db.get_recent_trends(B) == [] and db.get_recent_messages(B) == [])
db.delete_user_data(B)
ok("deleting B leaves A intact", len(db.get_profile(A)) == 1 and db.get_user(A) is not None and db.get_user(B) is None)
db.register_user(B, "bob")
for i in range(db.HISTORY_KEEP + 5): db.add_message(B, "user", f"m{i}")
ok("history trimmed to HISTORY_KEEP", len(db.get_recent_messages(B, 1000)) == db.HISTORY_KEEP)
db.delete_user_data(B); db.register_user(B, "bob")

# ------------------------------------------------------------------ tools
print("Tools")
ctxA = Ctx(user_id=A)
r = run_tool(ctxA, "update_profile", {"field": "style", "value": "calm", "source": "stated"})
ok("stated saved", r.get("ok") and db.get_profile_field(A, "style")["source"] == "stated")
r = run_tool(ctxA, "update_profile", {"field": "style", "value": "funny", "source": "inferred", "confidence": 0.6})
ok("guess cannot overwrite stated", r.get("ok") is False and db.get_profile_field(A, "style")["value"] == "calm")
r = run_tool(ctxA, "update_profile", {"field": "likes_edu", "value": "yes", "source": "inferred", "confidence": 7})
ok("confidence clamped to 1", db.get_profile_field(A, "likes_edu")["confidence"] == 1.0)
ok("bad field name rejected", "error" in run_tool(ctxA, "update_profile", {"field": "x; DROP TABLE", "value": "v", "source": "stated"}))
ok("user_id from model is ignored", run_tool(Ctx(user_id=B), "update_profile", {"field": "style", "value": "v", "source": "stated", "user_id": A}).get("ok") and db.get_profile_field(A, "style")["value"] == "calm")
db.delete_profile_field(B, "style")
gaps = run_tool(ctxA, "get_gaps", {})
ok("gaps: camera+weekly_time missing, guess unconfirmed", set(gaps["missing"]) == {"camera", "weekly_time"} and "likes_edu" in gaps["unconfirmed_guesses"])
ok("one question per turn", run_tool(ctxA, "ask_options", {"field": "camera", "question": "q?", "options": ["a", "b"]}).get("ok")
   and "error" in run_tool(ctxA, "ask_options", {"field": "x", "question": "q?", "options": ["a", "b"]}))
d = {"hook": "H", "caption": "C", "hashtags": ["latte", "#art", "x y"], "best_time": "Fri 18:00", "platform": "tiktok", "why": "W"}
for _ in range(3): run_tool(ctxA, "draft_post", d)
ok("max 3 drafts per turn", "error" in run_tool(ctxA, "draft_post", d) and len(ctxA.drafts) == 3)
row = db.get_post(A, ctxA.drafts[0])
ok("platform normalised + hashtags cleaned", row["platform"] == "TikTok" and row["hashtags"] == "#latte #art #xy")
ok("bad platform rejected", "error" in run_tool(Ctx(user_id=A), "draft_post", {**d, "platform": "Facebook"}))
ok("missing argument is an error, not a crash", "error" in run_tool(Ctx(user_id=A), "draft_post", {"hook": "only hook"}))
ok("unknown tool is an error", "error" in run_tool(ctxA, "send_money", {}))
card = tools.format_draft(row)
ok("fixed format enforced by code", card.startswith("🎯 Hook: H") and "🕒 Best time" in card and "📱 Platform: TikTok" in card)
ok("get_trends says no live data", "No live data" in run_tool(Ctx(user_id=B), "get_trends", {})["note"])
run_tool(Ctx(user_id=B), "save_trend", {"text": "sound: Soft Launch", "source": "TikTok Creative Center"})
t = run_tool(Ctx(user_id=B), "get_trends", {})["trends"][0]
ok("trend label shows source", t.startswith("🔎 from TikTok Creative Center"))
db.delete_user_data(B); db.register_user(B, "bob")

# ------------------------------------------------------------------ agent loop
print("Agent loop (fake LLM)")
real_chat = llm.chat
script = []
def fake_chat(system, messages, tool_specs=None):
    fake_chat.seen.append((system, list(messages)))
    return script.pop(0)
fake_chat.seen = []
llm.chat = fake_chat
db.set_profile(B, "camera", "Rather stay behind the scenes", "stated")
db.add_trend(B, "sound: Soft Launch", "TikTok Creative Center")
script[:] = [
    llm.LLMReply(tool_calls=[{"name": "draft_post", "args": d}, {"name": "draft_post", "args": d}], raw="RAW1"),
    llm.LLMReply(text="Two faceless ideas, based on your answers 💡"),
]
res = agent.respond(B, "give me 2 post ideas")
sys_prompt, msgs = fake_chat.seen[0]
ok("system prompt + B's context only", "behind the scenes" in sys_prompt and "TikTok Creative Center" in sys_prompt and "cafe in Tunis" not in sys_prompt and "secret-A" not in sys_prompt)
ok("trend carries a source label", "🔎 from TikTok Creative Center" in sys_prompt)
ok("now block has timezone", "Africa/Tunis" in sys_prompt)
ok("2 drafts + final text", len(res.drafts) == 2 and "faceless" in res.text)
ok("tool result goes back to the model", fake_chat.seen[1][1][-1]["role"] == "tool" and fake_chat.seen[1][1][-2]["raw"] == "RAW1")
ok("history saved (drafts included)", "🎯 Hook" in db.get_recent_messages(B, 2)[-1]["text"])
script[:] = [llm.LLMReply(text="I can't see live TikTok data 📌")]
agent.respond(B, "what's #1 on tiktok?")
ok("history is sent next turn", any("give me 2 post ideas" in m.get("text", "") for m in fake_chat.seen[-1][1]))
script[:] = [llm.LLMReply(tool_calls=[{"name": "get_trends", "args": {}}], raw="R")] * 10
res = agent.respond(B, "loop forever")
ok("tool loop is capped, still answers", len(script) == 10 - agent.MAX_TOOL_ROUNDS and res.text)
script[:] = [llm.LLMReply(text="")]
res = agent.respond(B, "hello?")
ok("empty model reply gets a friendly fallback", "say that again" in res.text)
llm.chat = real_chat                       # restore the real function

# ------------------------------------------------------------------ llm.py conversion
print("llm.py message conversion (fake Gemini client)")
from google.genai import types
calls = {}
class FakeModels:
    def generate_content(self, model, contents, config):
        calls.update(model=model, contents=contents, config=config)
        parts = [types.Part(text="hidden reasoning", thought=True),
                 types.Part(text="Hello!"),
                 types.Part(function_call=types.FunctionCall(name="get_trends", args={}))]
        return SimpleNamespace(candidates=[SimpleNamespace(content=types.Content(role="model", parts=parts))])
llm._client = SimpleNamespace(models=FakeModels()); llm.MODEL = "test-model"
model_turn = types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name="get_trends", args={}))])
reply = llm.chat("SYS", [
    {"role": "user", "text": "hi"}, {"role": "assistant", "text": "yo"},
    {"role": "model_raw", "raw": model_turn},
    {"role": "tool", "results": [{"name": "get_trends", "response": {"trends": []}}]},
], tools.TOOL_SPECS)
c = calls["contents"]
ok("roles map to user/model/model/user", [x.role for x in c] == ["user", "model", "model", "user"])
ok("tool result becomes a function_response", c[3].parts[0].function_response.name == "get_trends")
ok("model id + system prompt passed", calls["model"] == "test-model" and calls["config"].system_instruction == "SYS")
ok("all tools declared, auto-calling off", len(calls["config"].tools[0].function_declarations) == len(tools.TOOL_SPECS)
   and calls["config"].automatic_function_calling.disable is True)
ok("tool call parsed, thought text hidden", reply.tool_calls == [{"name": "get_trends", "args": {}}] and reply.text == "Hello!")
ok("raw model turn kept for the next call", reply.raw is not None)
llm._client = None; llm.MODEL = None; llm.API_KEY = None
try:
    llm.chat("s", [], None); ok("missing key raises", False)
except RuntimeError as e:
    ok("missing key raises a clear error", "LLM_API_KEY" in str(e))

# ------------------------------------------------------------------ Discord layer
print("Discord layer (fake interactions)")
import bot
ok("split_message stays under 2000", all(len(x) <= 1900 for x in bot.split_message("line\n" * 800 + "x" * 5000)))
ok("split_message keeps short text whole", bot.split_message("hi") == ["hi"])
ok("onboarding order and skipping", onboarding.next_core_question(set(), set())[0] == "business"
   and onboarding.next_core_question({"business"}, {"camera"})[0] == "weekly_time"
   and onboarding.next_core_question({"business", "camera", "weekly_time", "style"}, set()) is None)
bot._recent.clear()
ok("rate limit: 10 pass, 11th blocked", [bot._rate_limited(5) for _ in range(11)] == [False] * 10 + [True])

def fake_interaction(uid):
    log = []
    async def edit_message(**kw): log.append(("edit", kw))
    async def send_message(*a, **kw): log.append(("private", a))
    async def followup(*a, **kw): log.append(("followup", a))
    return SimpleNamespace(user=SimpleNamespace(id=uid), log=log,
        response=SimpleNamespace(edit_message=edit_message, send_message=send_message),
        followup=SimpleNamespace(send=followup))

async def discord_tests():
    post = db.add_post(A, "Instagram", "h", "c", "#t", "Fri", "w")
    v = bot.DraftButtons(A, post)
    ok("stranger cannot press my buttons", await v.interaction_check(fake_interaction(B)) is False)
    ok("owner can press", await v.interaction_check(fake_interaction(A)) is True)
    await v.skip.callback(fake_interaction(A))
    ok("Skip logs feedback and status", db.behavior_counts(A)["skip"] == 1 and db.get_post(A, post)["status"] == "skipped")
    post2 = db.add_post(A, "TikTok", "h", "c", "#t", "Sat", "w")
    await bot.DraftButtons(A, post2).approve.callback(fake_interaction(A))
    ok("Approve logs feedback and status", db.behavior_counts(A)["approve"] == 1 and db.get_post(A, post2)["status"] == "approved")

    # onboarding answer by button: saved as stated, then next question is shown
    sent = []
    async def fake_send(content, view=None): sent.append(content)
    inter = fake_interaction(B)
    inter.followup = SimpleNamespace(send=fake_send)
    bot.skipped.clear()
    await bot.handle_answer(inter, B, "camera", "Love it", True)
    row = db.get_profile_field(B, "camera")
    ok("tapped answer saved as stated", row["value"] == "Love it" and row["source"] == "stated")
    ok("next onboarding question follows",
       sent and ("Quick question about your" in sent[-1] or "Tell me about your business" in sent[-1]))
    await bot.handle_answer(inter, B, "business", bot.SKIP, True)
    ok("Skip leaves the field empty and moves on", db.get_profile_field(B, "business") is None and "time" in sent[-1])
    await bot.handle_answer(inter, B, "weekly_time", bot.OTHER, True)
    ok("'Something else' waits for typed text", bot.awaiting[B] == ("weekly_time", True))

    cd = bot.ConfirmDelete(A)
    ok("stranger cannot confirm my deletion", await cd.interaction_check(fake_interaction(B)) is False)
    db.set_profile(B, "style", "calm", "stated")
    await cd.yes.callback(fake_interaction(B))     # a stranger's click is blocked by interaction_check
    ok("owner confirms: only their own data is erased",
       db.get_user(B) is None and db.get_profile(B) == [] and db.get_user(A) is not None and len(db.get_profile(A)) > 0)
asyncio.run(discord_tests())

print(f"\nAll {passed} checks passed")
