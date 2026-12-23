# rtk-oss builder ---------------------------------------------------------
# Build the Apache-2.0 CLI from pinned source with baseline x86-64 codegen.
# The official v1.4.0 musl artifact needs AVX2 and dies with SIGILL on this
# host's AMD A6-5200 APU. --no-default-features excludes the BUSL-1.1 engine.
# rust:1.91-bookworm pinned by digest, resolved 2026-12-22.
FROM rust:1.91-bookworm@sha256:c1e5f19e773b7878c3f7a805dd00a495e747acbdc76fb2337a4ebf0418896b33 AS rtk-builder
ARG RTK_COMMIT=53db0fe8254ac6589b4c7f8ff8e4d00b880a3a56
ARG RTK_SOURCE_SHA256=a3b9ad5c3f04d60600f9927e38bf1043f57789daea18584c4b17693b91668fab
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && apt-get clean
WORKDIR /tmp/rtk
RUN curl -fsSL "https://github.com/rtk-ai/rtk/archive/${RTK_COMMIT}.tar.gz" -o source.tar.gz \
    && printf '%s  source.tar.gz\n' "${RTK_SOURCE_SHA256}" | sha256sum -c - \
    && mkdir -p src \
    && tar -xzf source.tar.gz --strip-components=1 -C src
WORKDIR /tmp/rtk/src
RUN RUSTFLAGS="-C target-cpu=x86-64" cargo build --release --locked --no-default-features

# Base image pinned by digest (linux/amd64 manifest) for reproducible builds.
# node:22-bookworm-slim, resolved 2026-09-23.
FROM node:22-bookworm-slim@sha256:43aeff40f4afc22e83f7589a2f37e111cff5ca84529571f1c8415bcc5fcc21b2 AS runtime

COPY --from=rtk-builder /tmp/rtk/src/target/release/rtk /usr/local/bin/rtk
COPY --from=rtk-builder /tmp/rtk/src/LICENSE /usr/share/doc/rtk/LICENSE
RUN chmod 0755 /usr/local/bin/rtk \
    && rtk --version \
    && rtk hook opencode --help

# xdg-open shim ----------------------------------------------------------
# opencode web tries to spawn xdg-open to launch a browser. That
# binary is not present in node:22-bookworm-slim; Bun's spawn throws
# ENOENT and the process exits. A no-op shim that returns 0 lets
# opencode proceed to serve; the actual client is the host browser.
#   https://www.freedesktop.org/wiki/Software/xdg-utils/
RUN printf '#!/bin/sh\nexit 0\n' > /usr/local/bin/xdg-open \
    && chmod +x /usr/local/bin/xdg-open


RUN apt-get update && apt-get install -y --no-install-recommends \
    git curl ca-certificates coreutils openssh-client python3 sqlite3 tesseract-ocr shellcheck \
    && apt-get clean

RUN chmod 755 /home/node && \
    mkdir -p /home/node/.config/opencode /home/node/.cache && \
    chown -R node:node /home/node/.config /home/node/.cache && \
    chmod -R go-w /home/node/.config /home/node/.cache

USER root
RUN echo "npm before: $(npm --version)" && \
    npm install -g npm@10 && \
    echo "npm after:  $(npm --version)"

USER node
RUN curl -fsSL https://opencode.ai/install | bash -s -- --version 1.18.32
ENV PATH="/home/node/.opencode/bin:${PATH}"
ENV OPENCODE_DISABLE_DEFAULT_PLUGINS=true
RUN echo "installing jev-guard@0.3.1" && \
    opencode plugin jev-guard@0.3.1 --global

USER root
RUN git clone https://github.com/NiazMorshed2007/jev-review.git /opt/jev-review
WORKDIR /opt/jev-review
RUN git checkout 3fb6042ebf07f0fdaae30d65c6393848e1a549e3
RUN echo "npm in jev-review: $(npm --version)" && npm ci
RUN npm run build
RUN ls -la /opt/jev-review/dist/server.js
RUN chown -R node:node /opt/jev-review

WORKDIR /workspace
USER node
ENTRYPOINT ["opencode"]
