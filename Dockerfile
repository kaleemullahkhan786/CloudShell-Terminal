FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 WORKSPACE_DIR=/workspace
RUN apt-get update && apt-get install -y --no-install-recommends bash fish tmux git nmap iproute2 iputils-ping curl wget ca-certificates procps nano vim-tiny && rm -rf /var/lib/apt/lists/* && useradd -m -u 10001 terminal && mkdir -p /workspace /app/static && chown -R terminal:terminal /workspace /app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=terminal:terminal main.py .
COPY --chown=terminal:terminal github_storage.py .
COPY --chown=terminal:terminal static ./static
USER terminal
EXPOSE 10000
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"]
