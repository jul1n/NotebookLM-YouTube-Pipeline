FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    RAG_HOST=0.0.0.0 \
    RAG_PORT=8765

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY SCRIPTS ./SCRIPTS
COPY DATABASE/channel_families.example.json ./DATABASE/channel_families.example.json
COPY README.md .

RUN mkdir -p /app/data /app/assets/transcripts /app/DATABASE

EXPOSE 8765
CMD ["python", "SCRIPTS/rag_web_app.py"]
