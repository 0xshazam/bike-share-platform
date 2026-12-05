FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY collect_live.py db.py main.py dashboard.py ./
COPY src/ src/
COPY sql/ sql/
COPY web/ web/
EXPOSE 8000
CMD ["python", "dashboard.py"]
