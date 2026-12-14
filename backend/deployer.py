import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.auth import get_current_user

router = APIRouter(tags=["deploy"])


def has_html_ui(workspace_dir: str) -> bool:
    root = Path(workspace_dir)
    return (root / "index.html").is_file() or any(p.is_file() for p in root.rglob("*.html"))


def _ensure_root_index_html(workspace_dir: str) -> None:
    root = Path(workspace_dir)
    root_index = root / "index.html"
    if root_index.exists():
        return
    candidates = [p for p in root.rglob("*.html") if p.is_file() and p.name != "_neo_preview.html"]
    if candidates:
        preferred = next((p for p in candidates if p.name.lower() == "index.html"), candidates[0])
        shutil.copy2(preferred, root_index)
        return
    preview = root / "_neo_preview.html"
    if preview.is_file():
        shutil.copy2(preview, root_index)


def _prepare_fullstack_links(workspace_dir: str, repo_name: str) -> None:
    root = Path(workspace_dir)
    render_url = f"https://{repo_name.lower().replace('_', '-')}.onrender.com"

    idx = root / "index.html"
    if idx.is_file():
        html_txt = idx.read_text(encoding="utf-8", errors="ignore")
        html_txt = html_txt.replace("__NEO_RENDER_URL__", render_url)
        html_txt = html_txt.replace("http://127.0.0.1:8000", render_url)
        html_txt = html_txt.replace("http://localhost:8000", render_url)
        idx.write_text(html_txt, encoding="utf-8")

    for mod in ("main.py", "app.py"):
        pyf = root / mod
        if pyf.is_file():
            txt = pyf.read_text(encoding="utf-8", errors="ignore")
            if "FastAPI(" in txt and "CORSMiddleware" not in txt:
                txt = "from fastapi.middleware.cors import CORSMiddleware\n" + txt
                txt = re.sub(
                    r"(app\s*=\s*FastAPI\([^)]*\))",
                    r'\1\napp.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])',
                    txt,
                    count=1,
                )
                pyf.write_text(txt, encoding="utf-8")


def _render_commands(workspace_dir: str) -> tuple[str, str]:
    root = Path(workspace_dir)
    req_file = root / "requirements.txt"
    req_text = req_file.read_text(encoding="utf-8", errors="ignore").lower() if req_file.is_file() else ""

    if "torch" in req_text:
        build_cmd = "pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple -r requirements.txt"
    elif req_file.is_file():
        build_cmd = "pip install --no-cache-dir -r requirements.txt"
    else:
        build_cmd = "echo No requirements.txt"

    for mod in ("main", "app"):
        py_file = root / f"{mod}.py"
        if py_file.is_file():
            txt = py_file.read_text(encoding="utf-8", errors="ignore")
            if "FastAPI" in txt or "ASGI" in txt or re.search(r"^app\s*=", txt, re.M):
                return build_cmd, f"uvicorn {mod}:app --host 0.0.0.0 --port $PORT"

    return build_cmd, "python -m http.server $PORT"


def _ensure_render_files(workspace_dir: str, project_name: str) -> None:
    root = Path(workspace_dir)
    build_cmd, start_cmd = _render_commands(workspace_dir)
    render_yaml = root / "render.yaml"
    render_yaml.write_text(
        f"""services:
  - type: web
    name: {project_name}
    runtime: python
    buildCommand: {build_cmd}
    startCommand: {start_cmd}
""",
        encoding="utf-8",
    )


def _github_api(url: str, token: str, method: str = "GET", payload: Optional[dict] = None) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "NEO-Deployer",
        "Content-Type": "application/json",
    }
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode()
        return json.loads(raw) if raw else {}


def _render_api(url: str, api_key: str, method: str = "GET", payload: Optional[dict] = None) -> dict:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "NEO-Deployer",
    }
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read().decode()
        return json.loads(raw) if raw else {}


def deploy_to_user_github(
    workspace_dir: str,
    repo_name: str,
    github_token: str,
    enable_pages: bool = False,
) -> Dict[str, str]:
    if not github_token:
        return {"status": "skipped", "reason": "No user GitHub token connected."}

    user_info = _github_api("https://api.github.com/user", github_token)
    owner = user_info["login"]

    try:
        repo = _github_api(
            "https://api.github.com/user/repos",
            github_token,
            method="POST",
            payload={"name": repo_name, "private": False, "auto_init": False},
        )
    except Exception:
        repo = _github_api(f"https://api.github.com/repos/{owner}/{repo_name}", github_token)

    remote_url = f"https://x-access-token:{github_token}@github.com/{owner}/{repo_name}.git"
    subprocess.run(["git", "init"], cwd=workspace_dir, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=workspace_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=NEO Bot", "-c", "user.email=neo@local", "commit", "-m", "Initial N.E.O. verified build"],
        cwd=workspace_dir,
        check=False,
        capture_output=True,
    )
    subprocess.run(["git", "branch", "-M", "main"], cwd=workspace_dir, check=True, capture_output=True)
    subprocess.run(["git", "remote", "remove", "origin"], cwd=workspace_dir, check=False, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=workspace_dir, check=True, capture_output=True)
    subprocess.run(["git", "push", "-u", "origin", "main", "--force"], cwd=workspace_dir, check=True, capture_output=True)

    result = {"status": "published", "repo_url": repo["html_url"]}
    if enable_pages:
        try:
            _github_api(
                f"https://api.github.com/repos/{owner}/{repo_name}/pages",
                github_token,
                method="POST",
                payload={"source": {"branch": "main", "path": "/"}},
            )
            result["pages_status"] = "enabled"
        except Exception as exc:
            result["pages_status"] = f"warning: {exc}"
        result["pages_url"] = f"https://{owner}.github.io/{repo_name}/"
    return result


