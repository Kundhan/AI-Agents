FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY loadgen.py .

RUN useradd --uid 10001 --no-create-home appuser
USER appuser

CMD ["python", "loadgen.py"]
