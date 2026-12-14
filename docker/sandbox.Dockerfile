FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git curl build-essential && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

RUN pip install --no-cache-dir \
    numpy pandas scikit-learn \
    fastapi uvicorn pytest httpx starlette python-multipart jinja2 \
    pyyaml

CMD ["python", "--version"]

RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
