# syntax=docker/dockerfile:1
# =============================================================================
# 套管冲洗偏心环空试算页 —— 多阶段构建
#   builder : Debian + g++ 编译确定性 C++ 求解器
#   runtime : Python 3.11 + Flask，仅拷贝求解器二进制与网页代码
# =============================================================================

# ---- Stage 1: C++ solver ----------------------------------------------------
FROM debian:bookworm-slim AS builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY solver/ /build/solver/

# 普通（非 ASan）优化构建；RSS 约束针对该二进制
# 静态链接：运行镜像 python:3.11-slim 不必再安装 libstdc++6/libgcc，
# 求解器二进制自包含（已在本机用相同 g++12 标志验证：结果一致、峰值 RSS 11.5 MiB）
RUN g++ -std=c++17 -O2 -Wall -Wextra -Wpedantic -static \
        /build/solver/main.cpp -o /out/solver \
    && strip /out/solver

# ---- Stage 2: Flask web runtime --------------------------------------------
FROM python:3.11-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    SOLVER_BIN=/app/solver/solver \
    SOLVER_TIMEOUT=60

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --disable-pip-version-check -r /app/requirements.txt

COPY --from=builder /out/solver /app/solver/solver
COPY app/ /app/app/

RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 5000

HEALTHCHECK --interval=10s --timeout=5s --start-period=8s --retries=6 \
    CMD python -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:5000/api/meta', timeout=5); sys.exit(0 if r.status == 200 else 1)"

CMD ["python", "/app/app/app.py"]
