import shlex
import subprocess
import sys
from pathlib import Path

import docker
from docker.errors import DockerException, ImageNotFound

from app.config import settings
from app.domains.registry import get_domain_pack
from app.state import ExecutionResult, NeoState


def _build_verify_script(workspace: Path, domain: str) -> str:
    pack = get_domain_pack(domain)
    cmds: list[str] = ["python -m compileall -q ."]

    main_file = workspace / "main.py"
    main_text = main_file.read_text(encoding="utf-8", errors="ignore") if main_file.exists() else ""
    has_tests = any(workspace.glob("test_*.py")) or any(workspace.glob("tests/test_*.py"))
    starts_server = any(tok in main_text for tok in ("uvicorn.run", "app.run(", "serve("))

    if main_file.exists() and not (starts_server and has_tests):
        cmds.append("python main.py")

    if domain == "engineering" and (workspace / "verify_specs.py").exists():
        cmds.append("python verify_specs.py")
    elif domain in ("ai_ml", "web_dev"):
        if has_tests and "pytest" not in main_text:
            cmds.append("pytest -q")

    if not cmds and pack.default_verify_cmds:
        cmds = list(pack.default_verify_cmds)

    return " && ".join(cmds)


def _run_in_docker(workspace: Path, domain: str, timeout: int) -> tuple[ExecutionResult, str]:
    client = docker.from_env()
    client.ping()

    try:
        client.images.get(settings.neo_docker_image)
    except ImageNotFound as exc:
        raise RuntimeError(
            f"Docker image '{settings.neo_docker_image}' not found. "
            f"Build it with: docker build -t {settings.neo_docker_image} -f docker/sandbox.Dockerfile ."
        ) from exc

    verify_script = _build_verify_script(workspace, domain)
    container = None
    try:
        container = client.containers.run(
            image=settings.neo_docker_image,
            command=["sh", "-c", verify_script],
            volumes={str(workspace.resolve()): {"bind": "/workspace", "mode": "rw"}},
            working_dir="/workspace",
            environment={
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
            },
            network_disabled=True,
            mem_limit=settings.neo_sandbox_mem_limit,
            nano_cpus=int(settings.neo_sandbox_cpus * 1_000_000_000),
            pids_limit=128,
            detach=True,
        )

        try:
            wait_res = container.wait(timeout=timeout)
            exit_code = int(wait_res.get("StatusCode", 1))
            timed_out = False
        except Exception:
            timed_out = True
            exit_code = 124
            try:
                container.kill()
            except Exception:
                pass

        stdout = container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace")
        stderr = container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace")
        if timed_out:
            stderr = (stderr + f"\n[sandbox] Execution timed out after {timeout}s (container killed).").strip()

        return (
            ExecutionResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                passed=(exit_code == 0 and not timed_out),
            ),
            f"docker:{domain}",
        )
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except Exception:
                pass


def _run_local_subprocess(workspace: Path, domain: str, timeout: int) -> tuple[ExecutionResult, str]:
    verify_script = _build_verify_script(workspace, domain)
    parts = [p.strip() for p in verify_script.split("&&") if p.strip()]
    all_stdout: list[str] = []
    all_stderr: list[str] = []

    for part in parts:
        args = shlex.split(part)
        if args and args[0] == "python":
            args[0] = sys.executable
        elif args and args[0] == "pytest":
            args = [sys.executable, "-m", "pytest", *args[1:]]
        try:
            proc = subprocess.run(
                args,
                cwd=workspace,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if proc.stdout:
                all_stdout.append(proc.stdout)
            if proc.stderr:
                all_stderr.append(proc.stderr)
            if proc.returncode != 0:
                return (
                    ExecutionResult(
                        exit_code=proc.returncode,
                        stdout="\n".join(all_stdout),
                        stderr="\n".join(all_stderr),
                        passed=False,
                    ),
                    f"local:{domain}",
                )
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            all_stdout.append(out)
            all_stderr.append(err + f"\n[sandbox] Execution timed out after {timeout}s.")
            return (
                ExecutionResult(
                    exit_code=124,
                    stdout="\n".join(all_stdout).strip(),
                    stderr="\n".join(all_stderr).strip(),
                    passed=False,
                ),
                f"local:{domain}",
            )

    return (
        ExecutionResult(
            exit_code=0,
            stdout="\n".join(all_stdout),
            stderr="\n".join(all_stderr),
            passed=True,
        ),
        f"local:{domain}",
    )


def run_verification(state: NeoState) -> NeoState:
    workspace = Path(state["workspace_path"])
    domain = state.get("domain", "ai_ml")
    timeout = settings.neo_sandbox_timeout
    mode = settings.neo_sandbox_mode.lower().strip()
    logs = list(state.get("logs", []))

    if mode == "local":
        res, backend = _run_local_subprocess(workspace, domain, timeout)
    elif mode == "docker":
        try:
            res, backend = _run_in_docker(workspace, domain, timeout)
        except (DockerException, RuntimeError) as exc:
            res = ExecutionResult(
                exit_code=1,
                stdout="",
                stderr=f"[sandbox] Docker execution failed: {exc}",
                passed=False,
            )
            backend = f"docker-error:{domain}"
    else:  # "auto"
        try:
            res, backend = _run_in_docker(workspace, domain, timeout)
        except (DockerException, RuntimeError) as exc:
            logs.append(f"[sandbox] Docker unavailable ({exc}); falling back to local subprocess")
            res, backend = _run_local_subprocess(workspace, domain, timeout)

    logs.append(f"[sandbox:{backend}] Verification exit_code={res.exit_code} passed={res.passed}")
    return {"last_result": res.model_dump(), "logs": logs, "status": "verified"}
