from fastapi import APIRouter, WebSocket
from fastapi.encoders import jsonable_encoder
from starlette.websockets import WebSocketDisconnect
from typing import Any, Dict, List, Optional, Set
import asyncio
import json
import logging
import re
from dotenv import load_dotenv
from datetime import datetime, timezone
import time

from api.challenges import consume_pending_reward_action, get_active_challenge, refresh_challenge_progress
from api.console_utils import make_console_safe
from api.logs import logs_db
from api.settings import current_settings
from api.groq_client import GroqClient
from api.minecraft_catalog import resolve_item_id_from_text
from api.llm_config_manager import get_llm_config, set_model_type, get_available_models, get_model_info, get_prompt_config, set_prompt_config
from api.tool_service import execute_tool_call, get_tool_registry
from models.groq_response import GroqAdvice, ChatMessage
from models.llm_config import PromptsConfig

load_dotenv()

router = APIRouter(prefix="/api/rp", tags=["roleplay"])
logger = logging.getLogger(__name__)

# Initialize groq_client with LLM config
llm_config = get_llm_config()
groq_client = GroqClient(llm_config=llm_config)

# Critical events that require immediate response (no rate limiting)
CRITICAL_EVENTS = {"death"}
SUPPORTED_ACTION_TYPES = {"give", "summon"}
DEFAULT_COMMAND_COUNT = 1
MAX_COMMAND_COUNT = 64
ITEM_ID_PATTERN = re.compile(r"^[a-z0-9_.-]+:[a-z0-9_./-]+$")
ACTION_REQUEST_PATTERNS = (
    "дай",
    "выдай",
    "give me",
    "give ",
    "забери",
    "удали",
    "убери",
    "remove",
    "take ",
    "clear ",
    "призови",
    "спавн",
    "заспавн",
    "summon",
    "получи",
)
CHALLENGE_CLAIM_PATTERNS = (
    "забрать награду",
    "получить награду",
    "выдай награду",
    "claim reward",
)
CHALLENGE_STATUS_PATTERNS = (
    "какой у меня челлендж",
    "что за челлендж",
    "мой челлендж",
    "текущий челлендж",
    "прогресс челленджа",
)
REQUEST_COUNT_PATTERN = re.compile(r"(?<!\w)(\d{1,3})(?!\w)")

# Rate limiting and change detection
_last_rp_response_time = 0
_last_rp_response = None
_min_interval_seconds = 20  # Default 20 seconds between routine RP responses
_processed_log_ids: Set[int] = set()  # Track which logs we've responded to
RP_LLM_TIMEOUT_SECONDS = 6.0

# Response history for the admin panel
_response_history: List[Dict[str, Any]] = []
MAX_RESPONSE_HISTORY = 200
_response_ws_clients: List[WebSocket] = []
_conversation_history: List[Dict[str, str]] = []
MAX_CONVERSATION_HISTORY = 10


def _safe_console_log(message: Any, *, level: str = "info", print_message: bool = True) -> None:
    safe_message = make_console_safe(message)
    getattr(logger, level, logger.info)(safe_message)
    if print_message:
        print(safe_message)


def _add_to_history(response: Dict[str, Any], player_message: Optional[str] = None) -> Dict[str, Any]:
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "response": response.get("response", ""),
        "source": response.get("source", "unknown"),
        "level": response.get("level", "INFO"),
        "confidence": response.get("confidence", 0.0),
        "player_message": player_message,
    }
    _response_history.append(entry)
    if len(_response_history) > MAX_RESPONSE_HISTORY:
        _response_history.pop(0)
    return entry


def _append_conversation_message(role: str, content: str):
    normalized_role = (role or "").strip().lower()
    normalized_content = (content or "").strip()
    if normalized_role not in {"user", "assistant", "tool", "tool_result"} or not normalized_content:
        return

    _conversation_history.append({"role": normalized_role, "content": normalized_content})
    if len(_conversation_history) > MAX_CONVERSATION_HISTORY:
        del _conversation_history[:-MAX_CONVERSATION_HISTORY]


def _conversation_window(limit: int = MAX_CONVERSATION_HISTORY) -> List[Dict[str, str]]:
    return list(_conversation_history[-max(1, int(limit)) :])


def _response_text_for_conversation(response: GroqAdvice) -> str:
    return (response.response or response.error or "").strip()


async def _store_chat_result(result: GroqAdvice, player_message: str, *, add_user: bool = True) -> GroqAdvice:
    if add_user:
        _append_conversation_message("user", player_message)
    _append_conversation_message("assistant", _response_text_for_conversation(result))
    entry = _add_to_history(result.model_dump(), player_message=player_message)
    # История мира и сессия после реплики — на диск: перезапуск разговор не обрывает.
    from api import worlds
    worlds.record_exchange(player_message if add_user else None, result.model_dump())
    await _broadcast_response(entry)
    return result


def _format_tool_call_for_history(tool_name: str, arguments: Any) -> str:
    return f"{tool_name}({json.dumps(arguments or {}, ensure_ascii=False)})"


def _format_tool_result_for_history(tool_result: Dict[str, Any]) -> str:
    return json.dumps(tool_result, ensure_ascii=False)


def _append_tool_context(tool_name: str, arguments: Any, tool_result: Dict[str, Any]):
    _append_conversation_message("tool", _format_tool_call_for_history(tool_name, arguments))
    _append_conversation_message("tool_result", _format_tool_result_for_history(tool_result))


def _build_response_from_tool_result(tool_result: Dict[str, Any], spoken_response: Optional[str], last: Any) -> GroqAdvice:
    response_text = (spoken_response or "").strip() or str(tool_result.get("summary") or "").strip()
    if not tool_result.get("ok"):
        error_message = str(tool_result.get("error") or "Не удалось выполнить tool.").strip()
        return _build_action_error(last, _merge_action_message(response_text, error_message))

    if not response_text:
        response_text = "Готово."

    return _build_chat_result(
        response=response_text,
        last=last,
        source="chat",
        confidence=0.9,
        mode="action" if bool(tool_result.get("execute")) else "chat",
        execute=bool(tool_result.get("execute")),
        action_type=str(tool_result.get("action_type") or "").strip() or None,
        item_id=_normalize_item_id(tool_result.get("item_id")),
        item_count=_normalize_item_count(tool_result.get("item_count")) if tool_result.get("item_count") is not None else None,
        entity_id=_normalize_entity_id(tool_result.get("entity_id")),
        entity_count=_normalize_entity_count(tool_result.get("entity_count")) if tool_result.get("entity_count") is not None else None,
        command=tool_result.get("command") if tool_result.get("execute") else None,
        error=tool_result.get("error"),
    )


async def _broadcast_response(entry: Dict[str, Any]):
    dead = []
    for ws in _response_ws_clients:
        try:
            await ws.send_json(jsonable_encoder(entry))
        except Exception:
            dead.append(ws)
    for ws in dead:
        _response_ws_clients.remove(ws)


def _safe_last_log() -> Optional[Any]:
    if not logs_db:
        return None
    return logs_db[-1]


def _get_log_id(log_entry: Any) -> int:
    """Get a unique identifier for a log entry based on its index in logs_db."""
    if log_entry in logs_db:
        return id(log_entry)  # Use Python's id() for uniqueness
    return 0


def _has_unprocessed_critical_event() -> Optional[Any]:
    """Check if there's a new critical event that hasn't been processed yet.
    
    Returns the critical event if found, None otherwise.
    """
    for event_type in CRITICAL_EVENTS:
        event = _find_last_event(event_type, limit=10)
        if event and id(event) not in _processed_log_ids:
            return event
    return None


def _recent_logs(limit: int = 50) -> List[Any]:
    if not logs_db:
        return []
    return logs_db[-max(1, int(limit)) :]


def _find_last_event(event_type: str, limit: int = 50) -> Optional[Any]:
    for e in reversed(_recent_logs(limit)):
        if getattr(e, "event_type", None) == event_type:
            return e
    return None


def _extract_threat_score(threats: Optional[list]) -> float:
    if not threats:
        return 0.0

    scores: List[float] = []
    for t in threats:
        if isinstance(t, dict):
            s = t.get("score")
            if isinstance(s, (int, float)):
                scores.append(float(s))
    if not scores:
        return 0.0
    return max(scores)


def _determine_severity_level(last: Any, threats: Optional[list]) -> str:
    """Determine severity level based on health and threats."""
    health = getattr(last, "player_health", None)
    threat_score = _extract_threat_score(threats)
    threshold = getattr(current_settings, "threat_threshold", 0.7)

    if isinstance(health, (int, float)) and health <= 4:
        return "CRITICAL"
    elif isinstance(health, (int, float)) and health <= 8:
        return "WARNING"
    elif threat_score >= float(threshold):
        return "WARNING"
    else:
        return "INFO"


