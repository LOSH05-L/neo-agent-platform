import io
import json
import os
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from backend.auth import get_current_user

router = APIRouter(tags=["suggestions"])


def _extract_resume_text(filename: str, raw_bytes: bytes) -> str:
    lower = (filename or "").lower()
    if lower.endswith(".pdf"):
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw_bytes))
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception:
            pass
    if lower.endswith(".docx"):
        try:
            import docx
            doc = docx.Document(io.BytesIO(raw_bytes))
            return "\n".join(p.text for p in doc.paragraphs)
        except Exception:
            pass
    return raw_bytes.decode("utf-8", errors="ignore")


def _call_llm_suggestions(context_text: str) -> List[dict]:
    """
    Calls Gemini (or Groq fallback) if API keys are configured in .env;
    falls back to smart keyword-matched suggestions if offline.
    """
    prompt = (
        "You are N.E.O. (No External Operator), an autonomous software & engineering project architect.\n"
        "Based on the user's resume or interests below, return ONLY a JSON array of 3 tailored project suggestions.\n"
        "Each object MUST have keys: title, domain (one of 'ai_ml', 'web_dev', 'engineering'), "
        "summary (1 sentence), stack (short string), and custom_prompt (a detailed, ready-to-run N.E.O. build prompt).\n\n"
        f"USER PROFILE / INTERESTS:\n{context_text[:5000]}"
    )

    gemini_key = os.getenv("GEMINI_API_KEY", "")
    if gemini_key:
        try:
            import urllib.request
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent?key={gemini_key}"
            body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode()
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode())
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            m = re.search(r"\[.*\]", text, re.DOTALL)
            if m:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, list) and parsed:
                    return parsed[:4]
        except Exception:
            pass

    # Deterministic fallback tailored to detected keywords
    low = context_text.lower()
    suggestions = []
    if any(k in low for k in ["pytorch", "ml", "ai", "data", "nlp", "vision", "churn"]):
        suggestions.append({
            "title": "Predictive Churn & Retention API",
            "domain": "ai_ml",
            "summary": "End-to-end PyTorch/scikit-learn churn scoring service with FastAPI and pytest verification.",
            "stack": "PyTorch · FastAPI · pytest",
            "custom_prompt": "Build a PyTorch customer churn prediction pipeline with FastAPI inference endpoints, HTML analytics UI, and pytest suite",
        })
    if any(k in low for k in ["react", "html", "web", "fastapi", "api", "sql", "backend", "full"]):
        suggestions.append({
            "title": "Full-Stack Task & Webhook Hub",
            "domain": "web_dev",
            "summary": "FastAPI REST backend paired with a responsive HTML/Tailwind control panel and SQLite storage.",
            "stack": "FastAPI · SQLite · HTML UI",
            "custom_prompt": "Build a FastAPI task and webhook manager with SQLite persistence, responsive HTML dashboard UI, and pytest coverage",
        })
    if any(k in low for k in ["pid", "motor", "iot", "control", "embedded", "signal", "sensor", "cad"]):
        suggestions.append({
            "title": "Closed-Loop PID Telemetry Simulator",
            "domain": "engineering",
            "summary": "Numerical step-response PID controller with stability metrics and live web visualizer.",
            "stack": "NumPy · SciPy · HTML Telemetry",
            "custom_prompt": "Build a DC motor PID controller simulator with overshoot/settling-time metrics, FastAPI endpoint, and interactive HTML chart UI",
        })

    while len(suggestions) < 3:
        fallback_pool = [
            {
                "title": "Autonomous API Health & Latency Monitor",
                "domain": "web_dev",
                "summary": "FastAPI uptime monitor with SQLite history and a live HTML status dashboard.",
                "stack": "FastAPI · SQLite · HTML UI",
                "custom_prompt": "Build a FastAPI endpoint health monitor with SQLite logs, HTML status UI, and pytest suite",
            },
            {
                "title": "Document RAG Search Microservice",
                "domain": "ai_ml",
                "summary": "Lightweight text chunking and TF-IDF/embedding semantic search API with web UI.",
                "stack": "Python · FastAPI · HTML UI",
                "custom_prompt": "Build a document chunking and semantic search FastAPI service with HTML query UI and pytest verification",
            },
            {
                "title": "Thermal & Power Load Estimator",
                "domain": "engineering",
                "summary": "Engineering calculation API and interactive HTML report for system load profiling.",
                "stack": "Python · NumPy · FastAPI",
                "custom_prompt": "Build an engineering thermal and power load estimator with FastAPI REST endpoints and pytest unit tests",
            },
        ]
        suggestions.append(fallback_pool[len(suggestions)])
    return suggestions[:3]


@router.post("/suggest")
async def suggest_projects(
    interests: Optional[str] = Form(None),
    resume: Optional[UploadFile] = File(None),
    user: dict = Depends(get_current_user),
):
    context_parts = []
    source = "interests"

    if resume is not None:
        raw = await resume.read()
        extracted = _extract_resume_text(resume.filename or "resume.txt", raw)
        if extracted.strip():
            context_parts.append(f"Resume ({resume.filename}):\n{extracted}")
            source = "resume"

    if interests and interests.strip():
        context_parts.append(f"Interests: {interests.strip()}")
        source = "resume+interests" if source == "resume" else "interests"

    if not context_parts:
        raise HTTPException(status_code=400, detail="Upload a resume or enter your interests first.")

    suggestions = _call_llm_suggestions("\n\n".join(context_parts))
    return {"source": source, "user": user["email"], "suggestions": suggestions}
