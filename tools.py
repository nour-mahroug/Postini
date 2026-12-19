import re
from dataclasses import dataclass, field

import db

PLATFORMS = ("Instagram", "TikTok", "Snapchat")
MAX_DRAFTS_PER_TURN = 3
MAX_PROFILE_FIELDS = 30
FIELD_RE = re.compile(r"^[a-z][a-z_]{0,29}$")
CORE_FIELDS = ["business", "camera", "weekly_time", "style"]


@dataclass
class Ctx:
    """Everything a tool is allowed to know. Built by the code, per message."""
    user_id: int
    questions: list = field(default_factory=list)   # button questions to show
    drafts: list = field(default_factory=list)      # saved draft ids to show
    plan: str = ""                                  # weekly plan card text to send


def _clip(value, n):
    return str(value).strip()[:n]


# ------------------------------------------------------------------ tool specs
TOOL_SPECS = [
    {
        "name": "ask_options",
        "description": "Ask the user ONE question with tappable buttons (2-3 options; "
                       "'Something else' and 'Skip' are added automatically). "
                       "Their tapped answer is saved as 'stated' for `field`.",
        "parameters": {"type": "object", "properties": {
            "field": {"type": "string", "description": "profile field, lowercase_with_underscores"},
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
        }, "required": ["field", "question", "options"]},
    },
    {
        "name": "update_profile",
        "description": "Save one profile fact. source='stated' ONLY if the user said or tapped it; "
                       "otherwise 'inferred' with a confidence between 0 and 1.",
        "parameters": {"type": "object", "properties": {
            "field": {"type": "string"},
            "value": {"type": "string"},
            "source": {"type": "string", "enum": ["stated", "inferred"]},
            "confidence": {"type": "number"},
        }, "required": ["field", "value", "source"]},
    },
    {
        "name": "get_gaps",
        "description": "List missing, unconfirmed (inferred) fields to decide what to ask next. Read-only.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "draft_post",
        "description": "Save a post draft and show it to the user with Approve / Edit / Skip buttons. "
                       "Use for EVERY draft. Never claims the post was published.",
        "parameters": {"type": "object", "properties": {
            "hook": {"type": "string"},
            "caption": {"type": "string"},
            "hashtags": {"type": "array", "items": {"type": "string"}},
            "best_time": {"type": "string", "description": "day + time + short reason"},
            "platform": {"type": "string", "enum": list(PLATFORMS)},
            "why": {"type": "string", "description": "one sentence"},
        }, "required": ["hook", "caption", "hashtags", "best_time", "platform", "why"]},
    },
    {
        "name": "save_trend",
        "description": "Save a trend the USER gave you. source = 'user' or the public source "
                       "they named (e.g. 'TikTok Creative Center'). Never save your own guesses.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"},
            "source": {"type": "string"},
        }, "required": ["text", "source"]},
    },
        {
        "name": "get_trends",
        "description": "Return the trends this user saved (last 14 days). There is NO live data.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "make_plan",
        "description": "Build a simple weekly to-do plan (2 to 5 items) with day, time and a short "
                       "reason for each item. Use the user's profile, recent posts and saved trends. "
                       "Labels reasons as suggestions. Never claims the posts are published.",
        "parameters": {"type": "object", "properties": {
            "days": {
                "type": "array",
                "description": "2 to 5 plan items, each {day, time, idea, reason}",
                "items": {
                    "type": "object",
                    "properties": {
                        "day": {"type": "string", "description": "e.g. Monday or Mon 18:00"},
                        "time": {"type": "string", "description": "e.g. 18:00"},
                        "idea": {"type": "string", "description": "short idea or post title"},
                        "reason": {"type": "string", "description": "one short sentence"},
                    },
                    "required": ["day", "idea", "reason"],
                },
            }
        }, "required": ["days"]},
    },
]


# ------------------------------------------------------------------ helpers
def trend_label(source: str, date: str) -> str:
    day = (date or "")[:10]
    if (source or "user").lower() == "user":
        return f"📌 from user ({day})"
    return f"🔎 from {source} ({day})"


def format_draft(row) -> str:
    """The fixed draft format, enforced by code (not left to the model)."""
    tags = row["hashtags"] or ""
    return (
        f"🎯 Hook: {row['hook']}\n"
        f"📝 Caption: {row['caption']}\n"
        f"#️⃣ Hashtags: {tags}\n"
        f"🕒 Best time: {row['best_time']}\n"
        f"📱 Platform: {row['platform']}\n"
        f"💡 Why this works: {row['why']}"
    )[:1800]


def _normalize_hashtags(tags) -> str:
    if isinstance(tags, str):
        tags = re.split(r"[\s,]+", tags)
    clean = []
    for t in tags or []:
        t = re.sub(r"[^\w]", "", str(t), flags=re.UNICODE)
        if t:
            clean.append("#" + t)
    return " ".join(clean[:8])


