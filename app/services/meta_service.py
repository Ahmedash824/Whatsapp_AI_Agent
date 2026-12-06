import httpx
from app.config import META_ACCESS_TOKEN, META_PHONE_NUMBER_ID, META_GRAPH_API_VERSION

async def send_text(to: str, body: str):
    if not META_ACCESS_TOKEN or not META_PHONE_NUMBER_ID:
        raise RuntimeError('Meta credentials are missing')
    url = f'https://graph.facebook.com/{META_GRAPH_API_VERSION}/{META_PHONE_NUMBER_ID}/messages'
    payload = {'messaging_product': 'whatsapp', 'to': to, 'type': 'text', 'text': {'body': body[:4096]}}
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(url, headers={'Authorization': f'Bearer {META_ACCESS_TOKEN}'}, json=payload)
        response.raise_for_status()
        return response.json()
