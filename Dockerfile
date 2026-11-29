FROM python:3.12-slim
WORKDIR /bank
COPY pyproject.toml requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY app ./app
COPY alembic.ini ./
COPY migrations ./migrations
RUN useradd --create-home bank
USER bank
EXPOSE 8000
CMD ["python", "-m", "app.bootstrap", "serve"]
