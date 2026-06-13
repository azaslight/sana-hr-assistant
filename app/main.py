"""
main.py
~~~~~~~
FastAPI application entry point (Optimized for OpenRouter via HTTPX).

Endpoints
---------
POST /api/chat          — main chat endpoint
GET  /api/sessions      — list active sessions (admin/debug)
GET  /api/reports       — list generated reports (admin/debug)
GET  /health            — liveness probe for Docker/k8s
"""

import logging
from contextlib import asynccontextmanager

import httpx  # Используем чистый HTTP-клиент вместо капризного SDK
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.config import settings
from app.database import (
    append_message,
    list_reports,
    list_sessions,
    load_history,
    save_report,
)
from app.prompts import SYSTEM_PROMPT, resolve_vacancy

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
)
log = logging.getLogger("sana-hr")


# ── Lifespan ───────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(_app: FastAPI):
    log.info("Sana HR Assistant starting up…")
    yield
    log.info("Sana HR Assistant shutting down.")


# ── App factory ───────────────────────────────────────────────────────────────
app = FastAPI(
    title="Sana HR Assistant",
    description="AI-powered technical interview assistant for SanaUp.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # restrict in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Schemas ────────────────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    session_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_-]+$",
        examples=["sess_abc123"],
        description="Unique identifier for the conversation session.",
    )
    message: str = Field(
        ...,
        min_length=1,
        max_length=4096,
        description="Candidate's message to the assistant.",
    )


class ChatResponse(BaseModel):
    session_id: str
    assistant_message: str
    interview_complete: bool = False
    report_saved_at: str | None = None


# ── Core LLM call via OpenRouter ───────────────────────────────────────────────

async def call_llm(history: list[dict[str, str]]) -> str:
    """
    Прямой POST-запрос в OpenRouter через httpx.
    Обходит любые блокировки заголовков и использует модель из настроек .env.
    """
    # Форматируем историю сообщений для стандартного Chat Completion API
    formatted_messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for msg in history:
        formatted_messages.append({
            "role": msg["role"],
            "content": msg["content"]
        })

    # Собираем полезную нагрузку (payload)
    payload = {
        "model": settings.model_name,  # Динамически берется из .env (google/gemini-2.5-flash)
        "messages": formatted_messages,
        "temperature": settings.temperature,
        "max_tokens": settings.max_tokens
    }

    # Чистые заголовки авторизации OpenRouter
    headers = {
        "Authorization": f"Bearer {settings.anthropic_api_key}",
        "Content-Type": "application/json"
    }

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                json=payload,
                headers=headers,
                timeout=30.0
            )
        except Exception as exc:
            log.error("Network error while calling OpenRouter: %s", exc)
            raise HTTPException(status_code=502, detail=f"API connection error: {exc}")

        if response.status_code != 200:
            log.error("OpenRouter returned error %d: %s", response.status_code, response.text)
            raise HTTPException(
                status_code=502, 
                detail=f"LLM error from OpenRouter (Status {response.status_code}): {response.text}"
            )
            
        result = response.json()
        try:
            return result["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            log.error("Unexpected JSON structure from OpenRouter: %s", result)
            raise ValueError("LLM returned no text content block.")


# ── Endpoints ──────────────────────────────────────────────────────────────────

@app.post("/api/chat", response_model=ChatResponse, summary="Send a message to Sana")
async def chat(req: ChatRequest) -> ChatResponse:
    """
    Main conversational endpoint.
    """
    log.info("Session %s — user: %r", req.session_id, req.message[:80])

    # 1 & 2 — load history and append user message
    history = await append_message(req.session_id, "user", req.message)

    # 3 — call LLM
    assistant_text = await call_llm(history)

    log.info("Session %s — assistant: %r", req.session_id, assistant_text[:80])

    # 4 — persist assistant reply
    await append_message(req.session_id, "assistant", assistant_text)

    # 5 — detect interview completion
    interview_complete = "[INTERVIEW_COMPLETE]" in assistant_text
    report_path_str: str | None = None

    if interview_complete:
        # Strip the internal marker before sending to the client
        assistant_text = assistant_text.replace("[INTERVIEW_COMPLETE]", "").strip()

        # Try to extract the vacancy from history for the report
        vacancy = _detect_vacancy_from_history(history)
        report_path = await save_report(
            req.session_id,
            extra_meta={"vacancy": vacancy},
        )
        report_path_str = str(report_path)
        log.info("Session %s — report saved at %s", req.session_id, report_path_str)

    return ChatResponse(
        session_id=req.session_id,
        assistant_message=assistant_text,
        interview_complete=interview_complete,
        report_saved_at=report_path_str,
    )


@app.get("/api/sessions", summary="List active sessions (debug)")
async def get_sessions() -> dict:
    sessions = await list_sessions()
    return {"count": len(sessions), "sessions": sessions}


@app.get("/api/reports", summary="List generated reports (debug)")
async def get_reports() -> dict:
    reports = await list_reports()
    return {"count": len(reports), "reports": reports}


@app.get("/health", summary="Liveness probe")
async def health() -> dict:
    return {"status": "ok", "model": settings.model_name}


# ── Internal utilities ─────────────────────────────────────────────────────────

def _detect_vacancy_from_history(history: list[dict[str, str]]) -> str:
    """
    Scan user messages to detect which vacancy was selected.
    Returns a human-readable string or 'unknown'.
    """
    for msg in history:
        if msg["role"] == "user":
            canonical = resolve_vacancy(msg["content"])
            if canonical:
                return canonical
    return "unknown"