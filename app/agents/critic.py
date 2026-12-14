from pathlib import Path
from app.domains.registry import get_domain_pack
from app.llm import call_llm_json, has_api_key
from app.state import HealAttempt, NeoState

SYSTEM_PROMPT = """You are N.E.O.'s Self-Heal Critic Agent.
You are given the failing stdout/stderr traceback, the domain verification commands, and the current workspace files.
Diagnose the root cause and return patched file contents so all verification commands exit with code 0.
Return JSON: {"diagnosis": "<short root cause>", "files": {"<filename>": "<full patched content>"}}."""


def _format_workspace_files(files: dict[str, str], max_chars: int = 12000) -> str:
    chunks: list[str] = []
    used = 0
    for name, content in files.items():
        if not name.endswith((".py", ".csv", ".txt", ".json")):
            continue
        snippet = content[:3000]
        block = f"=== {name} ===\n{snippet}\n"
        if used + len(block) > max_chars:
            break
        chunks.append(block)
        used += len(block)
    return "\n".join(chunks)


def run_critic(state: NeoState) -> NeoState:
    retry_count = state.get("retry_count", 0) + 1
    domain = state.get("domain", "ai_ml")
    pack = get_domain_pack(domain)
    last_res = state.get("last_result", {})
    err = last_res.get("stderr", "") or last_res.get("stdout", "") or "Unknown execution error"
    workspace = Path(state["workspace_path"])
    files = dict(state.get("files", {}))
    logs = list(state.get("logs", []))
    patch_summary = "Applied deterministic fallback patch"

    if has_api_key():
        try:
            files_context = _format_workspace_files(files)
            data = call_llm_json(
                SYSTEM_PROMPT,
                (
                    f"DOMAIN: {domain}\n"
                    f"VERIFY COMMANDS: {pack.default_verify_cmds}\n"
                    f"STDERR/OUTPUT:\n{err}\n\n"
                    f"WORKSPACE FILES:\n{files_context}"
                ),
            )
            patched = data.get("files", {})
            if isinstance(patched, dict) and patched:
                for rel_path, content in patched.items():
                    target = workspace / str(rel_path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(str(content), encoding="utf-8")
                    files[str(rel_path)] = str(content)
                patch_summary = str(data.get("diagnosis", "LLM patched failing code"))
                logs.append(f"[critic] LLM Retry {retry_count}/{state.get('max_retries', 3)}: {patch_summary}")
        except Exception as exc:
            logs.append(f"[critic] LLM fallback triggered ({exc})")

    if patch_summary == "Applied deterministic fallback patch":
        main_file = workspace / "main.py"
        if main_file.exists():
            content = main_file.read_text(encoding="utf-8")
            if "SELF_HEALED" not in content:
                main_file.write_text(content + "\n# SELF_HEALED\n", encoding="utf-8")
        logs.append(f"[critic] Retry {retry_count}/{state.get('max_retries', 3)}: fallback patch")

    attempt = HealAttempt(
        attempt=retry_count,
        error_summary=err[:300],
        patch_summary=patch_summary[:300],
        succeeded=False,
    ).model_dump()

    history = list(state.get("heal_history", []))
    history.append(attempt)
    return {
        "files": files,
        "retry_count": retry_count,
        "heal_history": history,
        "logs": logs,
        "status": "healed",
    }
