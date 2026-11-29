ARG BUILD_FROM=ghcr.io/home-assistant/base-python:3.13-alpine3.24
FROM ${BUILD_FROM}

ARG BUILD_ARCH
ARG BUILD_VERSION

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    S6_VERBOSITY=1 \
    S6_USER_BUNDLES=/etc/s6-overlay/user-bundles.d
    
LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.type="addon" \
    io.hass.arch="${BUILD_ARCH}" \
    org.opencontainers.image.version="${BUILD_VERSION}"

COPY rootfs /

RUN apk add --no-cache ca-certificates && update-ca-certificates

RUN pip3 install --no-cache-dir requests[socks]

RUN chmod +x \
    "${S6_USER_BUNDLES}/00-init-teletorrent/up" \
    "${S6_USER_BUNDLES}/00-init-teletorrent/run" \
    "${S6_USER_BUNDLES}/10-teletorrent/run" \
    "${S6_USER_BUNDLES}/10-teletorrent/finish"

