FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml ./
COPY companion ./companion
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/config TZ=Europe/Brussels
COPY --from=build /install /usr/local
RUN useradd -u 99 -g 100 -M -s /usr/sbin/nologin companion \
    && mkdir /config && chown 99:100 /config
USER 99:100
WORKDIR /config
VOLUME /config
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["companion","serve"]
