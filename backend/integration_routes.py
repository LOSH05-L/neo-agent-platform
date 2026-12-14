# Example FastAPI wiring snippet for your existing main.py
# Copy backend/auth.py, backend/suggester.py, and backend/deployer.py into your project.

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.auth import get_current_user, router as auth_router
from backend.deployer import deploy_project
from backend.suggester import router as suggest_router

app = FastAPI(title="N.E.O. Platform")

app.include_router(auth_router)
app.include_router(suggest_router)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/", include_in_schema=False)
async def serve_ui():
    return FileResponse("static/index.html")


# Protect your existing generation & download endpoints:
# @app.post("/run/async")
# async def run_async(payload: dict, user: dict = Depends(get_current_user)):
#     ...
#
# @app.post("/run/upload/async")
# async def run_upload_async(..., user: dict = Depends(get_current_user)):
#     ...
#
# @app.get("/download/{run_id}")
# async def download_pack(run_id: str, user: dict = Depends(get_current_user)):
#     ...
#
# After packager finishes, call:
# deploy_info = deploy_project(workspace_dir=..., run_id=run_id, user=user, local_port=8100)
# And emit SSE log lines:
# if deploy_info.get("public_url"):
#     emit(f"[deployer:public] Live at {deploy_info['public_url']}")
# if deploy_info.get("github", {}).get("repo_url"):
#     emit(f"[deployer:github] Published repo: {deploy_info['github']['repo_url']}")
# if deploy_info.get("github", {}).get("pages_url"):
#     emit(f"[deployer:pages] Live UI at {deploy_info['github']['pages_url']}")
# if deploy_info.get("render", {}).get("render_url"):
#     emit(f"[deployer:render] Render backend: {deploy_info['render']['render_url']}")
