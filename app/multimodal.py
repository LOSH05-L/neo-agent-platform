import base64
import mimetypes
from pathlib import Path
import httpx
from app.config import settings


def transcribe_audio_groq(file_path: Path) -> str:
    if not settings.groq_api_key or "your_" in settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY is required for voice transcription.")
    mime_type = mimetypes.guess_type(file_path.name)[0] or "audio/mpeg"
    with file_path.open("rb") as f:
        resp = httpx.post(
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
            data={"model": "whisper-large-v3-turbo"},
            files={"file": (file_path.name, f, mime_type)},
            timeout=90,
        )
    resp.raise_for_status()
    return resp.json().get("text", "").strip()


def extract_video_prompt_gemini(file_path: Path, extra_text: str = "") -> str:
    if not settings.gemini_api_key or "your_" in settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is required for video intake.")
    size_mb = file_path.stat().st_size / (1024 * 1024)
    if size_mb > 18:
        raise RuntimeError(f"Video is {size_mb:.1f} MB; keep Phase 2 uploads under 18 MB.")

    mime_type = mimetypes.guess_type(file_path.name)[0] or "video/mp4"
    b64_data = base64.b64encode(file_path.read_bytes()).decode("ascii")
    prompt = (
        "Watch and listen to this project request video. "
        "Summarize the exact software, AI/ML, or engineering project the user wants built, "
        "including all features, tech preferences, and constraints."
    )
    if extra_text.strip():
        prompt += f" Additional user note: {extra_text.strip()}"

    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": mime_type, "data": b64_data}},
                ],
            }
        ],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 1024},
    }
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
    resp = httpx.post(
        url,
        headers={"x-goog-api-key": settings.gemini_api_key},
        json=payload,
        timeout=120,
    )
    resp.raise_for_status()
    parts = resp.json()["candidates"][0]["content"]["parts"]
    text_parts = [p["text"] for p in parts if "text" in p and not p.get("thought")]
    return "\n".join(text_parts).strip()
