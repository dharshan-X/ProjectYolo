"""Ordered answer schema and local validation, independent of provider promises."""

import json

from pydantic import BaseModel, ConfigDict, Field


class ReasonedResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    thinking: str = Field(
        description=(
            "Brief evidence and uncertainty summary based on observed tool results and "
            "provided context. State missing verification; do not invent evidence or "
            "provide a private internal reasoning transcript."
        )
    )
    final_answer: str = Field(
        description="The user-facing answer. Distinguish verified results from assumptions and unknowns."
    )


STRUCTURED_RESPONSE_DIRECTIVE = (
    "When answering in text, return a JSON object with exactly two string fields in "
    "this order: thinking, final_answer. The thinking field is a brief evidence and "
    "uncertainty summary, not an internal scratchpad. Use actual native tool calls "
    "whenever actions or verification are needed; never encode tool calls in JSON text. "
    "Only claim successful execution when the corresponding tool result confirms it. "
    "If evidence is missing or a tool failed, say so in final_answer."
)


def response_format() -> dict:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "reasoned_response",
            "strict": True,
            "schema": ReasonedResponse.model_json_schema(),
        },
    }


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate response key")
        obj[key] = value
    return obj


def parse_response(content: str) -> ReasonedResponse:
    payload = json.loads(content, object_pairs_hook=_unique_object)
    if not isinstance(payload, dict) or list(payload) != ["thinking", "final_answer"]:
        raise ValueError("Expected thinking followed by final_answer")
    result = ReasonedResponse.model_validate(payload)
    if not result.final_answer.strip():
        raise ValueError("Empty final_answer")
    return result
