"""Gemini function-calling agent with per-customer conversation memory."""
import inspect
import json
import logging

from app.config import get_settings
from app.http_client import get_client
from app.retry import request_with_retry
from app.stores import SessionStore
from app.tools.orders import DECLARATIONS, FUNCTIONS, ToolContext

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 6
SYSTEM_PROMPT = (
    'You are a helpful WhatsApp order support assistant. Keep replies short and friendly. '
    'Never invent order data: use the tools for anything about orders. '
    "Ask for the order number when it's missing, or use list_my_orders. "
    'To cancel an order: call request_order_cancellation, then ask the customer to confirm, and only '
    'call confirm_order_cancellation after they reply yes in a new message. '
    "Reply in the customer's language."
)
FALLBACK_REPLY = "Sorry, I'm having trouble right now. Please try again in a few minutes."


class AgentError(RuntimeError):
    """The model could not produce an answer (API failure, bad response, tool loop)."""


_sessions: SessionStore | None = None


def get_sessions() -> SessionStore:
    global _sessions
    if _sessions is None:
        s = get_settings()
        _sessions = SessionStore(s.session_ttl_seconds, s.max_sessions)
    return _sessions


async def _generate(contents: list[dict]) -> list[dict]:
    s = get_settings()
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{s.gemini_model}:generateContent'
    payload = {
        'contents': contents,
        'systemInstruction': {'parts': [{'text': SYSTEM_PROMPT}]},
        'tools': [{'functionDeclarations': DECLARATIONS}],
    }
    # The key goes in a header, never the URL, so it can't leak into logs or error messages.
    headers = {'x-goog-api-key': s.gemini_api_key.get_secret_value()}
    client = get_client()
    resp = await request_with_retry(
        lambda: client.post(url, headers=headers, json=payload, timeout=s.gemini_timeout_seconds),
        attempts=s.gemini_max_retries, what='Gemini generateContent')
    if resp.status_code != 200:
        raise AgentError(f'Gemini HTTP {resp.status_code}: {resp.text[:300]}')
    data = resp.json()
    candidates = data.get('candidates') or []
    parts = (candidates[0].get('content') or {}).get('parts') if candidates else None
    if not parts:
        reason = candidates[0].get('finishReason') if candidates else data.get('promptFeedback')
        raise AgentError(f'Gemini returned no content (reason: {json.dumps(reason)[:200]})')
    return parts


def _run_tool(ctx: ToolContext, call: dict) -> dict:
    name = call.get('name', '')
    fn = FUNCTIONS.get(name)
    if fn is None:
        return {'error': f'Unknown function {name}'}
    allowed = set(inspect.signature(fn).parameters) - {'ctx'}
    args = {k: v for k, v in (call.get('args') or {}).items() if k in allowed}
    try:
        return fn(ctx, **args)
    except (TypeError, ValueError) as exc:
        return {'error': str(exc)}


async def chat(session_id: str, message: str) -> str:
    """Answer one customer message. Raises AgentError if the model can't answer."""
    s = get_settings()
    session = get_sessions().get(session_id)
    async with session.lock:
        ctx = ToolContext(customer_id=session_id, turn=session.turn_count + 1)
        turn: list[dict] = [{'role': 'user', 'parts': [{'text': message}]}]
        prior = session.history()
        for _ in range(MAX_TOOL_ROUNDS):
            parts = await _generate(prior + turn)
            turn.append({'role': 'model', 'parts': parts})
            calls = [p['functionCall'] for p in parts if 'functionCall' in p]
            if not calls:
                answer = '\n'.join(p['text'] for p in parts if 'text' in p and not p.get('thought')).strip()
                if not answer:
                    raise AgentError('Gemini returned an empty answer')
                # Only completed turns are saved, so a failure leaves memory untouched.
                session.turns = (session.turns + [turn])[-s.history_max_turns:]
                session.turn_count = ctx.turn
                return answer
            responses = []
            for call in calls:
                result = _run_tool(ctx, call)
                logger.info('tool %s(%s) -> %s', call.get('name'), call.get('args'), result)
                responses.append({'functionResponse': {'name': call.get('name', ''), 'response': {'result': result}}})
            turn.append({'role': 'user', 'parts': responses})
        raise AgentError('Maximum tool-call rounds reached')
