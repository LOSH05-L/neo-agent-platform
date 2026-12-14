from pathlib import Path
from app.llm import call_llm_json, has_api_key
from app.multimodal import extract_video_prompt_gemini, transcribe_audio_groq
from app.state import NeoState, ProjectSpec

SYSTEM_PROMPT = """You are N.E.O.'s Intake Agent.
Convert the user's raw project request into a concise JSON object with keys:
- title (string, <= 60 chars)
- goal (string, clear 1-2 sentence technical objective)
- requirements (list of 3-5 concrete technical requirements)
Return ONLY valid JSON."""


def run_intake(state: NeoState) -> NeoState:
    prompt = state.get("raw_prompt", "").strip()
    modality = state.get("modality", "text").lower().strip()
    if modality == "audio":
        modality = "voice"
    media_path_str = state.get("media_path", "")
    logs = list(state.get("logs", []))

    if media_path_str:
        media_file = Path(media_path_str)
        if media_file.exists():
            try:
                if modality == "voice":
                    transcript = transcribe_audio_groq(media_file)
                    prompt = f"{prompt} {transcript}".strip() if prompt else transcript
                    logs.append(f"[intake] Transcribed voice ({len(transcript)} chars)")
                elif modality == "video":
                    extracted = extract_video_prompt_gemini(media_file, prompt)
                    prompt = extracted or prompt
                    logs.append(f"[intake] Extracted video brief ({len(prompt)} chars)")
            except Exception as exc:
                logs.append(f"[intake] Media extraction warning ({exc})")

    if not prompt:
        prompt = "Build a Python starter utility with automated tests"

    if has_api_key():
        try:
            data = call_llm_json(SYSTEM_PROMPT, f"User prompt ({modality}): {prompt}")
            spec = ProjectSpec(
                title=str(data.get("title", prompt[:60]))[:60],
                goal=str(data.get("goal", prompt)),
                input_modality=modality,  # type: ignore[arg-type]
                requirements=[str(r) for r in data.get("requirements", [])][:5]
                or ["Modular runnable source", "Automated verification", "Packaged docs"],
            )
            logs.append(f"[intake] LLM parsed spec: {spec.title}")
            return {"raw_prompt": prompt, "modality": modality, "spec": spec.model_dump(), "logs": logs, "status": "intake_complete"}
        except Exception as exc:
            logs.append(f"[intake] LLM fallback triggered ({exc})")

    spec = ProjectSpec(
        title=prompt[:60],
        goal=prompt,
        input_modality=modality,  # type: ignore[arg-type]
        requirements=["Modular runnable source", "Automated verification", "Packaged docs"],
    )
    logs.append(f"[intake] Parsed spec for: {spec.title}")
    return {"raw_prompt": prompt, "modality": modality, "spec": spec.model_dump(), "logs": logs, "status": "intake_complete"}
