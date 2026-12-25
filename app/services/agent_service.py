"""Gemini function-calling agent with per-customer conversation memory."""
import inspect
import json
import logging
from datetime import timedelta

from app.config import get_settings
from app.db import Conversation, db_session, utcnow
from app.http_client import get_client
from app.locks import KeyedLocks
from app.retry import request_with_retry
from app.tools.orders import DECLARATIONS, FUNCTIONS, NOT_LINKED, ToolContext

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 6
SYSTEM_PROMPT = (
    'You are a helpful Telegram order support assistant. Keep replies short and friendly. '
    'Never invent order data: use the tools for anything about orders. '
    "Ask for the order number when it's missing, or use list_my_orders. "
    'To cancel an order: call request_order_cancellation, then ask the customer to confirm, and only '
    'call confirm_order_cancellation after they reply yes in a new message. '
    'You can only list orders, check their status and cancel them. You have no information about products, '
    'prices, stock, delivery times, refunds or shop policies, and you cannot place orders. If asked about any '
    'of these, say plainly that you cannot help with it here, and never guess or imply what the shop sells. '
    'If an earlier reply of yours claimed otherwise, correct it. '
    "Reply in the customer's language."
)
FALLBACK_REPLY = "Sorry, I'm having trouble right now. Please try again in a few minutes."


class AgentError(RuntimeError):
    """The model could not produce an answer (API failure, bad response, tool loop)."""


# One conversation at a time per customer (single-process deployment; see README).
customer_locks = KeyedLocks()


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


async def _run_tool(ctx: ToolContext, call: dict) -> dict:
    name = call.get('name', '')
    fn = FUNCTIONS.get(name)
    if fn is None:
        return {'error': f'Unknown function {name}'}
    if ctx.customer_id is None:
        return NOT_LINKED
    allowed = set(inspect.signature(fn).parameters) - {'ctx'}
    args = {k: v for k, v in (call.get('args') or {}).items() if k in allowed}
    try:
        return await fn(ctx, **args)
    except (TypeError, ValueError) as exc:
        return {'error': str(exc)}


async def chat(conversation_id: str, message: str, customer_id: str | None) -> str:
    """Answer one customer message. Raises AgentError if the model can't answer.

    customer_id (the verified phone number) decides whose orders the tools can see.
    """
    s = get_settings()
    async with customer_locks.hold(conversation_id), db_session() as db:
        conv = await db.get(Conversation, conversation_id)
        if conv is None:
            conv = Conversation(customer_id=conversation_id, turns=[], turn_count=0)
        elif utcnow() - conv.updated_at > timedelta(seconds=s.session_ttl_seconds):
            conv.turns = []  # stale conversation: start fresh (turn_count keeps counting)
        ctx = ToolContext(customer_id=customer_id, turn=conv.turn_count + 1, db=db)
        prior = [content for turn in conv.turns for content in turn]
        turn: list[dict] = [{'role': 'user', 'parts': [{'text': message}]}]
        for _ in range(MAX_TOOL_ROUNDS):
            parts = await _generate(prior + turn)
            turn.append({'role': 'model', 'parts': parts})
            calls = [p['functionCall'] for p in parts if 'functionCall' in p]
            if not calls:
                answer = '\n'.join(p['text'] for p in parts if 'text' in p and not p.get('thought')).strip()
                if not answer:
                    raise AgentError('Gemini returned an empty answer')
                # Only completed turns are saved, trimmed by whole turns so every
                # functionCall stays paired with its functionResponse.
                conv.turns = (list(conv.turns) + [turn])[-s.history_max_turns:]
                conv.turn_count = ctx.turn
                conv.updated_at = utcnow()
                db.add(conv)
                await db.commit()
                return answer
            responses = []
            for call in calls:
                result = await _run_tool(ctx, call)
                logger.info('tool %s(%s) -> %s', call.get('name'), call.get('args'), result)
                response = {'name': call.get('name', ''), 'response': {'result': result}}
                if call.get('id'):  # newer models number their calls; the answer must match
                    response['id'] = call['id']
                responses.append({'functionResponse': response})
            turn.append({'role': 'user', 'parts': responses})
        raise AgentError('Maximum tool-call rounds reached')
