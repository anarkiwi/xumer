# syntax=docker/dockerfile:1.10

# AVR toolchain: Alpine's packages, pinned by version and SHA-256.
FROM alpine:3.25.1@sha256:5cae533270ab7301a6d13ec3c452b0c9e5b5072dd042cd66a03b3d870b7ee0f1 AS avr-toolchain
COPY firmware/toolchain.sha256 /tmp/toolchain.sha256
RUN apk add --no-cache make python3 \
    && mkdir /tmp/apk && cd /tmp/apk \
    && apk fetch gcc-avr=16.2.0-r0 avr-libc=2.3.1-r1 binutils-avr=2.45.1-r0 \
    && sha256sum -c /tmp/toolchain.sha256 \
    && apk add --no-cache /tmp/apk/*.apk \
    && rm -rf /tmp/apk

# LUFA-210130 (MIT), pinned by commit and archive SHA-256.
FROM avr-toolchain AS lufa
ADD --checksum=sha256:a4ce3da15ee73e4938ef171c8dadd4c621207453ff142911821b8a6d63505357 \
    https://github.com/abcminiuser/lufa/archive/fa2cc3e1c3abab7c971506bd86ca4e28ecc7d288.tar.gz \
    /tmp/lufa.tar.gz
RUN mkdir /opt/lufa \
    && tar xzf /tmp/lufa.tar.gz -C /opt/lufa --strip-components=1 \
    && rm /tmp/lufa.tar.gz

FROM lufa AS firmware
WORKDIR /src
COPY spec spec
COPY tools/buildinfo.py tools/cyclecheck.py tools/portcheck.py tools/
COPY firmware firmware
ARG GIT_COMMIT=
ARG GIT_DIRTY=0
RUN make -C firmware BUILD=/out GIT_COMMIT=${GIT_COMMIT} GIT_DIRTY=${GIT_DIRTY}

# `docker build --target firmware-out --output artifacts/firmware .`
FROM scratch AS firmware-out
COPY --from=firmware /out/minimal.hex /out/minimal.elf /out/full.hex /out/full.elf \
    /out/cyclecheck.txt /

FROM python:3.15-slim AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc git libc6-dev make libusb-1.0-0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt

FROM deps AS fixtures
ENV FIXTURECACHE_DIR=/opt/roms
COPY fixtures.toml ./
RUN fixturecache fetch fixtures.toml && fixturecache verify fixtures.toml
ENV FIXTURECACHE_OFFLINE=1

FROM deps AS drivecode
ADD --checksum=sha256:6bb3102e7e8f56c1d593cbf0682586b5b8c9faf56c1ff850cc063504c5de5545 \
    https://github.com/anarkiwi/nybulah/releases/download/v0.4.1/nybulah-0.4.1-drivecode.tar.gz \
    /tmp/dc.tar.gz
RUN tar -xzf /tmp/dc.tar.gz -C /opt dc

FROM debian:trixie-slim AS stream-code
RUN apt-get update && apt-get install -y --no-install-recommends cc65 make
ADD --checksum=sha256:71138ed7a7d9be184a346f620a15c2588d4f3e38500e16bbf9ece2b856fe030c \
    https://codeload.github.com/anarkiwi/nybulah/tar.gz/c8c4ae3358ffe6cc73503821ac9cbdfcdddedd0b \
    /tmp/nybulah.tar.gz
RUN mkdir /dc && tar xzf /tmp/nybulah.tar.gz --strip-components=1 nybulah-c8c4ae3358ffe6cc73503821ac9cbdfcdddedd0b/drive \
    && make -C drive OUT=/dc /dc/monitor_xb.bin /dc/monitor_s4.bin /dc/stream_1571.bin /dc/mfmstream_1581.bin

FROM fixtures AS check
COPY --from=drivecode /opt/dc /opt/legacy
COPY --from=drivecode /opt/dc /opt/dc
COPY --from=stream-code /dc /opt/dc
COPY tests/drivecode.json /opt/dc/manifest.json
ENV XUMER_DRIVE_CODE=/opt/dc XUMER_LEGACY_DRIVE_CODE=/opt/legacy
COPY . .
COPY --from=firmware /out/minimal.hex /out/full.hex /out/cyclecheck.txt artifacts/firmware/
ARG GIT_COMMIT=
RUN --network=none python tools/speccheck.py \
    && python tools/gen_spec.py --check \
    && black --check tools tests xumer \
    && pylint tools tests xumer \
    && pysayme check --behaviour \
    && clang-format --dry-run --Werror --style=LLVM firmware/src/*.[ch] firmware/test/*.[ch] firmware/test/bridge/*.c \
    && make -C firmware test build/host/engine.so \
    && python -m xumer.hexfile artifacts/firmware/minimal.hex --kind minimal \
        ${GIT_COMMIT:+--build-id $GIT_COMMIT} \
    && python -m xumer.hexfile artifacts/firmware/full.hex --kind full \
        ${GIT_COMMIT:+--build-id $GIT_COMMIT} \
    && pytest
