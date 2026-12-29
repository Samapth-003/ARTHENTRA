FROM python:3.13-slim
WORKDIR /app
COPY requirements.lock pyproject.toml README.md ./
RUN pip install --no-cache-dir -r requirements.lock
COPY . .
RUN pip install --no-cache-dir --no-deps -e . && useradd --create-home app && mkdir -p data && chown -R app /app/data
USER app
EXPOSE 8000 8501
CMD ["python", "-m", "arthanetra", "serve", "--host", "0.0.0.0"]
