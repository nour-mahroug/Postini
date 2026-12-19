import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import db
import llm
import tools
from tools import Ctx, format_draft, trend_label

log = logging.getLogger("postini.agent")

PROMPT_PATH = Path(__file__).parent / "prompts" / "system_prompt.md"
TIMEZONE = os.getenv("TIMEZONE", "Africa/Tunis")
HISTORY_WINDOW = 10
MAX_TOOL_ROUNDS = 4


@dataclass
class AgentResult:
    text: str = ""
    questions: list = field(default_factory=list)   # [{field, question, options}]
    drafts: list = field(default_factory=list)      # [(post_id, card_text)]
    plan: str = ""

def _load_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def build_context(user_id: int) -> str:
    """The per-user blocks appended to the system prompt. ONLY this user's data."""
    profile = db.get_profile(user_id)
    stated = [f"- {r['field']}: {r['value']}" for r in profile if r["source"] == "stated"]
    inferred = [f"- {r['field']}: {r['value']} (confidence {r['confidence']:.1f}, UNCONFIRMED)"
                for r in profile if r["source"] == "inferred"]
    b = db.behavior_counts(user_id)
    posts = [f"- [{p['status']}] {p['platform']}: {(p['hook'] or '')[:80]} | {(p['caption'] or '')[:100]}"
             for p in db.get_recent_posts(user_id, 5)]
    trends = [f"- {trend_label(t['source'], t['date'])}: {t['text']}"
              for t in db.get_recent_trends(user_id, 14)]
    now = datetime.now(ZoneInfo(TIMEZONE))

    def block(tag, lines):
        body = "\n".join(lines) if lines else "(empty)"
        return f"<{tag}>\n{body}\n</{tag}>"

    return "\n\n".join([
        "# THIS USER'S CONTEXT",
        block("profile_stated", stated),
        block("profile_inferred", inferred),
        block("behavior", [f"approved {b['approve']}, edited {b['edit']}, skipped {b['skip']}"]),
        block("recent_posts", posts),
        block("trends", trends),
        block("now", [f"{now.strftime('%A %d %B %Y, %H:%M')} ({TIMEZONE})"]),
    ])


def _history_messages(user_id: int) -> list:
    msgs = [{"role": m["role"], "text": m["text"]}
            for m in db.get_recent_messages(user_id, HISTORY_WINDOW)]
    while msgs and msgs[0]["role"] != "user":      # the model expects to start with the user
        msgs.pop(0)
    return msgs


def respond(user_id: int, user_text: str, save_history: bool = True) -> AgentResult:
    system = _load_prompt() + "\n\n" + build_context(user_id)
    messages = _history_messages(user_id) + [{"role": "user", "text": user_text}]
    ctx = Ctx(user_id=user_id)

    reply_text = ""
    for _ in range(MAX_TOOL_ROUNDS):
        reply = llm.chat(system, messages, tools.TOOL_SPECS)
        if not reply.tool_calls:
            reply_text = reply.text
            break
        results = []
        for call in reply.tool_calls:
            log.info("tool call: %s (user=%s)", call["name"], user_id)
            results.append({"name": call["name"],
                            "response": tools.run_tool(ctx, call["name"], call["args"])})
        messages.append({"role": "model_raw", "raw": reply.raw})
        messages.append({"role": "tool", "results": results})
        reply_text = reply.text          # keep any text the model wrote beside its tool calls
    else:
        log.warning("tool loop hit the limit (user=%s)", user_id)

    drafts = []
    for post_id in ctx.drafts:
        row = db.get_post(user_id, post_id)
        if row:
            drafts.append((post_id, format_draft(row)))

    result = AgentResult(text=reply_text, questions=ctx.questions, drafts=drafts, plan=ctx.plan)
    if not (result.text or result.drafts or result.questions):
        result.text = "Hmm, I lost my words for a second 🌸 Could you say that again?"

    # remember the exchange (drafts included, so "make it shorter" has something to refer to)
    if save_history:
        db.add_message(user_id, "user", user_text)
        memory = "\n\n".join(filter(None, [result.text] + [c for _, c in drafts]
                                   + [q["question"] for q in result.questions]))
        db.add_message(user_id, "assistant", memory[:1800])
    return result