FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY contextgit ./contextgit
RUN pip install --no-cache-dir .
ENV CONTEXTGIT_DB=/data/contextgit.db
VOLUME /data
EXPOSE 8000
# Bind inside the container; publish only to loopback or a trusted network / HTTPS reverse proxy.
CMD ["contextgit", "serve", "--host", "0.0.0.0", "--port", "8000"]
