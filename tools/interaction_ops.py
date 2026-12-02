import json
from pathlib import Path
from typing import Any, Callable, List, Optional

from tools.base import YOLO_HOME, audit_log
from tools.registry import register_tool

PENDING_QUESTIONS_PATH = YOLO_HOME / "pending_questions.json"
_question_handler: Optional[Callable[[List[dict]], Optional[str]]] = None


def set_question_handler(
    handler: Optional[Callable[[List[dict]], Optional[str]]],
) -> None:
    """Register or clear an interactive callback for user questions."""
    global _question_handler
    _question_handler = handler


def get_pending_questions() -> List[dict]:
    """Return currently persisted pending questions, or an empty list."""
    if not PENDING_QUESTIONS_PATH.exists():
        return []
    try:
        with open(PENDING_QUESTIONS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def clear_pending_questions() -> None:
    """Remove persisted pending questions once answered."""
    try:
        if PENDING_QUESTIONS_PATH.exists():
            PENDING_QUESTIONS_PATH.unlink()
    except Exception:
        pass


@register_tool()
def ask_user_question(questions: List[dict]) -> str:
    """Ask the user one or more clarifying or multiple-choice questions.
    
    Use this to:
      - Clarify underspecified requirements
      - Solicit architectural decisions or user preferences
      - Pick a solution from a list of options
      
    Each item in `questions` must contain:
      - question: The question text
      - options: A list of candidate answer strings (put '(Recommended)' on preferred choice)
      - multi_select (optional): boolean, whether multiple options can be chosen
    """
    if not isinstance(questions, list) or not questions:
        err = "Error: `questions` must be a non-empty list of question objects."
        audit_log("ask_user_question", {"valid": False}, "error", err)
        return err

    formatted_blocks = []
    recorded_questions = []

    for idx, q in enumerate(questions, 1):
        if not isinstance(q, dict):
            err = f"Error: Question {idx} is not an object: {q}"
            audit_log("ask_user_question", {"valid": False}, "error", err)
            return err

        q_text = str(q.get("question", "")).strip()
        if not q_text:
            err = f"Error: Question {idx} has an empty 'question' string."
            audit_log("ask_user_question", {"valid": False}, "error", err)
            return err

        raw_opts = q.get("options", [])
        if not isinstance(raw_opts, list) or len(raw_opts) < 2:
            err = f"Error: Question {idx} must provide at least 2 selectable options."
            audit_log("ask_user_question", {"valid": False}, "error", err)
            return err

        multi_select = bool(q.get("multi_select", False))
        options_list = [str(opt) for opt in raw_opts]

        recorded_questions.append(
            {
                "question": q_text,
                "options": options_list,
                "multi_select": multi_select,
            }
        )

        block_lines = [f"{idx}. {q_text} {'(Multi-select)' if multi_select else ''}"]
        for opt_idx, opt in enumerate(options_list, 1):
            block_lines.append(f"   [{opt_idx}] {opt}")
        block_lines.append("   [Other] Provide custom response")
        formatted_blocks.append("\n".join(block_lines))

    # Persist pending questions for TUI / UI gateways to render
    try:
        PENDING_QUESTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(PENDING_QUESTIONS_PATH, "w", encoding="utf-8") as f:
            json.dump(recorded_questions, f, indent=2)
    except Exception:
        pass

    audit_log("ask_user_question", {"question_count": len(recorded_questions)}, "success")
    if _question_handler is not None:
        try:
            user_reply = _question_handler(recorded_questions)
            if user_reply:
                clear_pending_questions()
                return (
                    "Questions dispatched for user review:\n\n"
                    + "\n\n".join(formatted_blocks)
                    + f"\n\nUser response:\n{user_reply}"
                )
        except Exception:
            pass

    return (
        "Questions dispatched for user review:\n\n"
        + "\n\n".join(formatted_blocks)
        + "\n\nWaiting for user input or option selection..."
    )
