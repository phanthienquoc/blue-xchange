FROM python:3.11-slim

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# The RAG has its own packages, so they cannot change those of the worker.
COPY rag ./rag
RUN python -m venv /opt/rag && /opt/rag/bin/pip install --no-cache-dir -r rag/requirements.txt

# Fixed UID: it must match the owner of the persisted session volume.
RUN useradd -m -u 1000 appuser
RUN chown -R appuser:appuser /srv
USER appuser

CMD ["python", "-m", "app.main"]
