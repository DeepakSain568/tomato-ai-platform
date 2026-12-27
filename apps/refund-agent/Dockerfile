FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY agent ./agent
COPY data ./data
RUN useradd --system --uid 10001 tomato
USER tomato
EXPOSE 8090
CMD ["uvicorn", "agent.main:app", "--host", "0.0.0.0", "--port", "8090"]