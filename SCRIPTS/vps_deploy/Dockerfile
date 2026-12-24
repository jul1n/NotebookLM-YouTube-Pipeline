FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HUB_DISABLE_SYMLINKS_WARNING=1 \
    RAG_HOST=0.0.0.0 \
    RAG_PORT=8765 \
    RAG_DB_PATH=/corpus/PIPELINE_V15.db \
    RAG_VECTOR_DIR=/corpus RAG_STATE_DIR=/data

WORKDIR /app

RUN pip install --no-cache-dir "fastembed>=0.10,<0.11" "usearch>=2.26,<3" "numpy>=2.1,<3"

COPY vector_rag.py rag_web_app.py llm_router.py summarize_corpus.py ingest_engine.py /app/

EXPOSE 8765

CMD ["python", "/app/rag_web_app.py"]
