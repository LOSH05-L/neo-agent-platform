import asyncio
import json
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel

from app.agents.deployer import LIVE_DEPLOYMENTS, stop_deployment
from app.config import settings
from app.graph import build_neo_graph
from backend.auth import get_current_user, router as auth_router
from backend.deployer import deploy_project, router as deploy_router
from backend.suggester import router as suggest_router

app = FastAPI(title="N.E.O. — No External Operator", version="0.6.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth_router)
app.include_router(suggest_router)
app.include_router(deploy_router)

neo_graph = build_neo_graph()
RUN_STORE: dict[str, dict] = {}
RUN_EVENTS: dict[str, list[dict]] = {}
RUN_LOCK = threading.Lock()
STATIC_INDEX = Path(__file__).parent / "static" / "index.html"


class RunRequest(BaseModel):
    prompt: str
    modality: str = "text"
    domain: str = ""
    domain_hint: str = ""
    github_token: str = ""
    deploy_online: bool = False
    push_github: bool = False
    render_deploy_hook_url: str = ""
    render_api_key: str = ""


class GitHubTokenVerify(BaseModel):
    token: str


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _initial_state(
    run_id: str,
    prompt: str,
    modality: str,
    media_path: str = "",
    domain_hint: str = "",
    github_token: str = "",
) -> dict:
    workspace_path = str(Path(settings.neo_workspace_dir) / run_id / "workspace")
    return {
        "run_id": run_id,
        "raw_prompt": prompt,
        "modality": modality,
        "domain_hint": domain_hint,
        "github_token": github_token,
        "media_path": media_path,
        "workspace_path": workspace_path,
        "retry_count": 0,
        "max_retries": settings.neo_max_retries,
        "heal_history": [],
        "logs": [],
    }


def _record_event(run_id: str, event: dict) -> None:
    with RUN_LOCK:
        RUN_EVENTS.setdefault(run_id, []).append(event)


def _update_store(run_id: str, patch: dict) -> None:
    with RUN_LOCK:
        entry = RUN_STORE.setdefault(run_id, {"run_id": run_id})
        entry.update(patch)


def _run_pipeline_sync(
    run_id: str,
    prompt: str,
    modality: str,
    media_path: str = "",
    domain_hint: str = "",
    github_token: str = "",
    user: dict | None = None,
    deploy_online: bool = False,
    push_github: bool = False,
    render_deploy_hook_url: str = "",
    render_api_key: str = "",
) -> dict:
    init_state = _initial_state(
        run_id,
        prompt,
        modality,
        media_path=media_path,
        domain_hint=domain_hint,
        github_token=github_token,
    )
    _update_store(
        run_id,
        {
            "run_id": run_id,
            "prompt": prompt,
            "modality": modality,
            "domain_hint": domain_hint,
            "status": "running",
            "created_at": _now_iso(),
            "download_url": f"/download/{run_id}",
            "stream_url": f"/runs/{run_id}/stream",
            "logs": [],
            "heal_history": [],
            "files": [],
        },
    )

    last_log_idx = 0
    merged: dict = dict(init_state)

    try:
        for update in neo_graph.stream(init_state, stream_mode="updates"):
            for node_name, node_state in update.items():
                if not isinstance(node_state, dict):
                    continue
                merged.update(node_state)
                logs = merged.get("logs", [])
                new_logs = logs[last_log_idx:]
                last_log_idx = len(logs)

                payload = {
                    "type": "stage",
                    "run_id": run_id,
                    "node": node_name,
                    "status": merged.get("status", node_name),
                    "domain": merged.get("domain"),
                    "spec": merged.get("spec"),
                    "retry_count": merged.get("retry_count", 0),
                    "new_logs": new_logs,
                    "logs": logs,
                    "heal_history": merged.get("heal_history", []),
                    "files": sorted(list((merged.get("files") or {}).keys())),
                    "deployment": merged.get("deployment"),
                }
                _update_store(run_id, payload)
                _record_event(run_id, payload)

        deployment_info = merged.get("deployment")
        if (deploy_online or push_github) and user is not None:
            _update_store(run_id, {"status": "deploying"})
            workspace_dir = str(Path(settings.neo_workspace_dir) / run_id / "workspace")
            dep = deploy_project(
                workspace_dir=workspace_dir,
                run_id=run_id,
                user=user,
                deploy_online=deploy_online,
                push_github=push_github,
                github_token_override=github_token or None,
                render_api_key_override=render_api_key or None,
                render_hook_override=render_deploy_hook_url or None,
            )
            deployment_info = dep
            dep_logs = []
            if dep.get("github", {}).get("repo_url"):
                dep_logs.append(f"[deployer:github] Published repo: {dep['github']['repo_url']}")
            if dep.get("github", {}).get("pages_url"):
                dep_logs.append(f"[deployer:pages] Live UI at {dep['github']['pages_url']}")
            if dep.get("render", {}).get("render_url"):
                dep_logs.append(f"[deployer:render] Render backend: {dep['render']['render_url']}")
            if dep.get("public_url"):
                dep_logs.append(f"[deployer:public] Live at {dep['public_url']}")
            if dep.get("github", {}).get("reason"):
                dep_logs.append(f"[deployer:github] {dep['github']['reason']}")
            if dep.get("render", {}).get("message"):
                dep_logs.append(f"[deployer:render] {dep['render']['message']}")
            if dep_logs:
                merged.setdefault("logs", []).extend(dep_logs)
                _record_event(
                    run_id,
                    {"type": "stage", "run_id": run_id, "node": "deployer", "new_logs": dep_logs, "deployment": dep},
                )

        final_record = {
            "run_id": run_id,
            "prompt": prompt,
            "modality": modality,
            "status": "deployed" if (deploy_online or push_github) else "completed",
            "domain": merged.get("domain"),
            "spec": merged.get("spec"),
            "pack_path": merged.get("pack_path"),
            "deployment": deployment_info,
            "download_url": f"/download/{run_id}",
            "stream_url": f"/runs/{run_id}/stream",
            "retry_count": merged.get("retry_count", 0),
            "heal_history": merged.get("heal_history", []),
            "logs": merged.get("logs", []),
            "files": sorted(list((merged.get("files") or {}).keys())),
            "last_result": merged.get("last_result"),
            "completed_at": _now_iso(),
        }
        _update_store(run_id, final_record)
        _record_event(run_id, {"type": "done", **final_record})
        return final_record
    except Exception as exc:
        err_record = {
            "type": "error",
            "run_id": run_id,
            "status": "failed",
            "error": str(exc),
            "logs": merged.get("logs", []) + [f"[server] Pipeline error: {exc}"],
        }
        _update_store(run_id, err_record)
        _record_event(run_id, err_record)
        return err_record


def _start_background_run(
    prompt: str,
    modality: str,
    media_path: str = "",
    domain_hint: str = "",
    github_token: str = "",
    user: dict | None = None,
    deploy_online: bool = False,
    push_github: bool = False,
    render_deploy_hook_url: str = "",
    render_api_key: str = "",
) -> dict:
    run_id = f"neo_{uuid.uuid4().hex[:8]}"
    _update_store(
        run_id,
        {
            "run_id": run_id,
            "prompt": prompt,
            "modality": modality,
            "domain_hint": domain_hint,
            "status": "queued",
            "created_at": _now_iso(),
            "download_url": f"/download/{run_id}",
            "stream_url": f"/runs/{run_id}/stream",
            "logs": [],
            "heal_history": [],
            "files": [],
        },
    )
    t = threading.Thread(
        target=_run_pipeline_sync,
        args=(
            run_id,
            prompt,
            modality,
            media_path,
            domain_hint,
            github_token,
            user,
            deploy_online,
            push_github,
            render_deploy_hook_url,
            render_api_key,
        ),
        daemon=True,
    )
    t.start()
    return {
        "run_id": run_id,
        "status": "queued",
        "stream_url": f"/runs/{run_id}/stream",
        "download_url": f"/download/{run_id}",
    }


def _load_disk_run(run_id: str) -> dict | None:
    run_dir = Path(settings.neo_workspace_dir) / run_id
    if not run_dir.exists():
        return None
    report_file = run_dir / "verification_report.json"
    workspace = run_dir / "workspace"
    files = (
        sorted(str(p.relative_to(workspace)).replace("\\", "/") for p in workspace.rglob("*") if p.is_file())
        if workspace.exists()
        else []
    )
    data: dict = {
        "run_id": run_id,
        "status": "packaged" if (run_dir / f"{run_id}_pack.zip").exists() else "unknown",
        "download_url": f"/download/{run_id}",
        "stream_url": f"/runs/{run_id}/stream",
        "files": files,
        "deployment": LIVE_DEPLOYMENTS.get(run_id),
    }
    if report_file.exists():
        try:
            report = json.loads(report_file.read_text(encoding="utf-8"))
            data.update(report)
        except Exception:
            pass
    return data


@app.get("/", response_class=HTMLResponse)
def web_portal() -> str:
    if STATIC_INDEX.exists():
        return STATIC_INDEX.read_text(encoding="utf-8")
    return "<h1>N.E.O. API Online</h1><p>Visit <a href='/docs'>/docs</a>.</p>"


@app.get("/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "N.E.O.",
        "version": "0.6.0",
        "sandbox_mode": settings.neo_sandbox_mode,
    }


@app.get("/auth/github/status")
def github_auth_status() -> dict:
    return {
        "oauth_configured": bool(settings.github_client_id and settings.github_client_secret),
    }


@app.post("/auth/github/verify")
def verify_github_token(body: GitHubTokenVerify) -> dict:
    tok = body.token.strip()
    if not tok:
        raise HTTPException(status_code=400, detail="Token is required")
    r = httpx.get(
        "https://api.github.com/user",
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
        timeout=15,
    )
    if r.status_code != 200:
        raise HTTPException(status_code=401, detail="Invalid GitHub token")
    u = r.json()
    return {
        "login": u.get("login"),
        "name": u.get("name") or u.get("login"),
        "avatar_url": u.get("avatar_url"),
        "html_url": u.get("html_url"),
    }


@app.get("/auth/github/login")
def github_oauth_login() -> RedirectResponse:
    if not settings.github_client_id:
        raise HTTPException(status_code=400, detail="GITHUB_CLIENT_ID is not configured in .env")
    qs = urlencode(
        {
            "client_id": settings.github_client_id,
            "redirect_uri": settings.github_oauth_redirect,
            "scope": "repo",
        }
    )
    return RedirectResponse(f"https://github.com/login/oauth/authorize?{qs}")


@app.get("/auth/github/callback")
def github_oauth_callback(code: str = "") -> HTMLResponse:
    if not code or not settings.github_client_id or not settings.github_client_secret:
        return HTMLResponse("<h3>GitHub OAuth not configured or missing code.</h3>", status_code=400)
    resp = httpx.post(
        "https://github.com/login/oauth/access_token",
        headers={"Accept": "application/json"},
        json={
            "client_id": settings.github_client_id,
            "client_secret": settings.github_client_secret,
            "code": code,
        },
        timeout=20,
    )
    token = resp.json().get("access_token", "")
    if not token:
        return HTMLResponse("<h3>Failed to exchange GitHub OAuth code.</h3>", status_code=400)
    return HTMLResponse(
        f"""<script>
        localStorage.setItem('neo_github_token', {json.dumps(token)});
        window.location.href = '/#signin';
        </script>"""
    )


@app.post("/run")
def start_run(
    req: RunRequest,
    x_github_token: str = Header(default=""),
    user: dict = Depends(get_current_user),
) -> dict:
    run_id = f"neo_{uuid.uuid4().hex[:8]}"
    tok = req.github_token or x_github_token or user.get("github_token", "")
    hint = req.domain_hint or req.domain
    return _run_pipeline_sync(
        run_id,
        req.prompt,
        req.modality,
        domain_hint=hint,
        github_token=tok,
        user=user,
        deploy_online=req.deploy_online,
        push_github=req.push_github,
        render_deploy_hook_url=req.render_deploy_hook_url,
        render_api_key=req.render_api_key,
    )


@app.post("/run/async")
def start_run_async(
    req: RunRequest,
    x_github_token: str = Header(default=""),
    user: dict = Depends(get_current_user),
) -> dict:
    tok = req.github_token or x_github_token or user.get("github_token", "")
    hint = req.domain_hint or req.domain
    return _start_background_run(
        req.prompt,
        req.modality,
        domain_hint=hint,
        github_token=tok,
        user=user,
        deploy_online=req.deploy_online,
        push_github=req.push_github,
        render_deploy_hook_url=req.render_deploy_hook_url,
        render_api_key=req.render_api_key,
    )


@app.post("/run/upload")
async def start_upload_run(
    prompt: str = Form(""),
    modality: str = Form("text"),
    domain: str = Form(""),
    domain_hint: str = Form(""),
    github_token: str = Form(""),
    deploy_online: bool = Form(False),
    push_github: bool = Form(False),
    render_deploy_hook_url: str = Form(""),
    render_api_key: str = Form(""),
    x_github_token: str = Header(default=""),
    file: UploadFile | None = File(None),
    user: dict = Depends(get_current_user),
) -> dict:
    media_path = ""
    if file and file.filename:
        uploads_dir = Path(settings.neo_workspace_dir) / "_uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        dest = uploads_dir / f"{uuid.uuid4().hex[:8]}_{Path(file.filename).name}"
        with dest.open("wb") as out:
            shutil.copyfileobj(file.file, out)
        media_path = str(dest)
    run_id = f"neo_{uuid.uuid4().hex[:8]}"
    tok = github_token or x_github_token or user.get("github_token", "")
    return _run_pipeline_sync(
        run_id,
        prompt,
        modality,
        media_path=media_path,
        domain_hint=domain_hint or domain,
        github_token=tok,
        user=user,
        deploy_online=deploy_online,
        push_github=push_github,
        render_deploy_hook_url=render_deploy_hook_url,
        render_api_key=render_api_key,
    )


@app.post("/run/upload/async")
async def start_upload_run_async(
    prompt: str = Form(""),
    modality: str = Form("text"),
    domain: str = Form(""),
    domain_hint: str = Form(""),
    github_token: str = Form(""),
    deploy_online: bool = Form(False),
    push_github: bool = Form(False),
    render_deploy_hook_url: str = Form(""),
    render_api_key: str = Form(""),
    x_github_token: str = Header(default=""),
    file: UploadFile | None = File(None),
    user: dict = Depends(get_current_user),
) -> dict:
    media_path = ""
    if file and file.filename:
        uploads_dir = Path(settings.neo_workspace_dir) / "_uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        dest = uploads_dir / f"{uuid.uuid4().hex[:8]}_{Path(file.filename).name}"
        with dest.open("wb") as out:
            shutil.copyfileobj(file.file, out)
        media_path = str(dest)
    tok = github_token or x_github_token or user.get("github_token", "")
    return _start_background_run(
        prompt,
        modality,
        media_path=media_path,
        domain_hint=domain_hint or domain,
        github_token=tok,
        user=user,
        deploy_online=deploy_online,
        push_github=push_github,
        render_deploy_hook_url=render_deploy_hook_url,
        render_api_key=render_api_key,
    )


@app.get("/runs")
def list_runs(user: dict = Depends(get_current_user)) -> dict:
    runs_by_id: dict[str, dict] = {}
    root = Path(settings.neo_workspace_dir)
    if root.exists():
        for d in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if d.is_dir() and d.name.startswith("neo_"):
                disk_run = _load_disk_run(d.name)
                if disk_run:
                    runs_by_id[d.name] = disk_run
    with RUN_LOCK:
        for rid, rec in RUN_STORE.items():
            runs_by_id[rid] = rec
    return {"runs": list(runs_by_id.values())}


@app.get("/runs/{run_id}")
def get_run(run_id: str, user: dict = Depends(get_current_user)) -> dict:
    with RUN_LOCK:
        if run_id in RUN_STORE:
            return RUN_STORE[run_id]
    disk = _load_disk_run(run_id)
    if disk:
        return disk
    raise HTTPException(status_code=404, detail="Run not found")


@app.get("/runs/{run_id}/stream")
async def stream_run(run_id: str, user: dict = Depends(get_current_user)) -> StreamingResponse:
    with RUN_LOCK:
        known = run_id in RUN_STORE or run_id in RUN_EVENTS
    if not known and not (Path(settings.neo_workspace_dir) / run_id).exists():
        raise HTTPException(status_code=404, detail="Run not found")

    async def event_gen():
        idx = 0
        while True:
            with RUN_LOCK:
                events = list(RUN_EVENTS.get(run_id, []))
                rec = RUN_STORE.get(run_id)

            while idx < len(events):
                ev = events[idx]
                idx += 1
                yield f"data: {json.dumps(ev)}\n\n"
                if ev.get("type") in ("done", "error"):
                    return

            # Wait strictly for explicit 'done' or 'error' event

            await asyncio.sleep(0.25)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/runs/{run_id}/files")
def list_run_files(run_id: str, user: dict = Depends(get_current_user)) -> dict:
    workspace = Path(settings.neo_workspace_dir) / run_id / "workspace"
    if not workspace.exists():
        raise HTTPException(status_code=404, detail="Workspace not found")
    files = sorted(str(p.relative_to(workspace)).replace("\\", "/") for p in workspace.rglob("*") if p.is_file())
    return {"run_id": run_id, "files": files}


@app.get("/runs/{run_id}/files/{file_path:path}", response_class=PlainTextResponse)
def read_run_file(run_id: str, file_path: str, user: dict = Depends(get_current_user)) -> str:
    workspace = (Path(settings.neo_workspace_dir) / run_id / "workspace").resolve()
    target = (workspace / file_path).resolve()
    if not str(target).startswith(str(workspace)) or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return target.read_text(encoding="utf-8", errors="replace")


@app.get("/deployments")
def list_deployments(user: dict = Depends(get_current_user)) -> dict:
    return {"deployments": list(LIVE_DEPLOYMENTS.values())}


@app.post("/runs/{run_id}/stop")
def trigger_stop(run_id: str, user: dict = Depends(get_current_user)) -> dict:
    return stop_deployment(run_id)


@app.get("/download/{run_id}")
def download_pack(run_id: str, user: dict = Depends(get_current_user)) -> FileResponse:
    pack = Path(settings.neo_workspace_dir) / run_id / f"{run_id}_pack.zip"
    if not pack.exists():
        raise HTTPException(status_code=404, detail="Project pack not found")
    return FileResponse(path=pack, filename=f"{run_id}_pack.zip", media_type="application/zip")