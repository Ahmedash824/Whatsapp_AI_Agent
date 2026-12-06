from fastapi import FastAPI
from pydantic import BaseModel, Field
from app.routes.webhook import router as webhook_router
from app.services.agent_service import chat

app = FastAPI(title='WhatsApp Gemini AI Agent')
app.include_router(webhook_router)

class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1)
    message: str = Field(min_length=1)

@app.get('/')
async def health():
    return {'status': 'running'}

@app.post('/chat')
async def local_chat(request: ChatRequest):
    return {'status': 'success', 'response': await chat(request.session_id, request.message)}