def _build_silent_poll_response(last: Any) -> GroqAdvice:
    return _build_chat_result(
        response="",
        last=last,
        source="fallback",
        confidence=0.0,
        mode="chat",
        fallback=True,
    )


def _should_use_llm_for_rp(*, is_critical: bool) -> bool:
    # Passive RP polling should stay cheap. Reserve LLM usage for critical or
    # high-value events so routine polling does not burn Groq quota.
    return is_critical and groq_client.is_available()


def _format_rp_response(text: str, max_length: int = 100) -> str:
    """Format RP response text to fit on screen, breaking long lines if needed.
    
    Args:
        text: The RP response text
        max_length: Maximum length per line (for Minecraft chat display)
    
    Returns:
        Formatted text (can include newlines for long text)
    """
    if len(text) <= max_length:
        return text
    
    # Try to break at sentence boundaries
    sentences = text.split('. ')
    if len(sentences) > 1:
        # If we have multiple sentences, put them on separate lines
        return '. '.join([s.strip() for s in sentences if s.strip()])
    
    # Otherwise just return the original (Minecraft will wrap it)
    return text


def _looks_like_action_request(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    return any(token in lowered for token in ACTION_REQUEST_PATTERNS)


def _normalize_request_text(text: str) -> str:
    normalized = (text or "").lower().replace("ё", "е")
    normalized = normalized.replace("-", " ").replace("_", " ")
    normalized = re.sub(r"[^\w\s:]", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def _extract_requested_count(text: str) -> int:
    match = REQUEST_COUNT_PATTERN.search(text or "")
    if not match:
        return DEFAULT_COMMAND_COUNT
    return _normalize_item_count(match.group(1))


def _extract_requested_item_id(text: str) -> Optional[str]:
    resolution = resolve_item_id_from_text(text)
    if resolution.get("status") != "resolved":
        return None
    return _normalize_item_id(resolution.get("item_id"))


def _resolve_direct_action_request(text: str, *, force_lookup: bool = False) -> Dict[str, Any]:
    if not force_lookup and not _looks_like_action_request(text):
        return {"status": "not_action"}

    resolution = resolve_item_id_from_text(text)
    status = resolution.get("status")
    if status == "resolved":
        return resolution
    if status == "ambiguous":
        candidates = [match.get("display_name_ru") or match.get("id") for match in resolution.get("matches", [])[:3]]
        candidate_text = ", ".join([str(candidate) for candidate in candidates if candidate])
        return {
            "status": "ambiguous",
            "message": f"Запрос неоднозначен. Уточни предмет: {candidate_text}." if candidate_text else "Запрос неоднозначен. Уточни, какой именно предмет или блок нужен.",
            "matches": resolution.get("matches", []),
        }
    return {"status": "not_found"}


def _build_direct_action_payload(text: str) -> Optional[Dict[str, Any]]:
    resolution = _resolve_direct_action_request(text)
    if resolution.get("status") != "resolved":
        return None

    item_id = _normalize_item_id(resolution.get("item_id"))
    if item_id is None:
        return None

    count = _extract_requested_count(text)
    matched_name = resolution.get("display_name_ru") or item_id
    return {
        "mode": "action",
        "spoken_response": f"Выдаю {count} x {matched_name}.",
        "action_type": "give",
        "item_id": item_id,
        "count": count,
        "execute": True,
        "error": None,
    }


def _looks_like_summon_request(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    return any(token in lowered for token in ("призови", "заспавн", "спавн", "summon", "spawn"))


def _looks_like_remove_request(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    return any(token in lowered for token in ("забери", "удали", "убери", "remove", "take ", "clear "))


def _looks_like_claim_challenge_request(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    return any(token in lowered for token in CHALLENGE_CLAIM_PATTERNS)


def _looks_like_challenge_status_request(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    return any(token in lowered for token in CHALLENGE_STATUS_PATTERNS)


def _build_challenge_status_response(last: Any) -> GroqAdvice:
    state = refresh_challenge_progress()
    active = state.get("active")
    if not active:
        history = state.get("history") or []
        latest = history[-1] if history else None
        if isinstance(latest, dict) and latest.get("status") == "rewarded":
            return _build_chat_result(
                response=(
                    f"Сейчас активного челленджа нет. "
                    f"Последний челлендж «{latest.get('title') or 'Челлендж'}» уже завершён, "
                    f"и награда {latest.get('reward_item_name') or latest.get('reward_item_id')} x{latest.get('reward_count') or 1} "
                    f"была выдана автоматически."
                ),
                last=last,
                source="chat",
                confidence=0.9,
                mode="chat",
            )
        return _build_chat_result(
            response="Сейчас активного челленджа нет.",
            last=last,
            source="chat",
            confidence=0.9,
            mode="chat",
        )

    progress_count = int(active.get("progress_count") or 0)
    goal_count = int(active.get("goal_count") or 1)
    reward_item_id = str(active.get("reward_item_id") or "").strip()
    reward_count = int(active.get("reward_count") or 1)
    status = str(active.get("status") or "active")
    title = str(active.get("title") or "Челлендж").strip()
    goal_type = str(active.get("goal_type") or "").strip()
    goal_target_id = str(active.get("goal_target_id") or "").strip()

    if status == "completed":
        response = (
            f"{title}: цель уже выполнена. "
            f"Условие было {goal_type} {goal_target_id} x{goal_count}. "
            f"Автовыдача награды сейчас в обработке: {reward_item_id} x{reward_count}."
        )
        if active.get("reward_status") == "failed":
            response = (
                f"{title}: цель уже выполнена, но автвыдача награды пока не удалась. "
                f"Награда: {reward_item_id} x{reward_count}. "
                f"Причина: {active.get('reward_issue_error') or 'неизвестная ошибка'}."
            )
    else:
        response = (
            f"{title}: {goal_type} {goal_target_id} x{goal_count}. "
            f"Прогресс {progress_count}/{goal_count}. "
            f"Награда: {reward_item_id} x{reward_count}."
        )

    return _build_chat_result(
        response=response,
        last=last,
        source="chat",
        confidence=0.9,
        mode="chat",
    )


def _normalize_item_id(item_id: Any) -> Optional[str]:
    if not isinstance(item_id, str):
        return None

    normalized = item_id.strip().lower()
    if not normalized:
        return None

    normalized = normalized.replace(" ", "_").replace("-", "_")
    if ":" not in normalized:
        normalized = f"minecraft:{normalized}"

    if not ITEM_ID_PATTERN.fullmatch(normalized):
        return None

    return normalized


def _normalize_entity_id(entity_id: Any) -> Optional[str]:
    return _normalize_item_id(entity_id)


def _normalize_item_count(count: Any) -> int:
    try:
        normalized = int(count)
    except (TypeError, ValueError):
        normalized = DEFAULT_COMMAND_COUNT

    if normalized < 1:
        return DEFAULT_COMMAND_COUNT
    if normalized > MAX_COMMAND_COUNT:
        return MAX_COMMAND_COUNT
    return normalized


def _normalize_entity_count(count: Any) -> int:
    try:
        normalized = int(count)
    except (TypeError, ValueError):
        normalized = DEFAULT_COMMAND_COUNT

    if normalized < 1:
        return DEFAULT_COMMAND_COUNT
    if normalized > 16:
        return 16
    return normalized


def _build_give_command(item_id: str, count: int) -> str:
    return f"/give @s {item_id} {count}"


def _build_chat_result(
    *,
    response: str,
    last: Any,
    source: str = "chat",
    confidence: float = 0.9,
    mode: str = "chat",
    execute: bool = False,
    action_type: Optional[str] = None,
    item_id: Optional[str] = None,
    item_count: Optional[int] = None,
    entity_id: Optional[str] = None,
    entity_count: Optional[int] = None,
    command: Optional[str] = None,
    error: Optional[str] = None,
    fallback: bool = False,
) -> GroqAdvice:
    threats = getattr(last, "threats_detected", None) or [] if last else []
    level = _determine_severity_level(last, threats) if last else "INFO"
    return GroqAdvice(
        response=_format_rp_response(response),
        confidence=confidence,
        level=level,
        threats=threats,
        source=source,
        fallback=fallback,
        mode=mode,
        execute=execute,
        action_type=action_type,
        item_id=item_id,
        item_count=item_count,
        entity_id=entity_id,
        entity_count=entity_count,
        command=command,
        error=error,
    )


def _build_action_error(last: Any, message: str, *, source: str = "chat", fallback: bool = False) -> GroqAdvice:
    return _build_chat_result(
        response=message,
        last=last,
        source=source,
        confidence=0.5 if fallback else 0.75,
        mode="action",
        execute=False,
        error=message,
        fallback=fallback,
    )


def _merge_action_message(spoken_response: Optional[str], error_message: str) -> str:
    response = (spoken_response or "").strip()
    if not response:
        return error_message
    return f"{response} {error_message}".strip()


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return default


def _build_chat_action_response(action_payload: Dict[str, Any], last: Any) -> Optional[GroqAdvice]:
    mode = str(action_payload.get("mode") or "chat").strip().lower()
    spoken_response = str(action_payload.get("spoken_response") or "").strip()

    tool_name = str(action_payload.get("tool_name") or "").strip().lower()
    if not tool_name:
        legacy_action_type = str(action_payload.get("action_type") or "").strip().lower()
        if legacy_action_type == "give":
            tool_name = "give_item"
        elif legacy_action_type == "summon":
            tool_name = "summon_entity"
        elif legacy_action_type == "clear":
            tool_name = "remove_item"

    if not tool_name and mode not in {"tool", "action"}:
        if not spoken_response:
            return None
        return _build_chat_result(
            response=spoken_response,
            last=last,
            source="chat",
            confidence=0.9,
            mode="chat",
            execute=False,
        )

    if tool_name not in {"give_item", "remove_item", "summon_entity", "create_challenge", "claim_challenge_reward"}:
        return _build_action_error(last, _merge_action_message(spoken_response, "Я пока умею вызывать только tools `give_item`, `remove_item`, `summon_entity` и `create_challenge`."))

    arguments = action_payload.get("arguments")
    if not isinstance(arguments, dict):
        arguments = {}

    tool_arguments = dict(arguments)
    if tool_name in {"give_item", "remove_item"}:
        item_query = tool_arguments.get("item_query")
        if item_query is None:
            item_query = action_payload.get("item_query")
        if item_query is None and action_payload.get("item_id") is not None:
            item_query = action_payload.get("item_id")
        if not item_query:
            error_message = "Не смог понять, какой предмет нужно выдать." if tool_name == "give_item" else "Не смог понять, какой предмет нужно забрать."
            return _build_action_error(last, _merge_action_message(spoken_response, error_message))
        tool_arguments["item_query"] = item_query
        tool_arguments["count"] = tool_arguments.get("count", action_payload.get("count"))
    elif tool_name == "summon_entity":
        entity_query = tool_arguments.get("entity_query")
        if entity_query is None:
            entity_query = action_payload.get("entity_query")
        if entity_query is None and action_payload.get("entity_id") is not None:
            entity_query = action_payload.get("entity_id")
        if not entity_query:
            return _build_action_error(last, _merge_action_message(spoken_response, "Не смог понять, какое существо нужно призвать."))
        tool_arguments["entity_query"] = entity_query
        tool_arguments["count"] = tool_arguments.get("count", action_payload.get("count"))
    elif tool_name == "create_challenge":
        goal_type = tool_arguments.get("goal_type", action_payload.get("goal_type"))
        target_query = tool_arguments.get("target_query", action_payload.get("target_query"))
        reward_item_query = tool_arguments.get("reward_item_query", action_payload.get("reward_item_query"))
        tool_arguments["goal_type"] = goal_type
        tool_arguments["target_query"] = target_query
        tool_arguments["reward_item_query"] = reward_item_query
        tool_arguments["goal_count"] = tool_arguments.get("goal_count", action_payload.get("goal_count"))
        tool_arguments["reward_count"] = tool_arguments.get("reward_count", action_payload.get("reward_count"))
        tool_arguments["title"] = tool_arguments.get("title", action_payload.get("title"))
        if not goal_type or not target_query or not reward_item_query:
            return _build_action_error(last, _merge_action_message(spoken_response, "Не смог понять условие или награду челленджа."))
    else:
        if tool_arguments.get("challenge_id") is None and action_payload.get("challenge_id") is not None:
            tool_arguments["challenge_id"] = action_payload.get("challenge_id")

    tool_result = execute_tool_call(tool_name, tool_arguments)
    if not tool_result.get("ok"):
        return _build_action_error(last, _merge_action_message(spoken_response, str(tool_result.get("error") or "Не удалось выполнить tool.")))

    response_text = spoken_response or str(tool_result.get("summary") or "").strip() or "Готово."
    should_execute = _coerce_bool(
        action_payload.get("should_execute"),
        default=_coerce_bool(action_payload.get("execute"), default=True),
    )

    if not should_execute:
        return _build_chat_result(
            response=response_text,
            last=last,
            source="chat",
            confidence=0.9,
            mode="action",
            execute=False,
            action_type=str(tool_result.get("action_type") or ""),
            item_id=_normalize_item_id(tool_result.get("item_id")),
            item_count=_normalize_item_count(tool_result.get("item_count")) if tool_result.get("item_count") is not None else None,
            entity_id=_normalize_entity_id(tool_result.get("entity_id")),
            entity_count=_normalize_entity_count(tool_result.get("entity_count")) if tool_result.get("entity_count") is not None else None,
        )

    return _build_response_from_tool_result(tool_result, response_text, last)


def _has_situation_changed(current_response: Dict[str, Any]) -> bool:
    """Check if RP response has changed from last time.
    
    Returns True if situation has changed (different level or source),
    False if same response was just sent.
    """
    global _last_rp_response
    
    if _last_rp_response is None:
        return True
    
    # Consider changed if level or source is different
    if current_response.get("level") != _last_rp_response.get("level"):
        return True
    if current_response.get("source") != _last_rp_response.get("source"):
        return True
    # If response text significantly changed, it's different
    if current_response.get("response", "")[:20] != _last_rp_response.get("response", "")[:20]:
        return True
    
    return False


def _should_send_response(is_critical: bool = False) -> bool:
    """Check if enough time has passed since last RP response.
    
    Args:
        is_critical: If True, bypass rate limiting (for death/critical events)
    
    Returns True if response should be sent, False if rate-limited.
    """
    global _last_rp_response_time
    current_time = time.time()
    
    # Critical events bypass rate limiting
    if is_critical:
        return True
    
    if current_time - _last_rp_response_time < _min_interval_seconds:
        return False
    
    return True


@router.get("/")
async def get_rp_response() -> GroqAdvice:
    """Return a role-play response based on player's game state.

    Uses Groq LLM with last 5 logs as context. Falls back to simple response if unavailable.
    
    Critical events (death, etc.) get immediate response.
    Regular responses are rate-limited to 20 seconds minimum.
    """
    global _last_rp_response_time, _last_rp_response, _processed_log_ids

    # Кампания продвигается по снимкам инвентаря здесь же, в опросе: закрытый этап даёт
    # награду с репликой персонажа, следующее поручение объявляется без обращения игрока.
    from api import campaign as campaigns
    campaigns.refresh_campaign_progress()
    campaigns.narrate_events(_assistant_narrator())

    pending_reward = consume_pending_reward_action()
    if isinstance(pending_reward, dict):
        return GroqAdvice(**pending_reward)

    # Ход «Сделай сам» — шаблонные отчёты без модели (B.11): шаг, ожидание, пауза, итог.
    # Сначала автопилот мода, затем помощник: у каждого своя очередь объявлений.
    from api import autopilot, companion
    progress = autopilot.shared().consume_announcement() or companion.shared().consume_announcement()
    if isinstance(progress, dict):
        return GroqAdvice(
            response=_clip(_assistant_responder().autopilot_line(progress)),
            confidence=0.9, level="INFO", threats=[], source="autopilot", mode="chat",
            execute=False, outcome="act", assistant_mode=_assistant_session().mode,
            autopilot=_autopilot_brief(), companion=_companion_brief(),
        )

    announcement = campaigns.consume_announcement()
    if isinstance(announcement, dict):
        session = _assistant_session()
        if announcement.get("type") == campaigns.EVENT_CAMPAIGN_COMPLETED:
            session.campaign = None
        return GroqAdvice(
            response=_clip(announcement.get("response") or ""),
            confidence=0.9, level="INFO", threats=[], source=announcement.get("source") or "campaign",
            mode="chat", execute=False, outcome="act", assistant_mode=session.mode,
            plan_tree=announcement.get("plan_tree"), plan_summary=announcement.get("plan_summary"),
            campaign=_campaign_brief(),
        )

    last = _safe_last_log()
    if last is None:
        return _build_silent_poll_response(None)

    # Check for unprocessed critical events (death, etc.)
    critical_event = _has_unprocessed_critical_event()
    is_critical = critical_event is not None
    
    if is_critical:
        # Mark this critical event as processed
        _processed_log_ids.add(id(critical_event))

    # Смерть разбирает решатель: какая защита от этой угрозы была достижима из инвентаря.
    # Старый путь ниже (совет модели по последним событиям) остаётся запасным.
    if is_critical and getattr(critical_event, "event_type", None) == "death":
        # Существа, замеченные до смерти, предупреждения уже не заслуживают.
        stale = _find_last_event("near_hostile", limit=10)
        if stale is not None:
            _processed_log_ids.add(id(stale))
        try:
            return await asyncio.to_thread(_death_reply)
        except Exception as error:
            logger.warning(f"[RP] Разбор смерти не построен: {error}")

    # Рядом враждебное существо: тот же вывод, что в разборе смерти, но заранее. Модель
    # не вызывается, ассистент говорит только тогда, когда защита есть под рукой.
    hostile = _find_last_event("near_hostile", limit=10)
    if hostile is not None and id(hostile) not in _processed_log_ids:
        _processed_log_ids.add(id(hostile))
        try:
            warning = _forewarn_reply(hostile)
        except Exception as error:
            logger.warning(f"[RP] Предупреждение об угрозе не построено: {error}")
            warning = None
        if warning is not None:
            return warning

    # Routine passive polling should read cached/stateful responses cheaply.
    # Only critical events are allowed to invoke the LLM on this endpoint.
    if _should_use_llm_for_rp(is_critical=is_critical):
        recent_logs = _recent_logs(limit=5)
        try:
            llm_response = await asyncio.wait_for(
                groq_client.generate_tip_async(recent_logs),
                timeout=RP_LLM_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[RP] %s tip generation exceeded %.1fs; returning cached or fallback response",
                groq_client.get_source_name(),
                RP_LLM_TIMEOUT_SECONDS,
            )
            if _last_rp_response:
                return GroqAdvice(**_last_rp_response)
            llm_response = None
        if llm_response:
            threats = getattr(last, "threats_detected", None) or []
            # Determine severity level based on threats and health
            level = _determine_severity_level(last, threats)
            current_response = {
                "response": _format_rp_response(llm_response),
                "confidence": 0.8,
                "level": level,
                "threats": threats,
                "source": groq_client.get_source_name(),
            }
            
            # Check if we should send this response
            if _should_send_response(is_critical=is_critical) and _has_situation_changed(current_response):
                _last_rp_response_time = time.time()
                _last_rp_response = current_response
                entry = _add_to_history(current_response)
                from api import worlds
                worlds.record_proactive(current_response)
                await _broadcast_response(entry)
                return GroqAdvice(**current_response)
            elif _last_rp_response:
                return GroqAdvice(**_last_rp_response)

    if _last_rp_response:
        return GroqAdvice(**_last_rp_response)

    return _build_silent_poll_response(last)


# --- гибридный конвейер ---
#
# Реплика игрока проходит общий конвейер (orchestrator/): модель извлекает намерение,
# резолвер сопоставляет название с онтологией, валидатор проверяет допустимость, планировщик
# строит план, модель формулирует ответ по выходу решателя. Тот же конвейер прогоняется
# оценочным контуром, поэтому измеренное совпадает с тем, что работает в игре.

_assistant_pipeline_instance = None
_assistant_responder_instance = None

# Детерминированные команды смены режима. Режим меняет набор доступных действий, и решать
# это по ответу модели было бы странно: команда однозначна и разбирается без неё.
MODE_COMMANDS = (
    ("survival", re.compile(r"\bрежим\w*\s+(выживани|survival)", re.IGNORECASE)),
    ("creative", re.compile(r"\bрежим\w*\s+(творч|креатив|creative)", re.IGNORECASE)),
)

# Смена игры: «я играю в Ведьмака 3», «играю в Elden Ring». Как и режим, разбирается без
# модели: команда однозначна, а от игры зависит, какие действия вообще предъявляются модели.
GAME_COMMAND = re.compile(r"^\s*(?:я\s+)?(?:сейчас\s+)?(?:играю|играем)\s+в\s+(.+?)\s*[.!]?\s*$",
                          re.IGNORECASE)
MINECRAFT_NAMES = re.compile(r"майнкрафт|майн\b|minecraft", re.IGNORECASE)
MAX_GAME_WORDS = 6
# «Играю в выживании», «играю в мультиплеере» — это о том, как играют, а не во что:
# игру такая фраза не меняет.
NOT_GAME_NAMES = re.compile(r"^(?:режим\w*\s+)?(?:выживани|творческ|креатив|хардкор|survival|"
                            r"creative|hardcore|одиночн|мультиплеер|сетев|кооп)", re.IGNORECASE)

# Как действие конвейера называется в протоколе мода.
MOD_ACTION_TYPES = {"give_item": "give", "remove_item": "clear", "summon_entity": "summon"}

# Выбор персонажа кампании и отмена кампании — команды, разбираемые без модели, как режим.
PERSONA_WORDS = (("кузнец", "smith"), ("старейшин", "elder"), ("картограф", "cartographer"))
PERSONA_COMMAND = re.compile(r"\b(персонаж|рассказчик)", re.IGNORECASE)
CAMPAIGN_CANCEL = re.compile(
    r"(отмен\w*|хватит|заверш\w*|прекрат\w*|стоп)\s+кампани\w*|кампани\w*\s+(отмен\w*|хватит|стоп)",
    re.IGNORECASE)

# Строка чата длиннее этого предела в игре переносится неудобно; план целиком идёт в оверлей.
CHAT_REPLY_LIMIT = 240

# Ответ по найденному в сети — несколько фраз и источник; обрезать его на 240 знаках значит
# потерять источник.
WEB_REPLY_LIMIT = 700


def _assistant_pipeline():
    global _assistant_pipeline_instance
    if _assistant_pipeline_instance is None:
        from orchestrator import Pipeline
        from orchestrator.extractor import LanguageModelIntent
        _assistant_pipeline_instance = Pipeline(LanguageModelIntent())
    return _assistant_pipeline_instance


def _assistant_responder():
    global _assistant_responder_instance
    if _assistant_responder_instance is None:
        from orchestrator.responder import Responder
        _assistant_responder_instance = Responder()
    return _assistant_responder_instance


_assistant_narrator_instance = None


def _assistant_narrator():
    global _assistant_narrator_instance
    if _assistant_narrator_instance is None:
        from orchestrator.narrator import Narrator
        _assistant_narrator_instance = Narrator()
    return _assistant_narrator_instance


def _world_brief() -> Optional[Dict[str, Any]]:
    """Текущий мир и размер его истории — для оверлея и страницы чата."""
    from api import worlds
    state = worlds.snapshot(0)
    return dict(state["world"], messages=state["messages"]) if state["world"] else None


def _assistant_session():
    from orchestrator.session import shared
    return shared()


def _progress_brief() -> Optional[Dict[str, Any]]:
    """Ступень развития игрока для оверлея и страницы чата; без базы знаний — None."""
    try:
        from solver.progression import Progression
        pipeline = _assistant_pipeline()
        report = Progression(pipeline.kb, pipeline.planner).assess(_inventory_counts())
        kb = pipeline.kb
        return {
            "rank": report.rank,
            "label": report.label,
            "tool_label": kb.label(report.tool) if report.tool else None,
            "next_label": kb.label(report.next_tool) if report.next_tool else None,
            "next_steps": len(report.next_plan.actions()) if report.next_plan else None,
            "unlocks": [kb.label(item) or item for item in report.unlocks],
        }
    except Exception as error:
        logger.warning(f"[RP] Ступень развития не определена: {error}")
        return None


_death_analyzer_instance = None


def _death_analyzer():
    global _death_analyzer_instance
    if _death_analyzer_instance is None:
        from solver.postmortem import DeathAnalyzer
        pipeline = _assistant_pipeline()
        _death_analyzer_instance = DeathAnalyzer(pipeline.kb, pipeline.planner)
    return _death_analyzer_instance


def _death_reply() -> GroqAdvice:
    """Разбор последней смерти для канала опроса.

    Инвентарь берётся тот, с которым игрок погиб: после смерти он пустеет, поэтому снимок
    сохраняется в момент события. План главной упущенной меры уходит во вкладку «План».
    """
    from api.player_state import get_player_state
    from solver.postmortem import essentials, focus_plan, render_postmortem
    from solver.render import render_summary, render_tree

    death = get_player_state().get("last_death") or {}
    counts, armor, held = _equipment(death.get("inventory") or {})

    analyzer = _death_analyzer()
    result = analyzer.analyze(str(death.get("cause") or "unknown"), counts, armor=armor, held=held)
    facts = render_postmortem(result, analyzer.kb)
    from api import profile
    profile.observe_death("Minecraft", result.threat_label,
                          key=str(death.get("timestamp") or death.get("time") or death.get("cause")))
    # Если об этой же угрозе ассистент предупреждал незадолго до смерти, разбор об этом
    # напоминает: совет был, им не воспользовались.
    warned = _last_forewarning
    if warned and warned["threat"] == result.threat:
        ago = int(time.time() - warned["time"])
        if 0 <= ago <= FOREWARN_MEMORY_SECONDS:
            facts = f"Предупреждение об этой угрозе было за {ago} с до смерти. " + facts
            result.explanation.append(
                f"предупреждение об угрозе «{result.threat_label}» было за {ago} с до смерти")
    # Место гибели ставит система по сообщению мода; пересказ, потерявший координаты,
    # заменяется текстом фактов.
    from memory.model import Position
    place = Position.parse(death.get("position"))
    numbers = []
    if place is not None:
        facts = f"Место гибели: {place.describe()}. " + facts
        numbers = [place.x, place.y, place.z]
        result.explanation.append(f"место гибели по сведениям мода: {place.describe()}")
    reply = _assistant_responder().phrase(facts, essentials(result, analyzer.kb), numbers=numbers)
    plan = focus_plan(result)
    session = _assistant_session()
    return GroqAdvice(
        response=_clip(reply.text),
        confidence=0.9, level="CRITICAL", threats=[],
        source="postmortem" if reply.source == "model" else "postmortem-template",
        mode="chat", execute=False, outcome="act", assistant_mode=session.mode,
        plan_tree=render_tree(plan, analyzer.kb) if plan else None,
        plan_summary=render_summary(plan, analyzer.kb) if plan else None,
        explanation=list(result.explanation),
    )


def _equipment(inventory: Dict[str, Any]):
    """Количества, надетая броня и то, что в руках, — из снимка инвентаря."""
    counts: Dict[str, int] = {}
    for item_id, count in (inventory.get("counts") or {}).items():
        try:
            counts[str(item_id)] = int(count)
        except (TypeError, ValueError):
            continue
    armor = [entry.get("item_id") for entry in inventory.get("armor") or [] if entry.get("item_id")]
    held = [entry.get("item_id") for entry in
            list(inventory.get("offhand") or []) + list(inventory.get("hotbar") or [])
            if entry.get("item_id")]
    return counts, armor, held


# Одно и то же предупреждение повторять незачем: существо рядом мод замечает каждые пять
# секунд. Новое содержание (другая угроза, другая мера) проходит сразу.
FOREWARN_REPEAT_SECONDS = 60.0
# Сколько предупреждение «помнится» разбору смерти.
FOREWARN_MEMORY_SECONDS = 180.0
_last_forewarning: Optional[Dict[str, Any]] = None


def _player_preferences() -> Dict[str, Any]:
    from api import profile
    return profile.current_preferences()


def _forewarn_reply(event: Any) -> Optional[GroqAdvice]:
    """Предупреждение по событию «рядом враждебное существо»; None — сказать нечего."""
    global _last_forewarning
    from api.player_state import get_player_state
    from solver.forewarn import ThreatAdvisor, render_forewarning
    from solver.postmortem import focus_plan
    from solver.render import render_summary, render_tree

    mobs = (getattr(event, "event_data", None) or {}).get("types") or []
    counts, armor, held = _equipment(get_player_state().get("inventory") or {})
    analyzer = _death_analyzer()
    warning = ThreatAdvisor(analyzer).assess(mobs, counts, armor=armor, held=held)
    if warning is None or not warning.actionable:
        return None

    # Угроза, от которой этот игрок гибнет чаще всего (профиль): о ней напоминание
    # повторяется вдвое чаще и называет основание.
    preferences = _player_preferences()
    deadly = preferences.get("deadly") == warning.threat_label
    now = time.time()
    previous = _last_forewarning
    repeat = FOREWARN_REPEAT_SECONDS / 2 if deadly else FOREWARN_REPEAT_SECONDS
    if previous and previous["key"] == warning.key and (now - previous["time"] < repeat):
        return None
    _last_forewarning = {"key": warning.key, "threat": warning.threat, "time": now}

    kb = analyzer.kb
    plan = focus_plan(warning.state)
    session = _assistant_session()
    return GroqAdvice(
        response=_clip(render_forewarning(warning, kb) + (
            f" От этой угрозы ты гибнешь чаще всего: {preferences.get('deadly_basis')}."
            if deadly else "")),
        confidence=0.9, level="WARNING",
        threats=[kb.label(mob) or mob for mob in warning.mobs],
        source="forewarn", mode="chat", execute=False, outcome="act",
        assistant_mode=session.mode,
        plan_tree=render_tree(plan, kb) if plan else None,
        plan_summary=render_summary(plan, kb) if plan else None,
        explanation=list(warning.state.explanation) + (
            [f"профиль игрока: угроза «{warning.threat_label}» — "
             f"{preferences.get('deadly_basis')}; повтор предупреждения чаще"] if deadly else []),
    )


def _persona_command(text: str) -> Optional[str]:
    """«Персонаж: кузнец» → ключ пресета; без узнаваемого имени — None."""
    if not PERSONA_COMMAND.search(text or ""):
        return None
    lowered = (text or "").lower()
    for word, key in PERSONA_WORDS:
        if word in lowered:
            return key
    return None


def _campaign_brief() -> Optional[Dict[str, Any]]:
    """Сжатая сводка кампании для мода: кто говорит, какой этап, сколько сделано."""
    from api import campaign as campaigns

    record = campaigns.get_active_campaign()
    if record is None:
        return None
    stage = campaigns.current_stage(record)
    narrator = _assistant_narrator()
    return {
        "id": record["id"],
        "title": record["title"],
        "persona": record.get("persona"),
        "persona_name": narrator.persona_name(record.get("persona")),
        "goal": record["goal"],
        "label": record["label"],
        "status": record["status"],
        "current": record.get("current"),
        "total": len(record.get("stages") or []),
        "stage_label": stage["label"] if stage else None,
        "stage_count": stage["count"] if stage else None,
        "progress_count": stage.get("progress_count", 0) if stage else None,
        "reward_label": stage.get("reward_label") if stage else None,
        "reward_count": stage.get("reward_count") if stage else None,
        "stages": [{"index": s["index"], "label": s["label"], "count": s["count"],
                    "status": s["status"], "progress_count": s.get("progress_count", 0)}
                   for s in record.get("stages") or []],
    }


def _persist_campaign(turn):
    """Запускает кампанию, доказанную конвейером, и даёт слово персонажу.

    Отказ хранилища (идёт другая кампания, занято заданием) превращает исход в отказ: обещать
    путь, которого нет, нельзя. Возвращает итог и реплику персонажа либо None, если
    кампания не запущена и ответ должен собрать обычный формулировщик.
    """
    from api import campaign as campaigns

    session = _assistant_session()
    narrator = _assistant_narrator()
    persona_key, _ = narrator.persona(session.persona)
    result = campaigns.start_campaign(
        turn.target, int(turn.count or 1), mode=session.mode, inventory=_inventory_counts(),
        persona=persona_key, source="assistant",
    )
    if not result.get("ok"):
        turn.outcome = "reject"
        turn.reason = str(result.get("error") or "Не удалось начать кампанию.")
        turn.campaign = None
        turn.plan = turn.plan_tree = turn.plan_summary = None
        return turn, None

    record = result["campaign"]
    why = (turn.stages.get("choice") or {}).get("why") if turn.proposed else None
    intro = narrator.intro(record, proposed=turn.proposed, why=why)
    campaigns.set_campaign_text("intro", intro.text)

    stage = campaigns.current_stage(record)
    parts = [intro.text]
    sources = [intro.source]
    if stage is not None:
        brief = narrator.brief(record, stage)
        campaigns.set_stage_text(stage["index"], "brief", brief.text)
        # Имя персонажа уже прозвучало во вступлении.
        parts.append(_unsigned(brief.text, narrator.persona_name(persona_key)))
        sources.append(brief.source)
    # Старт объявлен этой же репликой: проактивному каналу объявлять его повторно незачем.
    campaigns.consume_campaign_events()

    from orchestrator.narrator import Reply
    source = "model" if all(item == "model" for item in sources) else "template"
    text = " ".join(parts)
    # Вступление и поручение вместе могут не уместиться в строку чата; поручение важнее:
    # без него игроку нечего делать, а вступление остаётся в оверлее.
    if len(text) > CHAT_REPLY_LIMIT and stage is not None:
        text = brief.text
    return turn, Reply(text, source)


def _unsigned(text: str, name: str) -> str:
    prefix = f"{name}: "
    return text[len(prefix):] if text.startswith(prefix) else text


def _inventory_counts() -> Dict[str, int]:
    """Инвентарь из последнего снимка, который прислал мод."""
    from api.player_state import get_player_state

    counts = (get_player_state().get("inventory") or {}).get("counts") or {}
    result: Dict[str, int] = {}
    for item_id, count in counts.items():
        try:
            result[str(item_id)] = int(count)
        except (TypeError, ValueError):
            continue
    return result


def _state_snapshot() -> str:
    from api.player_state import get_player_state_prompt_context
    return get_player_state_prompt_context()


def _screen_facts():
    """Что сейчас на экране игрока, если наблюдатель снял свежий кадр; иначе None."""
    from vision import shared

    try:
        return shared().context()
    except Exception as error:   # экран — подсказка; без него разговор идёт как раньше
        logger.warning(f"[Vision] Экран недоступен: {error}")
        return None


def _world_memory(game: str):
    """Память мира для игры разговора; без неё действия памяти отвечают отказом."""
    from memory.config import settings
    if not settings()["enabled"]:
        return None
    try:
        import memory
        return memory.shared(game)
    except Exception as error:   # память — дополнение: разговор идёт и без неё
        logger.warning(f"[Memory] Память недоступна: {error}")
        return None


def _player_position():
    from api.player_state import current_position
    return current_position()


def _memory_views(turn) -> List[Dict[str, Any]]:
    """Факты, на которых построен ответ, — для карточки «Память» на /chat и в оверлее."""
    facts = getattr(turn, "memory", None) or ()
    if not facts:
        return []
    from api.memory import fact_view, label_of
    names = label_of() if (turn.game or "Minecraft").lower() == "minecraft" else None
    origin = _player_position()
    return [fact_view(fact, origin=origin, names=names) for fact in facts[:10]]


def _gaze_facts(message: ChatMessage) -> Optional[str]:
    """На что игрок смотрит и что держит — по сведениям мода, названиями из базы знаний.

    Идентификатор, которого нет в базе знаний, отбрасывается: в промпт попадают только
    названия известных сущностей, а не произвольная строка из запроса.
    """
    kb = _assistant_pipeline().kb

    def name(thing: Optional[str]) -> Optional[str]:
        thing = (thing or "").strip().lower()
        if not thing or thing == "minecraft:air" or not kb.exists(thing):
            return None
        return kb.label(thing)

    parts = []
    looked = name(message.look_at)
    if looked:
        what = "существо" if message.look_kind == "entity" else "блок"
        parts.append(f"игрок смотрит на {what}: {looked}")
    held = name(message.held)
    if held:
        parts.append(f"в руке: {held}")
    return "; ".join(parts) or None


def _game_command(text: str) -> Optional[str]:
    """Название игры из команды «я играю в …» или None."""
    match = GAME_COMMAND.match(text or "")
    # Длинная фраза — уже не название игры, а рассказ: «играю в кубики с другом, и…».
    # Такая реплика идёт обычным путём.
    if not match or len(match.group(1).split()) > MAX_GAME_WORDS:
        return None
    if NOT_GAME_NAMES.match(match.group(1)):
        return None
    from orchestrator.session import DEFAULT_GAME
    name = match.group(1)
    return DEFAULT_GAME if MINECRAFT_NAMES.search(name) else name


def _mode_command(text: str) -> Optional[str]:
    for mode, pattern in MODE_COMMANDS:
        if pattern.search(text or ""):
            return mode
    return None


def _clip(text: str, limit: int = CHAT_REPLY_LIMIT) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _advice_from_turn(turn, reply_text: str, last: Any, *, source: str) -> GroqAdvice:
    """Переводит итог конвейера в ответ, который понимает мод."""
    threats = getattr(last, "threats_detected", None) or [] if last else []
    level = _determine_severity_level(last, threats) if last else "INFO"
    session = _assistant_session()

    action_type = MOD_ACTION_TYPES.get(turn.action or "")
    executes = turn.outcome == "act" and action_type is not None and bool(turn.command)
    is_summon = turn.action == "summon_entity"

    found_online = turn.outcome == "act" and getattr(turn, "web", None) is not None

    return GroqAdvice(
        response=_clip(reply_text, WEB_REPLY_LIMIT if found_online else CHAT_REPLY_LIMIT),
        confidence=0.9 if source == "model" else 0.8,
        level=level,
        threats=threats,
        source=source,
        mode="action" if executes else "chat",
        execute=executes,
        command=turn.command if executes else None,
        action_type=action_type if executes else None,
        item_id=turn.target if executes and not is_summon else None,
        item_count=int(turn.count) if executes and not is_summon else None,
        entity_id=turn.target if executes and is_summon else None,
        entity_count=int(turn.count) if executes and is_summon else None,
        error=turn.reason if turn.outcome == "reject" else None,
        outcome=turn.outcome,
        assistant_mode=session.mode,
        plan_tree=turn.plan_tree,
        plan_summary=turn.plan_summary,
        plan_alternatives=turn.plan_alternatives,
        explanation=list(turn.explanation or []),
        options=[option.label for option in (turn.options or [])],
        sources=turn.web.sources() if found_online else [],
        game=session.game,
        memory=_memory_views(turn),
        autopilot=_autopilot_brief(),
        companion=_companion_brief(),
    )


# --- «Сделай сам» ---

# Ответы на вопрос «Начать?» и управление запуском разбираются без модели, как смена режима.
AUTOPILOT_YES = re.compile(r"^(да|ага|угу|давай|начинай|поехали|го|yes)\b", re.IGNORECASE)
AUTOPILOT_NO = re.compile(r"^(нет|не надо|не нужно|отмена|отмени|не начинай)\b", re.IGNORECASE)
AUTOPILOT_STOP = re.compile(r"^(стоп|хватит|остановись|останови|прекрати)\b", re.IGNORECASE)
AUTOPILOT_RESUME = re.compile(r"^(продолжай|продолжи|продолжаем|дальше)\b", re.IGNORECASE)

# Слова, с которыми сверяется ответ с опечаткой («наичнай»). Запуск по догадке не начинается:
# похожий ответ переспрашивается.
AUTOPILOT_ANSWER_WORDS = ("давай", "начинай", "поехали", "отмена", "отмени")
AUTOPILOT_NEAR = 0.8


def _near_answer(phrase: str) -> bool:
    """Одно слово, похожее на «да» или «нет» с опечаткой, но не совпавшее ни с одним."""
    from difflib import SequenceMatcher

    word = phrase.strip(" .!?,").lower()
    if " " in word or len(word) < 4:
        return False
    return any(SequenceMatcher(None, word, known).ratio() >= AUTOPILOT_NEAR
               for known in AUTOPILOT_ANSWER_WORDS)


def _autopilot_brief() -> Optional[Dict[str, Any]]:
    from api import autopilot
    try:
        return autopilot.shared().brief()
    except Exception as error:
        logger.warning(f"[Autopilot] Состояние недоступно: {error}")
        return None


def _companion_brief() -> Optional[Dict[str, Any]]:
    from api import companion
    try:
        return companion.shared().brief()
    except Exception as error:
        logger.warning(f"[Companion] Состояние недоступно: {error}")
        return None


# Обращение к помощнику в начале реплики: «помощник, стоп», «бот, продолжай».
COMPANION_ADDRESS = re.compile(r"^\s*(помощник\w*|бот|компаньон\w*)[\s,!:.-]+", re.IGNORECASE)


def _autopilot_context(message: Optional[ChatMessage] = None,
                       payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Сведения для проверки запуска: настройки сервера и что прислал мод."""
    from api.autopilot import settings
    config = settings()
    source = payload if payload is not None else (message.model_dump() if message else {})
    singleplayer = source.get("singleplayer")
    if not config["singleplayer_only"] and singleplayer is not None:
        singleplayer = True
    from api import companion
    return {"enabled": config["enabled"], "singleplayer": singleplayer,
            "available": bool(source.get("autopilot_available")),
            "baritone": bool(source.get("baritone")) and config["use_baritone"],
            "max_effort": config["max_effort"], "auto_select": config["auto_select"],
            "companion": companion.context()}


def _autopilot_command(text: str) -> Optional[str]:
    """Ответ на «да» / «нет» / «стоп» / «продолжай», если они относятся к запуску.

    Запусков может быть два: автопилот мода и помощник. «Помощник, стоп» относится к
    помощнику; без обращения ответ относится к запуску, который его ждёт (последнему, если
    ждут оба).
    """
    from api import autopilot, companion
    phrase = text.strip()
    addressed = COMPANION_ADDRESS.match(phrase)
    if addressed:
        phrase = phrase[addressed.end():].strip()
        services = [companion.shared()]
    else:
        candidates = [(service, service.state()) for service in (companion.shared(), autopilot.shared())]
        candidates = [(service, run) for service, run in candidates if run is not None]
        candidates.sort(key=lambda pair: pair[1].started_at or "", reverse=True)
        services = [service for service, _ in candidates]
    for service in services:
        reply = _run_command(service, phrase)
        if reply:
            return reply
    return None


def _run_command(service, phrase: str) -> Optional[str]:
    from api import autopilot
    run = service.state()
    if run is None:
        return None
    changed = None
    if run.status == autopilot.PENDING:
        if AUTOPILOT_YES.match(phrase):
            changed = service.confirm(run.run_id)
        elif AUTOPILOT_NO.match(phrase):
            changed = service.stop(run_id=run.run_id)
        elif _near_answer(phrase):
            # Замечено в игре: «наичнай» уходило в конвейер, и модель отвечала «не понял, о
            # чём речь», хотя вопрос «Начать?» ещё висел.
            return (f"Не разобрал ответ «{phrase.strip()}». План «{run.label}» ждёт: "
                    f"скажи «да» или «нет».")
    elif run.status in (autopilot.RUNNING, autopilot.PAUSED) and AUTOPILOT_STOP.match(phrase):
        changed = service.stop("по твоей просьбе", run.run_id)
    elif run.status in (autopilot.PAUSED, autopilot.STOPPED) and AUTOPILOT_RESUME.match(phrase):
        changed = service.resume()
    if changed is None:
        return None
    # Объявление уже сказано ответом чата — в опросе мода его повторять не нужно.
    announcement = service.consume_announcement()
    return (announcement or {}).get("response") or changed.message or "Хорошо."


def _persist_execution(turn, context: Dict[str, Any]) -> Optional[str]:
    """Принятый «Сделай сам» становится запуском, ждущим «да»."""
    from api import autopilot, companion
    info = turn.autopilot or {}
    if info.get("executor") == autopilot.COMPANION:
        service = companion.shared()
        run = service.start(turn.target, int(turn.count or 1), label=turn.label,
                            total=int(info.get("total") or 0),
                            delivery=companion.delivery(_world_memory("Minecraft")))
    else:
        service = autopilot.shared()
        run = service.start(turn.target, int(turn.count or 1), label=turn.label,
                            total=int(info.get("total") or 0), baritone=context.get("baritone"))
    if run.status == autopilot.RUNNING:
        announcement = service.consume_announcement()
        return (announcement or {}).get("response")
    return None


async def autopilot_start(payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST /api/autopilot/start: та же проверка, что у «сделай сам» в чате, без модели."""
    from solver.validator import EXECUTE_PLAN
    session = _assistant_session()
    pipeline = _assistant_pipeline()
    goal = str(payload.get("goal") or "").strip()
    resolution = pipeline.resolver.resolve(goal, action=EXECUTE_PLAN) if goal else None
    target = resolution.thing if resolution is not None and resolution.ok else goal
    context = _autopilot_context(payload=payload)
    pipeline._autopilot = context
    pipeline._executor_kind = "companion" if payload.get("executor") == "companion" else "player"
    verdict = pipeline.validator.validate(EXECUTE_PLAN, target or None, payload.get("count", 1),
                                          session.mode)
    if not verdict.allowed:
        return {"ok": False, "reason": verdict.reason, "explanation": verdict.explanation}
    turn = await asyncio.to_thread(pipeline._build_execution, verdict, _inventory_counts(), {},
                                   memory=_world_memory("Minecraft"), position=_player_position())
    if turn.outcome != "act":
        return {"ok": False, "reason": turn.reason, "explanation": turn.explanation}
    _persist_execution(turn, context)
    return {"ok": True, "response": turn.autopilot_summary, "plan_tree": turn.plan_tree,
            "autopilot": _companion_brief() if pipeline._executor_kind == "companion"
            else _autopilot_brief()}


def _persist_quest(turn):
    """Сохраняет принятое решателем задание. Отказ хранилища превращает исход в отказ."""
    from api.challenges import create_challenge

    quest = turn.quest or {}
    result = create_challenge(
        goal_type=quest.get("goal_kind") or "collect",
        goal_target_id=quest.get("target"),
        goal_count=quest.get("goal_count"),
        reward_item_id=quest.get("reward_game_id") or quest.get("reward"),
        reward_count=quest.get("reward_count"),
        source="assistant",
    )
    if not result.get("ok"):
        turn.outcome = "reject"
        turn.reason = str(result.get("error") or "Не удалось сохранить задание.")
        # Задание не сохранено, и показывать план к нему было бы обещанием, которого нет.
        turn.plan = turn.plan_tree = turn.plan_summary = None
    return turn


async def _mode_reply(mode: str, text: str, last: Any) -> GroqAdvice:
    session = _assistant_session()
    session.set_mode(mode)
    reply = (f"Режим: {session.mode_label}. "
             + ("Предметы не выдаю — помогу планом и заданиями."
                if mode == "survival" else "Могу выдавать предметы и призывать существ."))
    result = GroqAdvice(response=reply, confidence=1.0, level="INFO", threats=[],
                        source="rule", mode="chat", outcome="act", assistant_mode=session.mode)
    return await _store_chat_result(result, text)


def _has_knowledge_base(session) -> bool:
    """Есть ли по игре сессии база знаний: Minecraft либо мир из kb/worlds."""
    from kb import games
    return session.is_default_game or games.find(session.game) is not None


async def _game_reply(name: str, text: str) -> GroqAdvice:
    session = _assistant_session()
    session.set_game(name)
    from api import worlds
    # У другой игры свой мир: её заметки не смешиваются с памятью сохранений Minecraft.
    worlds.ensure_game_world(session.game)
    from kb import games
    if session.is_default_game:
        reply = "Возвращаемся к Minecraft: снова работают база знаний, планы и выдача."
    elif games.find(session.game) is not None:
        reply = (f"Игра: {session.game}. База знаний по ней есть: строю планы и отвечаю на "
                 f"вопросы о предметах по ней, остальное ищу в сети.")
    else:
        reply = (f"Игра: {session.game}. Базы знаний по ней у меня нет — отвечаю по "
                 f"найденному в сети и называю источник.")
    result = GroqAdvice(response=reply, confidence=1.0, level="INFO", threats=[], source="rule",
                        mode="chat", outcome="act", assistant_mode=session.mode, game=session.game)
    return await _store_chat_result(result, text)


@router.get("/game")
async def get_assistant_game() -> Dict[str, Any]:
    session = _assistant_session()
    return {"game": session.game, "knowledge_base": _has_knowledge_base(session)}


@router.post("/game")
async def set_assistant_game(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Смена игры со страницы чата. Позже игру будет определять распознавание экрана."""
    session = _assistant_session()
    name = str(payload.get("game") or "")
    from orchestrator.session import DEFAULT_GAME
    if MINECRAFT_NAMES.search(name):
        name = DEFAULT_GAME
    if not session.set_game(name):
        return {"ok": False, "error": "Название игры пустое или слишком длинное.", "game": session.game}
    from api import worlds
    worlds.ensure_game_world(session.game)
    worlds.save()
    return {"ok": True, "game": session.game, "knowledge_base": _has_knowledge_base(session)}


@router.get("/mode")
async def get_assistant_mode() -> Dict[str, Any]:
    session = _assistant_session()
    return {"mode": session.mode, "label": session.mode_label}


@router.post("/mode")
async def set_assistant_mode(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Переключатель режима из оверлея мода."""
    session = _assistant_session()
    if not session.set_mode(str(payload.get("mode") or "")):
        return {"ok": False, "error": "Режим должен быть creative или survival.", "mode": session.mode}
    from api import worlds
    worlds.save()
    return {"ok": True, "mode": session.mode, "label": session.mode_label}


@router.post("/chat")
async def player_chat_message(message: ChatMessage) -> GroqAdvice:
    """Реплика игрока из игрового чата.

    Детерминированные команды разбираются без модели; всё остальное проходит гибридный
    конвейер. Недоступность модели сообщается игроку отдельно и не выдаётся за отказ:
    решения по запросу в этом случае не принималось.
    """
    from orchestrator.llm import ModelUnavailable

    text = (message.text or "").strip()
    _safe_console_log(f"[Chat] Received message: {text}", print_message=False)
    if not text:
        return GroqAdvice(response="...", confidence=0.0, level="INFO", threats=[], source="chat")

    last = _safe_last_log()
    session = _assistant_session()

    mode = _mode_command(text)
    if mode:
        return await _mode_reply(mode, text, last)

    game = _game_command(text)
    if game:
        return await _game_reply(game, text)

    # «Почему?» — по следу правил предыдущей реплики, без модели.
    from orchestrator import why
    if why.is_give_question(text):
        verdict = _assistant_pipeline().validator.validate("give_item", None, 1, session.mode)
        result = GroqAdvice(response=_clip(why.render_give(verdict)), confidence=1.0,
                            level="INFO", threats=[], source="rule", mode="chat", outcome="act",
                            assistant_mode=session.mode, game=session.game,
                            explanation=list(verdict.explanation))
        return await _store_chat_result(result, text)
    # Вопросы о сохранениях («мои миры», «в каком мире у меня есть алмазы») — администратор
    # миров: факты из файлов игры и вывод решателя, без модели.
    from api import saves as world_admin
    if session.is_default_game and (world_admin.WORLDS_QUESTION.match(text)
                                    or world_admin.WHERE_QUESTION.match(text)):
        resolver = _assistant_pipeline().resolver
        told_worlds = await asyncio.to_thread(world_admin.answer, text, None, resolver.resolve)
        if told_worlds:
            result = GroqAdvice(response=_clip(told_worlds), confidence=1.0, level="INFO",
                                threats=[], source="rule", mode="chat", outcome="act",
                                assistant_mode=session.mode, game=session.game,
                                explanation=["администратор миров: сохранения прочитаны с диска"])
            return await _store_chat_result(result, text)
    if why.is_why(text):
        told = session.last_why or {}
        result = GroqAdvice(response=_clip(why.render(session.last_why)), confidence=1.0,
                            level="INFO", threats=[], source="rule", mode="chat", outcome="act",
                            assistant_mode=session.mode, game=session.game,
                            explanation=list(told.get("trace") or []),
                            plan_alternatives=told.get("alternatives"))
        return await _store_chat_result(result, text)

    persona = _persona_command(text)
    if persona:
        session.persona = persona
        name = _assistant_narrator().persona_name(persona)
        return await _store_chat_result(_build_chat_result(
            response=f"Хорошо. Дальше с тобой говорит {name}.",
            last=last, source="chat", confidence=0.9, mode="chat"), text)

    autopilot_reply = _autopilot_command(text)
    if autopilot_reply:
        result = _build_chat_result(response=autopilot_reply, last=last, source="autopilot",
                                    confidence=0.9, mode="chat")
        result.autopilot = _autopilot_brief()
        result.companion = _companion_brief()
        return await _store_chat_result(result, text)

    if CAMPAIGN_CANCEL.search(text):
        from api import campaign as campaigns
        cancelled = campaigns.cancel_campaign()
        campaigns.consume_campaign_events()
        session.campaign = None
        return await _store_chat_result(_build_chat_result(
            response=cancelled.get("summary") or cancelled.get("error") or "Кампании нет.",
            last=last, source="chat", confidence=0.9, mode="chat"), text)

    if _looks_like_claim_challenge_request(text):
        result = _build_chat_result(
            response="Награда за челлендж выдаётся автоматически сразу после выполнения. "
                     "Проверь статус челленджа или инвентарь.",
            last=last, source="chat", confidence=0.9, mode="chat",
        )
        return await _store_chat_result(result, text)

    if _looks_like_challenge_status_request(text):
        return await _store_chat_result(_build_challenge_status_response(last), text)

    # Экран — до чтения игры сессии: разбор кадра может её сменить.
    screen = await asyncio.to_thread(_screen_facts)
    # Сведения игры стоят первыми: они точные, а снимок экрана — распознанный.
    gaze = _gaze_facts(message)
    seen = "; ".join(part for part in (gaze, screen.as_prompt() if screen else None) if part)

    try:
        turn = await asyncio.to_thread(
            _assistant_pipeline().handle, text, mode=session.mode, inventory=_inventory_counts(),
            pending=session.pending, context=session.last_exchange, state=_state_snapshot(),
            game=session.game, screen=seen or None, memory=_world_memory(session.game),
            position=_player_position(), autopilot=_autopilot_context(message),
            preferences=_player_preferences(), last_target=session.last_target)
    except ModelUnavailable as error:
        logger.warning(f"[Chat] Модель недоступна: {error}")
        result = GroqAdvice(
            response="Не могу разобрать запрос: языковая модель сейчас недоступна.",
            confidence=0.0, level="INFO", threats=[], source="fallback", fallback=True,
            mode="chat", error="model_unavailable", assistant_mode=session.mode,
        )
        return await _store_chat_result(result, text)

    if turn.outcome == "act" and turn.action == "create_quest":
        turn = _persist_quest(turn)

    started = None
    if turn.outcome == "act" and turn.action == "execute_plan":
        started = _persist_execution(turn, _autopilot_context(message))

    narrated = None
    if turn.outcome == "act" and turn.action == "start_campaign":
        turn, narrated = await asyncio.to_thread(_persist_campaign, turn)

    if narrated is None:
        from api import profile
        reply = await asyncio.to_thread(
            _assistant_responder().reply, turn, text,
            state=_state_snapshot(), summary=session.summary(), window=session.window(),
            profile=profile.prompt_line(),
        )
    else:
        reply = narrated
    session.record(text, turn, reply.text)
    # Исход реплики — в профиль игрока: он общий для всех миров и игр.
    from api import profile
    profile.observe_turn(session.game, turn, _assistant_pipeline().kb)

    result = _advice_from_turn(turn, (reply.text + " " + started) if started else reply.text,
                               last, source=reply.source)
    if screen is not None:
        result.screen = screen.to_dict()
        result.explanation.insert(0, f"по снимку экрана: {screen.summary or screen.as_prompt()}")
    if gaze:
        result.explanation.insert(0, f"по сведениям игры: {gaze}")
    if narrated is not None:
        result.campaign = _campaign_brief()
    _safe_console_log(f"[Chat] {turn.outcome} {turn.action} {turn.target}: {result.response}",
                      print_message=False)
    return await _store_chat_result(result, text)


@router.get("/models/available")
async def get_available_llm_models() -> Dict[str, Any]:
    """Get list of available LLM models."""
    models = get_available_models()
    current = llm_config.model_type
    
    model_details = {}
    for model in models:
        model_details[model] = get_model_info(model)
    
    # Какой ключ в работе у текущего провайдера — без самого ключа: откуда взят, отпечаток
    # и нет ли в окружении другого, который раньше мог его подменять.
    from api import keys
    from api.groq_client import PROVIDER_KEY_NAMES
    provider = getattr(llm_config.get_active_model(), "provider", None)
    names = PROVIDER_KEY_NAMES.get(provider or "")

    return {
        "current_model": current,
        "available_models": models,
        "model_details": model_details,
        "provider": provider,
        "key": keys.describe(*names) if names else None,
    }


@router.post("/models/switch")
async def switch_llm_model(model_type: str) -> Dict[str, Any]:
    """Switch to a different LLM model.
    
    Args:
        model_type: Name of the model to switch to ('qwen' or 'llama')
        
    Returns:
        Updated configuration
    """
    global groq_client, llm_config
    
    try:
        updated_config = set_model_type(model_type)
        # Reinitialize groq_client with new config
        groq_client = GroqClient(llm_config=updated_config)
        
        return {
            "status": "success",
            "message": f"Switched to model: {model_type}",
            "current_model": updated_config.model_type,
            "model_info": get_model_info(model_type)
        }
    except ValueError as e:
        return {
            "status": "error",
            "message": str(e),
            "available_models": get_available_models()
        }


@router.get("/prompts")
async def get_llm_prompts() -> Dict[str, Any]:
    prompts = get_prompt_config()
    return {
        "status": "success",
        "prompts": prompts.model_dump(),
    }


@router.put("/prompts")
async def update_llm_prompts(prompts: PromptsConfig) -> Dict[str, Any]:
    global groq_client, llm_config

    updated_config = set_prompt_config(prompts)
    llm_config = updated_config
    groq_client = GroqClient(llm_config=updated_config)
    return {
        "status": "success",
        "message": "LLM prompts updated",
        "prompts": updated_config.prompts.model_dump() if updated_config.prompts else {},
    }


@router.get("/history")
async def get_response_history(limit: int = 100) -> List[Dict[str, Any]]:
    """Get LLM response history (newest first)."""
    return list(reversed(_response_history[-max(1, limit):]))


@router.get("/compact")
async def get_compact_status() -> Dict[str, Any]:
    """Компактная сводка состояния для внутриигрового оверлея.
    
    Возвращает:
    - последний совет
    - здоровье игрока (из последнего лога)
    - активный челлендж и прогресс
    - время последнего события
    """
    last = _safe_last_log()
    refresh_challenge_progress()
    active = get_active_challenge()
    # Кампания для вкладки оверлея: персонаж, этапы с отметками, прогресс текущего.
    from api import campaign as campaigns
    campaigns.refresh_campaign_progress()
    campaign_brief = _campaign_brief()

    # Получаем последний совет из кэша
    advice_text = None
    advice_level = "INFO"
    if _last_rp_response:
        advice_text = _last_rp_response.get("response")
        advice_level = _last_rp_response.get("level", "INFO")
    
    return {
        "advice": advice_text,
        "advice_level": advice_level,
        "health": getattr(last, "player_health", None) if last else None,
        "last_event": getattr(last, "event_type", None) if last else None,
        "challenge": {
            "title": active.get("title") if active else None,
            "status": active.get("status") if active else None,
            "progress": f"{active.get('progress_count', 0)}/{active.get('goal_count', 1)}" if active else None,
            "goal_type": active.get("goal_type") if active else None,
            "reward": active.get("reward_item_name") or active.get("reward_item_id") if active else None,
        } if active else None,
        "campaign": campaign_brief,
        "progression": _progress_brief(),
        "assistant_mode": _assistant_session().mode,
        "world": _world_brief(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.websocket("/ws")
async def responses_websocket(websocket: WebSocket):
    """WebSocket for real-time LLM response updates."""
    await websocket.accept()
    _response_ws_clients.append(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        if websocket in _response_ws_clients:
            _response_ws_clients.remove(websocket)