# ------------------------------------------------------------------ tool runner
def run_tool(ctx: Ctx, name: str, args: dict) -> dict:
    """Run one tool for ctx.user_id. Always returns a small dict for the model."""
    try:
        fn = _TOOLS[name]
    except KeyError:
        return {"error": f"unknown tool {name}"}
    try:
        return fn(ctx, args or {})
    except (KeyError, ValueError, TypeError) as e:
        return {"error": f"bad arguments: {e}"}


def _ask_options(ctx, a):
    if ctx.questions:
        return {"error": "Only one question per turn. Wait for the answer."}
    field_name = _clip(a["field"], 30).lower().replace(" ", "_")
    if not FIELD_RE.match(field_name):
        return {"error": "field must be lowercase letters and underscores"}
    options = [_clip(o, 60) for o in list(a["options"])[:3] if str(o).strip()]
    if len(options) < 2:
        return {"error": "give 2-3 options"}
    ctx.questions.append({"field": field_name, "question": _clip(a["question"], 300),
                          "options": options})
    return {"ok": True, "note": "Question shown. Do not ask anything else this turn."}


def _update_profile(ctx, a):
    field_name = _clip(a["field"], 30).lower().replace(" ", "_")
    if not FIELD_RE.match(field_name):
        return {"error": "field must be lowercase letters and underscores"}
    source = a["source"]
    if source not in ("stated", "inferred"):
        return {"error": "source must be stated or inferred"}
    value = _clip(a["value"], 300)
    if not value:
        return {"error": "empty value"}
    try:
        confidence = max(0.0, min(1.0, float(a.get("confidence", 1.0 if source == "stated" else 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5

    existing = db.get_profile_field(ctx.user_id, field_name)
    # Code rule: a guess can NEVER overwrite something the user said.
    if source == "inferred" and existing is not None and existing["source"] == "stated":
        return {"ok": False, "note": "kept the user's own answer; a guess can't replace it"}
    if existing is None and len(db.get_profile(ctx.user_id)) >= MAX_PROFILE_FIELDS:
        return {"error": "profile is full"}
    db.set_profile(ctx.user_id, field_name, value, source, confidence)
    return {"ok": True, "field": field_name, "source": source}


def _get_gaps(ctx, a):
    rows = {r["field"]: r for r in db.get_profile(ctx.user_id)}
    missing = [f for f in CORE_FIELDS if f not in rows]
    unconfirmed = [f for f, r in rows.items() if r["source"] == "inferred"]
    return {"missing": missing, "unconfirmed_guesses": unconfirmed}


def _draft_post(ctx, a):
    if len(ctx.drafts) >= MAX_DRAFTS_PER_TURN:
        return {"error": f"max {MAX_DRAFTS_PER_TURN} drafts per turn"}
    platform = str(a["platform"]).strip().title().replace("Tiktok", "TikTok")
    if platform not in PLATFORMS:
        return {"error": f"platform must be one of {PLATFORMS}"}
    tags = _normalize_hashtags(a["hashtags"])
    post_id = db.add_post(
        ctx.user_id, platform, _clip(a["hook"], 200), _clip(a["caption"], 900),
        tags, _clip(a["best_time"], 150), _clip(a["why"], 250),
    )
    ctx.drafts.append(post_id)
    return {"ok": True, "draft_id": post_id, "status": "draft",
            "note": "Shown to the user with buttons. NOT published. Do not repeat the draft."}


def _save_trend(ctx, a):
    text = _clip(a["text"], 300)
    if not text:
        return {"error": "empty trend"}
    db.add_trend(ctx.user_id, text, _clip(a["source"], 80) or "user")
    return {"ok": True}


def _get_trends(ctx, a):
    rows = db.get_recent_trends(ctx.user_id)
    if not rows:
        return {"trends": [], "note": "No saved trends. No live data is connected."}
    return {"trends": [f"{trend_label(r['source'], r['date'])}: {r['text']}" for r in rows],
            "note": "Only what the user saved. No live data is connected."}
def _make_plan(ctx, a):
    days = list(a.get("days") or [])[:5]
    if len(days) < 2:
        return {"error": "give 2 to 5 plan items"}
    lines = ["📋 This week's plan (suggestions — tap ✅ when done)"]
    for i, item in enumerate(days, start=1):
        day = _clip(item.get("day", ""), 40)
        time = _clip(item.get("time", ""), 20)
        idea = _clip(item.get("idea", ""), 120)
        reason = _clip(item.get("reason", ""), 120)
        when = f"{day} {time}".strip()
        lines.append(f"☐ {i}. {when} — {idea} ({reason})")
    ctx.plan = "\n".join(lines)[:1800]
    return {"ok": True, "note": "Plan shown to the user. Suggestions only, nothing was published."}

_TOOLS = {
    "ask_options": _ask_options,
    "update_profile": _update_profile,
    "get_gaps": _get_gaps,
    "draft_post": _draft_post,
    "save_trend": _save_trend,
    "get_trends": _get_trends,
    "make_plan": _make_plan,
}
