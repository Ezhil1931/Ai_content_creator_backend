# Ai_content_creator_backend

FastAPI backend for Owl Studio's content generation, review, and approved script library.

Install the locked dependencies with `uv sync --locked`. Set `DATABASE_URL` (PostgreSQL), `NVIDIA_CHAT_MODEL`, and `NVIDIA_CHAT_MODEL_KEY` in your server environment or a local `.env` file. The database setup SQL is in `sql.txt`.

Run `uv run uvicorn src.api:app --port 8009` and open <http://localhost:8009/docs> for the API documentation.
