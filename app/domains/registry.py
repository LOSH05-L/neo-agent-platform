from dataclasses import dataclass, field


@dataclass(frozen=True)
class DomainPack:
    name: str
    description: str
    default_verify_cmds: list[str] = field(default_factory=list)
    required_artifacts: list[str] = field(default_factory=list)
    builder_instructions: str = ""


DOMAIN_REGISTRY: dict[str, DomainPack] = {
    "ai_ml": DomainPack(
        name="ai_ml",
        description="ML/DL pipelines, dataset preprocessing, model training, evaluation, and serving.",
        default_verify_cmds=[
            "python -m compileall -q .",
            "python main.py",
        ],
        required_artifacts=["main.py", "test_pipeline.py", "requirements.txt", "README.md"],
        builder_instructions=(
            "Build an end-to-end AI/ML project:\n"
            "- main.py: Load or synthesize a realistic dataset (e.g. sklearn.datasets or numpy), "
            "split train/test, train a model, print evaluation metrics (accuracy/RMSE/F1), and run a sample prediction.\n"
            "- test_pipeline.py: Write pytest unit tests verifying data shape, model training, and prediction output.\n"
            "- Do NOT download large external datasets or require internet/API keys during verification."
        ),
    ),
    "web_dev": DomainPack(
        name="web_dev",
        description="Full-stack web applications, REST APIs, dashboards, and automated endpoint checks.",
        default_verify_cmds=[
            "python -m compileall -q .",
            "python main.py",
        ],
        required_artifacts=["main.py", "app.py", "test_app.py", "requirements.txt", "README.md"],
        builder_instructions=(
            "Build a complete Web/API project:\n"
            "- app.py: Define the FastAPI (or HTTP) application, routes, and schemas.\n"
            "- test_app.py: Write pytest tests using fastapi.testclient.TestClient covering all endpoints and edge cases.\n"
            "- main.py: Run pytest programmatically (pytest.main(['-q'])) or TestClient smoke checks and exit with code 0. "
            "NEVER start a blocking uvicorn.run() server in main.py during verification."
        ),
    ),
    "engineering": DomainPack(
        name="engineering",
        description="Hardware/IoT firmware, CAD/simulation scripts, BOM/BOQ estimators, and specification assertions.",
        default_verify_cmds=[
            "python -m compileall -q .",
            "python main.py",
            "python verify_specs.py",
        ],
        required_artifacts=["main.py", "verify_specs.py", "bom_boq.csv", "requirements.txt", "README.md"],
        builder_instructions=(
            "Build a verified digital Engineering project:\n"
            "- main.py: Compute engineering parameters, simulation outputs, or firmware/control logic and print a clear report.\n"
            "- bom_boq.csv: Generate a structured Bill of Materials / Bill of Quantities CSV with header "
            "item,category,quantity,unit,unit_cost,total_cost and realistic rows.\n"
            "- verify_specs.py: Assert that all engineering tolerances/constraints pass and verify bom_boq.csv has valid positive costs, exiting with code 0."
        ),
    ),
}


def get_domain_pack(domain: str) -> DomainPack:
    return DOMAIN_REGISTRY.get(domain, DOMAIN_REGISTRY["ai_ml"])