def deploy_to_render(
    workspace_dir: str,
    project_name: str,
    repo_url: Optional[str] = None,
    api_key_override: Optional[str] = None,
    hook_override: Optional[str] = None,
) -> Dict[str, str]:
    _ensure_render_files(workspace_dir, project_name)
    build_cmd, start_cmd = _render_commands(workspace_dir)

    api_key = (api_key_override or os.getenv("RENDER_API_KEY", "")).strip()
    if api_key and repo_url:
        try:
            owners = _render_api("https://api.render.com/v1/owners?limit=1", api_key)
            owner_id = owners[0]["owner"]["id"] if isinstance(owners, list) and owners else ""
            if owner_id:
                payload = {
                    "type": "web_service",
                    "name": project_name.lower().replace("_", "-"),
                    "ownerId": owner_id,
                    "repo": repo_url,
                    "branch": "main",
                    "autoDeployTrigger": "commit",
                    "serviceDetails": {
                        "runtime": "python",
                        "plan": "free",
                        "envSpecificDetails": {
                            "buildCommand": build_cmd,
                            "startCommand": start_cmd,
                        },
                    },
                }
                created = _render_api("https://api.render.com/v1/services", api_key, method="POST", payload=payload)
                svc = created.get("service", created)
                return {
                    "status": "created",
                    "service_id": svc.get("id", ""),
                    "render_url": svc.get("serviceDetails", {}).get("url") or "https://dashboard.render.com",
                }
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="ignore")
            return {"status": "error", "message": f"Render create failed ({exc.code}): {err_body}"}
        except Exception as exc:
            return {"status": "error", "message": f"Render create failed: {exc}"}

    hook_url = (hook_override or os.getenv("RENDER_DEPLOY_HOOK_URL", "")).strip()
    render_public_url = os.getenv("RENDER_PUBLIC_URL", "").strip()
    if hook_url:
        req = urllib.request.Request(hook_url, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return {
                "status": "triggered",
                "http_status": str(resp.status),
                "render_url": render_public_url or "https://dashboard.render.com",
            }

    return {
        "status": "blueprint_ready",
        "message": "render.yaml generated; provide RENDER_API_KEY or RENDER_DEPLOY_HOOK_URL to deploy online.",
    }


def start_cloudflared_public_tunnel(local_port: int) -> Optional[str]:
    exe = shutil.which("cloudflared")
    if not exe:
        return None
    proc = subprocess.Popen(
        [exe, "tunnel", "--url", f"http://127.0.0.1:{local_port}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.time() + 15
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        if "trycloudflare.com" in line:
            for tok in line.split():
                if tok.startswith("https://") and "trycloudflare.com" in tok:
                    return tok.strip()
    return None


def deploy_project(
    workspace_dir: str,
    run_id: str,
    user: dict,
    deploy_online: bool = True,
    push_github: bool = True,
    github_token_override: Optional[str] = None,
    render_api_key_override: Optional[str] = None,
    render_hook_override: Optional[str] = None,
    local_port: Optional[int] = None,
) -> Dict[str, object]:
    repo_name = f"neo-project-{run_id}"
    _ensure_root_index_html(workspace_dir)
    _prepare_fullstack_links(workspace_dir, repo_name)
    ui_present = has_html_ui(workspace_dir)
    gh_token = (github_token_override or user.get("github_token") or os.getenv("GITHUB_TOKEN", "")).strip()
    summary: Dict[str, object] = {"has_html_ui": ui_present, "deploy_online": deploy_online, "push_github": push_github}

    repo_url = None
    if push_github or (deploy_online and (render_api_key_override or os.getenv("RENDER_API_KEY"))):
        gh_res = deploy_to_user_github(
            workspace_dir,
            repo_name,
            gh_token,
            enable_pages=ui_present,
        )
        summary["github"] = gh_res
        repo_url = gh_res.get("repo_url")

    if deploy_online:
        summary["render"] = deploy_to_render(
            workspace_dir,
            repo_name,
            repo_url=repo_url,
            api_key_override=render_api_key_override,
            hook_override=render_hook_override,
        )
        if local_port:
            public_url = start_cloudflared_public_tunnel(local_port)
            if public_url:
                summary["public_url"] = public_url

    return summary


class PostDeployRequest(BaseModel):
    deploy_online: bool = True
    push_github: bool = True
    github_token: Optional[str] = None
    render_api_key: Optional[str] = None
    render_deploy_hook_url: Optional[str] = None


@router.post("/runs/{run_id}/deploy")
def deploy_existing_run(
    run_id: str,
    body: PostDeployRequest,
    user: dict = Depends(get_current_user),
):
    run_dir = Path("runs") / run_id
    workspace = run_dir / "workspace"
    if not workspace.exists():
        pack_zip = run_dir / f"{run_id}_pack.zip"
        if not pack_zip.exists():
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' workspace or zip not found.")
        workspace.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(pack_zip, "r") as zf:
            zf.extractall(workspace)

    return deploy_project(
        workspace_dir=str(workspace),
        run_id=run_id,
        user=user,
        deploy_online=body.deploy_online,
        push_github=body.push_github,
        github_token_override=body.github_token,
        render_api_key_override=body.render_api_key,
        render_hook_override=body.render_deploy_hook_url,
    )
