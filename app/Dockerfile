# QueryPilot app container: FastAPI + LangGraph agent + web UI.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 QP_IN_DOCKER=1
WORKDIR /srv/app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY querypilot ./querypilot
COPY config ./config
RUN useradd --system --uid 10001 qp && chown -R qp /srv
USER qp
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status==200 else 1)"
CMD ["uvicorn", "querypilot.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
