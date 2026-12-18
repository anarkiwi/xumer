FROM python:3.13-slim AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2
WORKDIR /src
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt

FROM deps AS check
COPY . .
RUN python tools/speccheck.py \
    && black --check tools tests \
    && pylint tools tests \
    && pysayme check --behaviour \
    && pytest
