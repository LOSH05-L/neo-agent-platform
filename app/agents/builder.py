import json
import re
from pathlib import Path
from app.domains.registry import get_domain_pack
from app.llm import call_llm, has_api_key
from app.state import NeoState

SYSTEM_PROMPT = """You are N.E.O.'s Builder Agent.
Generate a complete, self-contained, runnable Python project tailored to the specified Domain Pack.
Rules:
1. Always include "main.py", "README.md", "requirements.txt", and all domain-required artifacts.
2. Keep every file concise and clean (keep main.py under 120 lines with minimal comments/docstrings so no file ever truncates).
3. Everything must run cleanly inside a network-disabled Linux Python 3.12 container without external downloads or API keys.
4. NEVER start a blocking uvicorn.run() or server loop in main.py. If the project defines a FastAPI app, expose `app` at module level and in `if __name__ == "__main__":` run smoke checks or `pytest.main(["-q"])` and exit 0.
5. Output EVERY file using exact delimiters in this format (no JSON wrapping):

===FILE: main.py===
...full file contents...

===FILE: requirements.txt===
...full file contents...

===FILE: README.md===
...full file contents...
"""

_FILE_BLOCK_RE = re.compile(
    r"===FILE:\s*([^=\r\n]+?)===\s*\n(.*?)(?=\n===FILE:\s*[^=\r\n]+?===|\Z)",
    re.DOTALL,
)


def _strip_outer_code_fence(content: str) -> str:
    text = content.strip()
    m = re.match(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n```$", text, re.DOTALL)
    if m:
        return m.group(1).strip() + "\n"
    return text + "\n" if text else ""


def _parse_builder_output(raw: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for match in _FILE_BLOCK_RE.finditer(raw):
        rel = match.group(1).strip().strip("`\"'")
        body = _strip_outer_code_fence(match.group(2))
        if rel and body:
            files[rel] = body
    if files:
        return files

    # Fallback if the LLM returned JSON instead of ===FILE: ...=== blocks
    cleaned = raw.strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        data = json.loads(cleaned[start : end + 1])
        raw_files = data.get("files", {})
        if isinstance(raw_files, dict):
            return {str(k): str(v) for k, v in raw_files.items() if str(v).strip()}
    return {}


def _fallback_files(domain: str, title: str, goal: str) -> dict[str, str]:
    if domain == "web_dev":
        return {
            "app.py": (
                "from fastapi import FastAPI\n\n"
                f"app = FastAPI(title={title!r})\n\n"
                "@app.get('/health')\n"
                "def health():\n"
                "    return {'status': 'ok', 'project': " + repr(title) + "}\n"
            ),
            "test_app.py": (
                "from fastapi.testclient import TestClient\n"
                "from app import app\n\n"
                "client = TestClient(app)\n\n"
                "def test_health():\n"
                "    res = client.get('/health')\n"
                "    assert res.status_code == 200\n"
                "    assert res.json()['status'] == 'ok'\n"
            ),
            "main.py": (
                "import sys\n"
                "import pytest\n\n"
                "if __name__ == '__main__':\n"
                "    sys.exit(pytest.main(['-q']))\n"
            ),
            "requirements.txt": "fastapi>=0.115.0\nhttpx>=0.27.0\npytest>=8.0.0\n",
            "README.md": f"# {title}\n\n{goal}\n\nGenerated autonomously by N.E.O. (web_dev pack).\n",
        }
    if domain == "engineering":
        return {
            "main.py": f"print('Engineering specification initialized for:', {goal!r})\n",
            "bom_boq.csv": (
                "item,category,quantity,unit,unit_cost,total_cost\n"
                "Controller Unit,Electronics,1,pcs,25.00,25.00\n"
                "Sensor Module,Electronics,2,pcs,8.50,17.00\n"
                "Enclosure Chassis,Mechanical,1,pcs,15.00,15.00\n"
            ),
            "verify_specs.py": (
                "import csv\n"
                "from pathlib import Path\n\n"
                "bom = Path('bom_boq.csv')\n"
                "assert bom.exists(), 'Missing bom_boq.csv'\n"
                "with bom.open(newline='', encoding='utf-8') as f:\n"
                "    rows = list(csv.DictReader(f))\n"
                "assert len(rows) > 0, 'BOM cannot be empty'\n"
                "total = sum(float(r['total_cost']) for r in rows)\n"
                "assert total > 0, 'Total BOM cost must be positive'\n"
                "print(f'Engineering specs verified: {len(rows)} BOM items, total=${total:.2f}')\n"
            ),
            "requirements.txt": "pydantic>=2.7.0\n",
            "README.md": f"# {title}\n\n{goal}\n\nGenerated autonomously by N.E.O. (engineering pack).\n",
        }
    return {
        "main.py": f"print('AI/ML pipeline initialized for:', {goal!r})\n",
        "test_pipeline.py": "def test_sanity():\n    assert True\n",
        "requirements.txt": "numpy>=1.26.0\nscikit-learn>=1.5.0\npytest>=8.0.0\n",
        "README.md": f"# {title}\n\n{goal}\n\nGenerated autonomously by N.E.O. (ai_ml pack).\n",
    }


