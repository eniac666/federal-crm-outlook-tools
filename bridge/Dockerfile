FROM python:3.12-slim
WORKDIR /app
COPY bridge/server.py /app/server.py
RUN useradd --uid 10001 --create-home bridge
USER bridge
EXPOSE 8000
CMD ["python", "-u", "/app/server.py"]
