from langgraph.graph import END, StateGraph
from app.agents.builder import run_builder
from app.agents.critic import run_critic
from app.agents.deployer import run_deployer
from app.agents.intake import run_intake
from app.agents.packager import run_packager
from app.agents.planner import run_planner
from app.agents.router import run_router
from app.sandbox.docker_runner import run_verification
from app.state import NeoState


def route_after_verify(state: NeoState) -> str:
    last_res = state.get("last_result", {})
    if last_res.get("passed"):
        return "packager"
    if state.get("retry_count", 0) < state.get("max_retries", 3):
        return "critic"
    return "packager"


def build_neo_graph():
    graph = StateGraph(NeoState)
    graph.add_node("intake", run_intake)
    graph.add_node("router", run_router)
    graph.add_node("planner", run_planner)
    graph.add_node("builder", run_builder)
    graph.add_node("verify", run_verification)
    graph.add_node("critic", run_critic)
    graph.add_node("packager", run_packager)
    graph.add_node("deployer", run_deployer)

    graph.set_entry_point("intake")
    graph.add_edge("intake", "router")
    graph.add_edge("router", "planner")
    graph.add_edge("planner", "builder")
    graph.add_edge("builder", "verify")
    graph.add_conditional_edges(
        "verify",
        route_after_verify,
        {"critic": "critic", "packager": "packager"},
    )
    graph.add_edge("critic", "verify")
    graph.add_edge("packager", "deployer")
    graph.add_edge("deployer", END)
    return graph.compile()
