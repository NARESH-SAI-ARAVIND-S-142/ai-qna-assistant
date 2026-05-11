import json
import os
import secrets
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, Generator, List, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import EventSourceResponse
from openai import OpenAI
from pydantic import BaseModel
from pypdf import PdfReader

load_dotenv()

DATABASE_PATH = Path(__file__).parent / "data.db"
OPENAI_API_KEY = os.getenv("GROQ_API_KEY") or os.getenv("OPENAI_API_KEY")
if not OPENAI_API_KEY:
    raise RuntimeError("Missing API key. Set GROQ_API_KEY or OPENAI_API_KEY in the environment.")

OPENAI_API_BASE_URL = os.getenv("OPENAI_API_BASE_URL", "https://api.groq.com/openai/v1")
client = OpenAI(api_key=OPENAI_API_KEY, base_url=OPENAI_API_BASE_URL)

app = FastAPI(title="AI Q&A Assistant")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if os.getenv("ALLOW_ALL_ORIGINS", "true") == "true" else [],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AuthRequest(BaseModel):
    username: str
    password: str


class SessionCreateRequest(BaseModel):
    name: str


class AskRequest(BaseModel):
    question: str
    session_id: Optional[str] = None


class RAGRequest(BaseModel):
    query: str
    session_id: Optional[str] = None


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database() -> None:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT UNIQUE,
            password TEXT,
            token TEXT UNIQUE,
            created_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            name TEXT,
            created_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            role TEXT,
            content TEXT,
            created_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            title TEXT,
            content TEXT,
            created_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS embeddings (
            id TEXT PRIMARY KEY,
            document_id TEXT,
            chunk TEXT,
            vector TEXT,
            created_at TEXT
        )
        """
    )
    conn.commit()
    conn.close()


def hash_password(password: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_DNS, password).hex


def create_token() -> str:
    return secrets.token_hex(24)


def get_current_user(request: Request) -> Optional[Dict]:
    auth = request.headers.get("Authorization")
    if not auth or not auth.startswith("Bearer "):
        return None
    token = auth.split("Bearer ")[1].strip()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, username FROM users WHERE token = ?", (token,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    return {"id": row["id"], "username": row["username"], "token": token}


@app.on_event("startup")
def startup() -> None:
    initialize_database()


@app.get("/")
def home() -> Dict[str, str]:
    return {"message": "AI Assistant Backend Running"}


@app.post("/register")
def register(auth: AuthRequest) -> Dict[str, str]:
    if not auth.username or not auth.password:
        raise HTTPException(status_code=400, detail="Username and password are required.")

    user_id = uuid.uuid4().hex
    token = create_token()
    hashed_password = hash_password(auth.password)
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO users (id, username, password, token, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, auth.username, hashed_password, token, datetime.utcnow().isoformat()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="Username is already taken.")
    conn.close()
    return {"token": token, "username": auth.username}


@app.post("/login")
def login(auth: AuthRequest) -> Dict[str, str]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, password FROM users WHERE username = ?", (auth.username,))
    row = cursor.fetchone()
    if not row or row["password"] != hash_password(auth.password):
        conn.close()
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    token = create_token()
    cursor.execute("UPDATE users SET token = ? WHERE id = ?", (token, row["id"]))
    conn.commit()
    conn.close()
    return {"token": token, "username": auth.username}


@app.get("/sessions")
def list_sessions(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, name, created_at FROM sessions WHERE user_id = ? ORDER BY created_at DESC",
        (user["id"],),
    )
    sessions = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return {"sessions": sessions}


@app.post("/sessions")
def create_session(request: Request, payload: SessionCreateRequest):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    session_id = uuid.uuid4().hex
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO sessions (id, user_id, name, created_at) VALUES (?, ?, ?, ?)",
        (session_id, user["id"], payload.name, datetime.utcnow().isoformat()),
    )
    conn.commit()
    conn.close()
    return {"id": session_id, "name": payload.name}


@app.get("/sessions/{session_id}")
def get_session(session_id: str, request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, name FROM sessions WHERE id = ? AND user_id = ?",
        (session_id, user["id"]),
    )
    session = cursor.fetchone()
    if not session:
        conn.close()
        raise HTTPException(status_code=404, detail="Session not found.")

    cursor.execute(
        "SELECT role, content, created_at FROM messages WHERE session_id = ? ORDER BY created_at",
        (session_id,),
    )
    messages = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return {"id": session_id, "name": session["name"], "messages": messages}


@app.post("/ask")
def ask_ai(request: Request, payload: AskRequest):
    if not payload.question.strip():
        raise HTTPException(status_code=400, detail="Question cannot be empty.")

    user = get_current_user(request)
    session_id = payload.session_id
    if user and session_id:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id FROM sessions WHERE id = ? AND user_id = ?", (session_id, user["id"])
        )
        if not cursor.fetchone():
            conn.close()
            raise HTTPException(status_code=404, detail="Session not found.")
    else:
        session_id = session_id or "guest"

    messages = [
        {"role": "system", "content": "You are a friendly AI assistant that answers clearly and uses markdown when helpful."},
        {"role": "user", "content": payload.question.strip()},
    ]

    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=messages,
        temperature=0.9,
        max_tokens=500,
        top_p=1,
    )
    ai_response = response.choices[0].message.content

    if user and session_id != "guest":
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, session_id, "user", payload.question.strip(), datetime.utcnow().isoformat()),
        )
        cursor.execute(
            "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, session_id, "assistant", ai_response, datetime.utcnow().isoformat()),
        )
        conn.commit()
        conn.close()

    return {"question": payload.question, "response": ai_response}


def stream_chat(question: str) -> Generator[str, None, None]:
    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system", "content": "You are a helpful AI assistant that answers clearly and uses markdown when helpful."},
            {"role": "user", "content": question},
        ],
        temperature=0.9,
        max_tokens=500,
        top_p=1,
        stream=True,
    )

    for chunk in response:
        try:
            delta = chunk.choices[0].delta
            content_piece = delta.get("content", "") if isinstance(delta, dict) else getattr(delta, "get", lambda k, d=None: d)("content", "")
            if content_piece:
                yield f"data: {json.dumps({"delta": content_piece})}\n\n"
        except Exception:
            continue

    yield "data: [DONE]\n\n"


@app.get("/ask-stream")
def ask_stream(question: str, session_id: Optional[str] = None):
    if not question.strip():
        raise HTTPException(status_code=400, detail="Question cannot be empty.")
    return EventSourceResponse(stream_chat(question.strip()))


@app.post("/upload-pdf")
def upload_pdf(request: Request, file: UploadFile = File(...), session_id: Optional[str] = None):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF uploads are supported.")

    contents = file.file.read()
    reader = PdfReader(contents)
    text_parts: List[str] = []
    for page in reader.pages:
        text_parts.append(page.extract_text() or "")

    document_text = "\n\n".join(text_parts).strip()
    if not document_text:
        raise HTTPException(status_code=400, detail="PDF did not contain extractable text.")

    document_id = uuid.uuid4().hex
    document_title = file.filename
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO documents (id, session_id, title, content, created_at) VALUES (?, ?, ?, ?, ?)",
        (document_id, session_id or "guest", document_title, document_text, datetime.utcnow().isoformat()),
    )
    conn.commit()

    chunks = [document_text[i : i + 1000] for i in range(0, len(document_text), 1000)]
    for chunk in chunks:
        emb = client.embeddings.create(model="text-embedding-3-small", input=chunk)
        vector = emb.data[0].embedding
        cursor.execute(
            "INSERT INTO embeddings (id, document_id, chunk, vector, created_at) VALUES (?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, document_id, chunk, json.dumps(vector), datetime.utcnow().isoformat()),
        )
    conn.commit()
    conn.close()

    return {"document_id": document_id, "title": document_title, "chunks": len(chunks)}


def cosine_similarity(a: List[float], b: List[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    mag_a = sum(x * x for x in a) ** 0.5
    mag_b = sum(x * x for x in b) ** 0.5
    if not mag_a or not mag_b:
        return 0.0
    return dot / (mag_a * mag_b)


@app.post("/query-rag")
def query_rag(request: Request, payload: RAGRequest):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    emb_response = client.embeddings.create(model="text-embedding-3-small", input=payload.query)
    query_vector = emb_response.data[0].embedding

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT chunk, vector FROM embeddings")
    embeddings = []
    for row in cursor.fetchall():
        embeddings.append(
            {"chunk": row["chunk"], "vector": json.loads(row["vector"])}
        )
    conn.close()

    ranked = sorted(
        embeddings,
        key=lambda item: cosine_similarity(item["vector"], query_vector),
        reverse=True,
    )[:3]
    context = "\n\n".join(item["chunk"] for item in ranked)

    messages = [
        {"role": "system", "content": "You are a helpful AI assistant. Use the provided context to answer clearly."},
        {"role": "user", "content": f"Context:\n{context}\n\nQuestion:\n{payload.query}"},
    ]

    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=messages,
        temperature=0.7,
        max_tokens=500,
    )
    ai_response = response.choices[0].message.content
    return {"response": ai_response, "context": context}
