FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY formlens formlens
COPY eval eval
COPY scripts/demo.py scripts/demo.py
COPY samples samples

RUN useradd --system --uid 10001 app && mkdir /data && chown app /data
USER app
ENV DATA_DIR=/data
EXPOSE 8000
CMD ["uvicorn", "--factory", "formlens.web:create_app", "--host", "0.0.0.0", "--port", "8000"]