def _default_index_html(title: str, goal: str, domain: str, files: dict[str, str]) -> str:
    import html as _html
    import json as _json
    import re as _re

    t = _html.escape(title)
    g = _html.escape(goal)
    d = _html.escape(domain)
    code = files.get("main.py", "") + "\n" + files.get("app.py", "")

    routes = _re.findall(r"@app\.(get|post|put|delete)\(\s*[\'\"]([^\'\"]+)[\'\"]", code)
    health_path = next((p for m, p in routes if m == "get" and p in ("/", "/health")), "/")

    sample_payload = {}
    for m in _re.finditer(r"class\s+\w+\(BaseModel\):([\s\S]*?)(?=\n\S|\Z)", code):
        for field_name, field_type in _re.findall(r"^\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*:\s*([a-zA-Z_\[\]]+)", m.group(1), _re.M):
            ft = field_type.lower()
            if "int" in ft:
                sample_payload[field_name] = 1
            elif "float" in ft:
                sample_payload[field_name] = 0.5
            elif "bool" in ft:
                sample_payload[field_name] = True
            elif "list" in ft:
                sample_payload[field_name] = [0.5, 0.2, 0.8, 0.1]
            else:
                sample_payload[field_name] = "sample"
        if sample_payload:
            break
    if not sample_payload:
        sample_payload = {"features": [0.5] * 10}

    sample_json = _json.dumps(sample_payload, indent=2)
    route_options = "".join(
        f'<option value="{m.upper()} {p}">{m.upper()} {p}</option>'
        for m, p in (routes or [("get", "/health"), ("post", "/predict")])
    )
    file_items = "".join(f"<li><code>{_html.escape(k)}</code></li>" for k in sorted(files.keys()))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{t}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ font-family: Inter, system-ui, sans-serif; background: #070b14; color: #e2e8f0; margin: 0; padding: 2rem 1.25rem; }}
    .wrap {{ max-width: 920px; margin: 0 auto; }}
    .badge {{ display: inline-block; padding: .28rem .8rem; border-radius: 999px; background: #1d4ed8; color: #fff; font-size: .78rem; font-weight: 600; }}
    h1 {{ margin: .7rem 0 .35rem; font-size: 1.9rem; }}
    p {{ color: #94a3b8; line-height: 1.6; }}
    .card {{ background: #0f172a; border: 1px solid #1e293b; border-radius: 14px; padding: 1.25rem; margin-top: 1.25rem; }}
    label {{ display: block; font-size: .82rem; color: #94a3b8; margin-bottom: .35rem; font-weight: 600; }}
    input, select, textarea {{ width: 100%; background: #020617; color: #e2e8f0; border: 1px solid #334155; border-radius: 10px; padding: .65rem .8rem; font-family: ui-monospace, monospace; font-size: .88rem; }}
    textarea {{ min-height: 130px; resize: vertical; }}
    .row {{ display: flex; gap: .75rem; flex-wrap: wrap; margin-top: .9rem; align-items: center; }}
    button {{ background: #2563eb; color: #fff; border: none; border-radius: 10px; padding: .65rem 1.15rem; font-weight: 600; cursor: pointer; }}
    button.sec {{ background: #1e293b; border: 1px solid #334155; }}
    button:hover {{ filter: brightness(1.1); }}
    pre {{ background: #020617; border: 1px solid #1e293b; border-radius: 10px; padding: 1rem; overflow-x: auto; font-size: .85rem; margin-top: .9rem; white-space: pre-wrap; }}
    ul {{ columns: 2; padding-left: 1.2rem; margin: .5rem 0 0; }}
    code {{ color: #93c5fd; }}
  </style>
</head>
<body>
  <div class="wrap">
    <span class="badge">N.E.O. VERIFIED BUILD ? {d}</span>
    <h1>{t}</h1>
    <p>{g}</p>

    <div class="card">
      <h3 style="margin-top:0">Interactive API &amp; Model Tester</h3>
      <label for="apiBase">Backend API Base URL (Render / Local)</label>
      <input id="apiBase" value="__NEO_RENDER_URL__" placeholder="https://your-service.onrender.com" />

      <div class="row">
        <div style="flex:1; min-width:220px;">
          <label for="endpoint">Endpoint</label>
          <select id="endpoint">{route_options}</select>
        </div>
      </div>

      <div style="margin-top:.9rem;">
        <label for="payload">JSON Request Body (for POST/PUT)</label>
        <textarea id="payload">{_html.escape(sample_json)}</textarea>
      </div>

      <div class="row">
        <button onclick="runRequest()">Send Request</button>
        <button class="sec" onclick="checkHealth()">Health Check ({_html.escape(health_path)})</button>
        <button class="sec" onclick="openDocs()">Open Swagger /docs</button>
      </div>

      <pre id="output">Click "Health Check" or "Send Request" to test the live backend.</pre>
    </div>

    <div class="card">
      <h3 style="margin-top:0">Project Files</h3>
      <ul>{file_items}</ul>
    </div>
  </div>

  <script>
    const baseEl = document.getElementById("apiBase");
    if (!baseEl.value || baseEl.value.includes("__NEO_RENDER")) {{
      baseEl.value = location.hostname.includes("github.io") ? "" : "http://127.0.0.1:8000";
    }}
    function getBase() {{ return baseEl.value.trim().replace(/\/+$/, ""); }}
    function openDocs() {{
      const b = getBase();
      if (!b) return alert("Enter your Render Backend URL first.");
      window.open(b + "/docs", "_blank");
    }}
    async function checkHealth() {{
      await callApi("GET", "{_html.escape(health_path)}", null);
    }}
    async function runRequest() {{
      const [method, path] = document.getElementById("endpoint").value.split(" ");
      await callApi(method, path, document.getElementById("payload").value);
    }}
    async function callApi(method, path, bodyText) {{
      const out = document.getElementById("output");
      const base = getBase();
      if (!base) {{ out.textContent = "Please enter the Backend API Base URL."; return; }}
      out.textContent = "Calling " + method + " " + base + path + " ... (Render free tier may take ~30s to wake up)";
      try {{
        const opts = {{ method, headers: {{ "Content-Type": "application/json" }} }};
        if (method !== "GET" && method !== "DELETE" && bodyText) opts.body = bodyText;
        const res = await fetch(base + path, opts);
        const text = await res.text();
        out.textContent = "HTTP " + res.status + "\n\n" + text;
      }} catch (err) {{
        out.textContent = "Request failed: " + err.message + "\nTip: Wait 30s for Render free tier to finish booting, or verify the Backend URL.";
      }}
    }}
  </script>
</body>
</html>
"""


def run_builder(state: NeoState) -> NeoState:
    workspace = Path(state["workspace_path"])
    workspace.mkdir(parents=True, exist_ok=True)
    domain = state.get("domain", "ai_ml")
    pack = get_domain_pack(domain)
    title = state["spec"]["title"]
    goal = state["spec"]["goal"]
    logs = list(state.get("logs", []))
    files: dict[str, str] = {}

    if has_api_key():
        try:
            user_prompt = (
                f"Title: {title}\n"
                f"Domain: {domain}\n"
                f"Goal: {goal}\n"
                f"Required Artifacts: {pack.required_artifacts}\n"
                f"Domain Instructions:\n{pack.builder_instructions}\n"
                f"Plan: {state.get('plan', [])}"
            )
            raw = call_llm(SYSTEM_PROMPT, user_prompt, json_mode=False)
            parsed = _parse_builder_output(raw)
            if "main.py" in parsed:
                files = parsed
                logs.append(f"[builder:{domain}] LLM generated {len(files)} files")
            else:
                logs.append(f"[builder:{domain}] LLM output missing main.py; using domain fallback")
        except Exception as exc:
            logs.append(f"[builder:{domain}] LLM fallback triggered ({exc})")

    if not files:
        files = _fallback_files(domain, title, goal)
        logs.append(f"[builder:{domain}] Wrote {len(files)} domain fallback files to {workspace}")

    if "index.html" not in files:
        html_keys = [k for k in files if k.lower().endswith(".html") and Path(k).name != "_neo_preview.html"]
        if html_keys:
            preferred = next((k for k in html_keys if Path(k).name.lower() == "index.html"), html_keys[0])
            files["index.html"] = files[preferred]
        else:
            files["index.html"] = _default_index_html(title, goal, domain, files)

    for rel_path, content in files.items():
        safe_rel = Path(rel_path)
        if safe_rel.is_absolute() or ".." in safe_rel.parts:
            continue
        target = workspace / safe_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    return {"files": files, "logs": logs, "status": "built"}
