FROM python:3.12-slim
WORKDIR /srv/multistore-ops
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY central ./central
COPY scripts ./scripts
COPY contracts ./contracts
RUN pip install --no-cache-dir ./central
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "central.app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
