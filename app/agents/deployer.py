import base64
import html
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import docker
import httpx
from docker.errors import DockerException

from app.config import settings
from app.state import NeoState

LIVE_DEPLOYMENTS: dict[str, dict[str, Any]] = {}
_PROCESSES: dict[str, list[subprocess.Popen]] = {}


def _find_free_port(start: int = 8100, end: int = 8199) -> int:
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _find_cloudflared() -> str | None:
    exe = shutil.which("cloudflared")
    if exe:
        return exe
    candidates = [
        Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
        Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def _detect_serve_mode(workspace: Path) -> tuple[str, list[str], str]:
    app_py = workspace / "app.py"
    if app_py.exists():
        text = app_py.read_text(encoding="utf-8", errors="ignore")
        if "FastAPI" in text or "uvicorn" in text:
            return (
                "fastapi",
                ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"],
                "/docs",
            )
    if (workspace / "index.html").exists():
        return ("static", ["python", "-m", "http.server", "8000"], "/")
    if (workspace / "static" / "index.html").exists():
        return ("static", ["python", "-m", "http.server", "8000", "--directory", "static"], "/")
    return ("preview", ["python", "-m", "http.server", "8000"], "/_neo_preview.html")


def _write_preview_page(workspace: Path, state: NeoState) -> None:
    spec = state.get("spec") or {}
    title = html.escape(str(spec.get("title", state.get("run_id", "N.E.O. Project"))))
    goal = html.escape(str(spec.get("goal", "")))
    domain = html.escape(str(state.get("domain", "ai_ml")))
    last_res = state.get("last_result") or {}
    stdout = html.escape(str(last_res.get("stdout", ""))[:4000])
    files_list = "".join(
        f"<li><code>{html.escape(p.name)}</code></li>"
        for p in sorted(workspace.iterdir())
        if p.is_file() and p.name != "_neo_preview.html"
    )
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title} — N.E.O. Live Preview</title>
  <style>
    body {{ font-family: Inter, system-ui, sans-serif; background: #070b14; color: #e2e8f0; margin: 0; padding: 2.5rem; }}
    .wrap {{ max-width: 860px; margin: 0 auto; }}
    .badge {{ display: inline-block; padding: .25rem .7rem; border-radius: 999px; background: #1d4ed8; color: #fff; font-size: .78rem; font-weight: 600; }}
    h1 {{ margin: .6rem 0 .25rem; }}
    p {{ color: #94a3b8; }}
    .card {{ background: #111827; border: 1px solid #1f2937; border-radius: 14px; padding: 1.25rem; margin-top: 1.2rem; }}
    pre {{ background: #030712; border: 1px solid #1e293b; border-radius: 10px; padding: 1rem; overflow-x: auto; font-size: .85rem; }}
    ul {{ columns: 2; padding-left: 1.2rem; }}
  </style>
</head>
<body>
  <div class="wrap">
    <span class="badge">N.E.O. LIVE DEPLOYMENT · {domain}</span>
    <h1>{title}</h1>
    <p>{goal}</p>
    <div class="card">
      <h3>Verified Sandbox Output</h3>
      <pre>{stdout or "Verification passed (exit_code=0)."}</pre>
    </div>
    <div class="card">
      <h3>Packaged Workspace Files</h3>
      <ul>{files_list}</ul>
    </div>
  </div>
</body>
</html>
"""
    (workspace / "_neo_preview.html").write_text(page, encoding="utf-8")


def _ensure_render_yaml(workspace: Path, run_id: str, mode: str) -> None:
    if mode == "fastapi" and not (workspace / "render.yaml").exists():
        render_yaml = (
            "services:\n"
            "  - type: web\n"
            f"    name: neo-{run_id}\n"
            "    runtime: python\n"
            "    buildCommand: pip install -r requirements.txt\n"
            "    startCommand: uvicorn app:app --host 0.0.0.0 --port $PORT\n"
        )
        (workspace / "render.yaml").write_text(render_yaml, encoding="utf-8")


def _wait_for_http(url: str, timeout_sec: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=1.5, follow_redirects=True)
            if r.status_code < 500:
                return True
        except Exception:
            pass
        time.sleep(0.35)
    return False


def _start_cloudflared_tunnel(local_url: str, run_id: str) -> str:
    exe = _find_cloudflared()
    if not exe or not settings.neo_public_tunnel:
        return ""
    proc = subprocess.Popen(
        [exe, "tunnel", "--url", local_url, "--no-autoupdate"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    _PROCESSES.setdefault(run_id, []).append(proc)
    deadline = time.monotonic() + 14.0
    url_re = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
    while time.monotonic() < deadline and proc.stdout:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            time.sleep(0.2)
            continue
        m = url_re.search(line)
        if m:
            return m.group(0)
    return ""


def _resolve_github_token(user_token: str) -> str:
    tok = (user_token or "").strip()
    if tok and "your_" not in tok:
        return tok
    if settings.neo_allow_host_github_fallback:
        host_tok = settings.github_token.strip()
        if host_tok and "your_" not in host_tok:
            return host_tok
    return ""


def _publish_to_github(run_id: str, workspace: Path, title: str, token: str) -> dict[str, str]:
    if not token:
        return {}
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    repo_name = f"neo-project-{run_id}"
    resp = httpx.post(
        "https://api.github.com/user/repos",
        headers=headers,
        json={
            "name": repo_name,
            "description": f"{title} — Generated autonomously by N.E.O.",
            "private": False,
            "auto_init": False,
        },
        timeout=30,
    )
    if resp.status_code not in (200, 201):
        return {"github_error": f"GitHub repo creation failed ({resp.status_code}): {resp.text[:200]}"}
    repo_data = resp.json()
    full_name = repo_data["full_name"]
    html_url = repo_data["html_url"]

    for file_path in sorted(workspace.rglob("*")):
        if not file_path.is_file() or "__pycache__" in file_path.parts or file_path.name == "_neo_preview.html":
            continue
        rel = str(file_path.relative_to(workspace)).replace("\\", "/")
        b64 = base64.b64encode(file_path.read_bytes()).decode("ascii")
        httpx.put(
            f"https://api.github.com/repos/{full_name}/contents/{rel}",
            headers=headers,
            json={"message": f"Add {rel} via N.E.O.", "content": b64},
            timeout=30,
        )

    out = {
        "github_repo_url": html_url,
        "render_deploy_url": f"https://render.com/deploy?repo={html_url}",
    }
    if (workspace / "index.html").exists():
        pages_resp = httpx.post(
            f"https://api.github.com/repos/{full_name}/pages",
            headers=headers,
            json={"source": {"branch": "main", "path": "/"}},
            timeout=20,
        )
        if pages_resp.status_code in (200, 201, 204):
            owner, rname = full_name.split("/", 1)
            out["github_pages_url"] = f"https://{owner}.github.io/{rname}/"
    return out


def stop_deployment(run_id: str) -> dict[str, Any]:
    dep = LIVE_DEPLOYMENTS.get(run_id)
    for proc in _PROCESSES.pop(run_id, []):
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        client = docker.from_env()
        c = client.containers.get(f"neo-live-{run_id}")
        c.remove(force=True)
    except Exception:
        pass
    if dep:
        dep["status"] = "stopped"
    return dep or {"run_id": run_id, "status": "stopped"}


def deploy_run(
    run_id: str,
    workspace: Path,
    state: NeoState | None = None,
    github_token: str = "",
) -> dict[str, Any]:
    stop_deployment(run_id)
    state = state or {}
    mode, cmd_args, health_path = _detect_serve_mode(workspace)
    if mode == "preview":
        _write_preview_page(workspace, state)
    _ensure_render_yaml(workspace, run_id, mode)

    port = _find_free_port()
    local_url = f"http://127.0.0.1:{port}{'' if health_path == '/docs' else health_path}"
    if mode == "fastapi":
        local_url = f"http://127.0.0.1:{port}/docs"
    health_url = f"http://127.0.0.1:{port}{health_path}"

    runtime = "local"
    container_id = ""
    use_docker = settings.neo_sandbox_mode.lower().strip() != "local"

    if use_docker:
        try:
            client = docker.from_env()
            client.ping()
            container = client.containers.run(
                image=settings.neo_docker_image,
                name=f"neo-live-{run_id}",
                command=cmd_args,
                volumes={str(workspace.resolve()): {"bind": "/workspace", "mode": "rw"}},
                working_dir="/workspace",
                ports={"8000/tcp": ("127.0.0.1", port)},
                mem_limit=settings.neo_sandbox_mem_limit,
                detach=True,
            )
            runtime = "docker"
            container_id = container.short_id
        except (DockerException, Exception):
            use_docker = False

    if not use_docker:
        local_cmd = list(cmd_args)
        if local_cmd[0] == "uvicorn":
            local_cmd = [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)]
        elif local_cmd[0] == "python":
            local_cmd = (
                [sys.executable, *local_cmd[1:-1], str(port)]
                if "--directory" not in local_cmd
                else [sys.executable, "-m", "http.server", str(port), "--directory", "static"]
            )
        proc = subprocess.Popen(
            local_cmd,
            cwd=workspace,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _PROCESSES.setdefault(run_id, []).append(proc)
        runtime = "local"

    healthy = _wait_for_http(health_url, timeout_sec=8.0)
    tunnel_base = _start_cloudflared_tunnel(f"http://127.0.0.1:{port}", run_id) if healthy else ""
    public_url = (
        f"{tunnel_base}/docs"
        if (tunnel_base and mode == "fastapi")
        else (f"{tunnel_base}/_neo_preview.html" if (tunnel_base and mode == "preview") else tunnel_base)
    )

    resolved_tok = _resolve_github_token(github_token or str(state.get("github_token", "")))
    gh_info = _publish_to_github(
        run_id,
        workspace,
        str((state.get("spec") or {}).get("title", run_id)),
        resolved_tok,
    )

    dep = {
        "run_id": run_id,
        "status": "live" if healthy else "starting",
        "mode": mode,
        "runtime": runtime,
        "container_id": container_id,
        "port": port,
        "local_url": local_url,
        "public_url": public_url,
        **gh_info,
    }
    LIVE_DEPLOYMENTS[run_id] = dep
    return dep


def run_deployer(state: NeoState) -> NeoState:
    logs = list(state.get("logs", []))
    last_res = state.get("last_result") or {}
    if not settings.neo_auto_deploy or not last_res.get("passed"):
        logs.append("[deployer] Skipped auto-deploy (verification did not pass or disabled)")
        return {"logs": logs, "status": "completed"}

    workspace = Path(state["workspace_path"])
    dep = deploy_run(state["run_id"], workspace, state, github_token=str(state.get("github_token", "")))
    logs.append(f"[deployer:{dep['runtime']}:{dep['mode']}] Local: {dep['local_url']}")
    if dep.get("public_url"):
        logs.append(f"[deployer:tunnel] Public URL: {dep['public_url']}")
    if dep.get("github_repo_url"):
        logs.append(f"[deployer:github] Published to user repo: {dep['github_repo_url']}")
    elif dep.get("github_error"):
        logs.append(f"[deployer:github] {dep['github_error']}")
    return {"deployment": dep, "logs": logs, "status": "deployed"}
