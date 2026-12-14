import json
from pathlib import Path
import zipfile
from app.state import NeoState


def run_packager(state: NeoState) -> NeoState:
    workspace = Path(state["workspace_path"])
    report = {
        "run_id": state["run_id"],
        "domain": state.get("domain"),
        "spec": state.get("spec"),
        "retries_used": state.get("retry_count", 0),
        "heal_history": state.get("heal_history", []),
        "last_result": state.get("last_result", {}),
    }
    report_path = workspace / "verification_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    zip_path = workspace.parent / f"{state['run_id']}_pack.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_path in workspace.rglob("*"):
            if file_path.is_file():
                zf.write(file_path, arcname=file_path.relative_to(workspace))

    logs = list(state.get("logs", []))
    logs.append(f"[packager] Built Project Pack: {zip_path}")
    return {"pack_path": str(zip_path), "logs": logs, "status": "completed"}
