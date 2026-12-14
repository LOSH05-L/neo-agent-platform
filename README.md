# N.E.O. — No External Operator

Autonomous multi-domain, multi-agent project synthesizer with sandboxed self-healing.

## Phase 1 Quickstart (Windows PowerShell / WSL2)

```powershell
# 1. Create virtual environment using the py launcher
py -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
py -m pip install -r requirements.txt

# 3. Configure environment
copy .env.example .env

# 4. Start the API server
py -m uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` and test `POST /run` with a project prompt.
