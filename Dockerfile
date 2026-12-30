FROM python:3.11-slim

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Fixed UID: it must match the owner of the persisted session volume.
RUN useradd -m -u 1000 appuser
RUN chown -R appuser:appuser /srv
USER appuser

CMD ["python", "-m", "app.main"]
