from app.domains.registry import get_domain_pack
from app.llm import call_llm_json, has_api_key
from app.state import NeoState

SYSTEM_PROMPT = """You are N.E.O.'s Planner Agent.
Given a project spec and Domain Pack, output a concise 4-6 step build plan covering required artifacts and domain verification checks.
Return JSON: {"steps": ["step 1", "step 2", ...]}."""


def run_planner(state: NeoState) -> NeoState:
    domain = state.get("domain", "ai_ml")
    pack = get_domain_pack(domain)
    logs = list(state.get("logs", []))

    if has_api_key():
        try:
            data = call_llm_json(
                SYSTEM_PROMPT,
                (
                    f"Domain: {domain} ({pack.description})\n"
                    f"Required Artifacts: {pack.required_artifacts}\n"
                    f"Verification Gate: {pack.default_verify_cmds}\n"
                    f"Goal: {state['spec']['goal']}\n"
                    f"Requirements: {state['spec'].get('requirements', [])}"
                ),
            )
            steps = [str(s) for s in data.get("steps", [])][:6]
            if steps:
                logs.append(f"[planner] LLM created {len(steps)}-step plan for {domain}")
                return {"plan": steps, "logs": logs, "status": "planned"}
        except Exception as exc:
            logs.append(f"[planner] LLM fallback triggered ({exc})")

    plan = [
        f"Initialize {domain} workspace",
        f"Generate domain artifacts: {', '.join(pack.required_artifacts)}",
        f"Run verification gate: {' && '.join(pack.default_verify_cmds)}",
        "Self-heal any execution or assertion errors",
        "Package final deliverable with README and verification_report.json",
    ]
    logs.append(f"[planner] Created {len(plan)}-step execution plan for {domain}")
    return {"plan": plan, "logs": logs, "status": "planned"}
