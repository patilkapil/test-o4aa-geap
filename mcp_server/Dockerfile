FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .

ENV PORT=8080
ENV HOST=0.0.0.0
ENV MCP_TRANSPORT=streamable-http

CMD ["python", "main.py"]
