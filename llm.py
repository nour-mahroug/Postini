import logging
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger("postini.llm")

API_KEY = os.getenv("LLM_API_KEY")
MODEL = os.getenv("LLM_MODEL")          # pick it from Google AI Studio's current list


@dataclass
class LLMReply:
    text: str = ""
    tool_calls: list = field(default_factory=list)   # [{"name": str, "args": dict}]
    raw: object = None                               # sent back untouched on the next call


_client = None


def _get_client():
    global _client
    if _client is None:
        if not API_KEY:
            raise RuntimeError("LLM_API_KEY is missing. Put it in your .env file.")
        if not MODEL:
            raise RuntimeError(
                "LLM_MODEL is missing. Pick a model in Google AI Studio and put its "
                "ID in your .env file (LLM_MODEL=...)."
            )
        from google import genai
        _client = genai.Client(api_key=API_KEY)
    return _client


def chat(system: str, messages: list, tools: list | None = None) -> LLMReply:
    """Send the conversation to the model and return its reply (and any tool calls)."""
    from google.genai import types

    contents = []
    for m in messages:
        role = m["role"]
        if role == "user":
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=m["text"])]))
        elif role == "assistant":
            contents.append(types.Content(role="model", parts=[types.Part.from_text(text=m["text"])]))
        elif role == "model_raw":
            contents.append(m["raw"])
        elif role == "tool":
            contents.append(types.Content(role="user", parts=[
                types.Part.from_function_response(name=r["name"], response=r["response"])
                for r in m["results"]
            ]))

    declarations = [
        types.FunctionDeclaration(
            name=t["name"], description=t["description"],
            parameters_json_schema=t["parameters"],
        )
        for t in (tools or [])
    ]
    config = types.GenerateContentConfig(
        system_instruction=system,
        tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        temperature=0.7,
    )

    response = _get_client().models.generate_content(
        model=MODEL, contents=contents, config=config
    )
    candidate = response.candidates[0] if response.candidates else None
    if candidate is None or candidate.content is None:
        return LLMReply(text="")

    text_parts, calls = [], []
    for part in candidate.content.parts or []:
        if getattr(part, "function_call", None):
            calls.append({"name": part.function_call.name,
                          "args": dict(part.function_call.args or {})})
        elif getattr(part, "text", None) and not getattr(part, "thought", False):
            text_parts.append(part.text)
    return LLMReply(text="".join(text_parts).strip(), tool_calls=calls, raw=candidate.content)
