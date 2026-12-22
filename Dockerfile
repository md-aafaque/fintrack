# The live demo: a read-only website with made-up data (docs/live-demo.md).

FROM python:3.13-slim AS fintrack
COPY pyproject.toml README.md LICENSE /build/
COPY src /build/src
# the import compiles everything the website loads, so that it starts faster
RUN pip install --no-cache-dir /build && rm -r /build && python -c "import fintrack.live_demo"

FROM fintrack AS demo
# Chromium prints the sample reports. The website doesn't need it, so it stays out of the final image.
RUN apt-get update && apt-get install -y --no-install-recommends chromium fonts-noto-core fonts-noto-color-emoji
RUN fin demo --dir /demo && chmod -R a+rX /demo

FROM fintrack
COPY --from=demo /demo /demo
USER nobody
EXPOSE 8000
CMD ["fin", "demo", "--serve", "--dir", "/demo"]
