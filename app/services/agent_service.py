import asyncio
import json
from collections import defaultdict
import httpx
from app.config import GEMINI_API_KEY, GEMINI_MODEL
from app.tools.orders import DECLARATIONS, FUNCTIONS

# In-memory memory: last 10 user/model turns, cleared when the server restarts.
_sessions = defaultdict(list)
_locks = defaultdict(asyncio.Lock)

async def chat(session_id: str, message: str) -> str:
    if not GEMINI_API_KEY:
        raise RuntimeError('GEMINI_API_KEY is missing')
    async with _locks[session_id]:
        history = list(_sessions[session_id])
        history.append({'role': 'user', 'parts': [{'text': message}]})
        url = f'https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent'
        async with httpx.AsyncClient(timeout=60) as client:
            for _ in range(6):
                payload = {
                    'contents': history,
                    'systemInstruction': {'parts': [{'text': 'You are a helpful WhatsApp order support assistant. Never invent order statuses. Use tools for order data. Ask for an order ID when missing.'}]},
                    'tools': [{'functionDeclarations': DECLARATIONS}],
                }
                resp = await client.post(url, params={'key': GEMINI_API_KEY}, json=payload)
                resp.raise_for_status()
                data = resp.json()
                candidates = data.get('candidates', [])
                if not candidates:
                    raise RuntimeError('Gemini returned no candidates: ' + json.dumps(data)[:500])
                model_content = candidates[0].get('content', {})
                parts = model_content.get('parts', [])
                calls = [p['functionCall'] for p in parts if 'functionCall' in p]
                history.append({'role': 'model', 'parts': parts})
                if not calls:
                    answer = '\n'.join(p.get('text', '') for p in parts).strip() or 'Sorry, I could not generate a response.'
                    _sessions[session_id] = history[-20:]
                    return answer
                tool_parts = []
                for call in calls:
                    name = call.get('name', '')
                    args = call.get('args', {})
                    fn = FUNCTIONS.get(name)
                    try:
                        result = fn(**args) if fn else {'error': 'Unknown function'}
                    except (TypeError, ValueError) as exc:
                        result = {'error': str(exc)}
                    tool_parts.append({'functionResponse': {'name': name, 'response': {'result': result}}})
                history.append({'role': 'user', 'parts': tool_parts})
        raise RuntimeError('Maximum tool-call rounds reached')
