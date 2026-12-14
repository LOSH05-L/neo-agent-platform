from app.domains.registry import DOMAIN_REGISTRY
from app.llm import call_llm_json, has_api_key
from app.state import DomainType, NeoState

KEYWORDS: dict[DomainType, tuple[str, ...]] = {
    "engineering": ("iot", "arduino", "esp32", "hardware", "pcb", "sensor", "construction", "civil", "cad", "boq", "bom"),
    "web_dev": ("website", "web app", "react", "fastapi", "flask", "api", "dashboard", "cli", "tracker", "app"),
    "ai_ml": ("ml", "machine learning", "deep learning", "model", "chatbot", "dataset", "nlp", "predict", "neural"),
}

SYSTEM_PROMPT = """You are N.E.O.'s Domain Router.
Classify the project into EXACTLY ONE domain:
- "ai_ml": Machine learning, deep learning, NLP, chatbots, data science, predictive models.
- "web_dev": Websites, web apps, REST APIs, dashboards, CLI tools, general software utilities.
- "engineering": Physical hardware, IoT/Arduino/ESP32, PCB/circuits, construction, civil engineering, CAD, BOM/BOQ.
Return JSON: {"domain": "<ai_ml|web_dev|engineering>", "reason": "<short reason>"}."""


def run_router(state: NeoState) -> NeoState:
    logs = list(state.get("logs", []))
    selected: DomainType = "web_dev"

    if has_api_key():
        try:
            data = call_llm_json(SYSTEM_PROMPT, f"Goal: {state['spec']['goal']}")
            candidate = data.get("domain", "web_dev")
            if candidate in DOMAIN_REGISTRY:
                selected = candidate  # type: ignore[assignment]
                logs.append(f"[router] LLM routed to {selected} ({data.get('reason', '')})")
        except Exception as exc:
            logs.append(f"[router] LLM fallback triggered ({exc})")
    else:
        prompt_lower = state["raw_prompt"].lower()
        for domain, words in KEYWORDS.items():
            if any(w in prompt_lower for w in words):
                selected = domain
                break
        logs.append(f"[router] Routed to domain pack: {selected}")

    pack = DOMAIN_REGISTRY[selected]
    spec = dict(state["spec"])
    spec["domain"] = selected
    spec["verification_commands"] = pack.default_verify_cmds
    return {"domain": selected, "spec": spec, "logs": logs, "status": "routed"}
