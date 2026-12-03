# Build context: repository root.
# This image is the trusted supervisor environment inside one disposable ACA
# microVM. Only the fixed Factory supervisor runs as root. Project commands are
# launched as UID/GID 65534 (nobody) with no-new-privileges by the SDK adapter.

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
COPY requirements/worker-build.lock ./requirements/worker-build.lock

RUN python -m pip install --only-binary=:all: --no-cache-dir -r requirements/worker-build.lock \
    && python -m build --wheel --no-isolation --outdir /wheels .

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       bash \
       build-essential \
       ca-certificates \
       composer \
       coreutils \
       findutils \
       git \
       nodejs \
       npm \
       php-cli \
       php-bcmath \
       php-curl \
       php-gd \
       php-intl \
       php-mbstring \
       php-mysql \
       php-pgsql \
       php-redis \
       php-sqlite3 \
       php-xml \
       php-zip \
       pkg-config \
       procps \
       unzip \
       util-linux \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /wheels /wheels

RUN python -m pip install --only-binary=:all: --no-cache-dir --no-deps /wheels/software_factory-0.1.0-py3-none-any.whl \
    && install -d -o root -g root -m 0700 /run/sf-private \
    && install -d -o nobody -g nogroup -m 0700 /tmp/sf-nobody-home \
    && install -d -o root -g root -m 0755 /workspace \
    && chmod 0700 /root \
    && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
    && test -z "$(find / -xdev -type f -perm /6000 -print -quit)" \
    && test "$(id -u)" = "0" \
    && test "$(id -u nobody)" = "65534" \
    && test "$(id -g nobody)" = "65534" \
    && command -v prlimit >/dev/null \
    && command -v timeout >/dev/null \
    && command -v pkill >/dev/null \
    && command -v setpriv >/dev/null \
    && command -v php >/dev/null \
    && command -v composer >/dev/null \
    && command -v node >/dev/null \
    && command -v npm >/dev/null \
    && command -v git >/dev/null \
    && ! command -v sudo >/dev/null 2>&1 \
    && python -I -c "import software_factory.workspace_extract, software_factory.workspace, software_factory.artifacts" \
    && setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs -- env -i HOME=/tmp/sf-nobody-home USER=nobody LOGNAME=nobody PATH=/usr/local/bin:/usr/bin:/bin /usr/local/bin/python3 -I -c "import os; s=open('/proc/self/status').read().splitlines(); n=next(x.split()[1] for x in s if x.startswith('NoNewPrivs:')); c={x.split()[0]:int(x.split()[1],16) for x in s if x.startswith(('CapEff:','CapPrm:'))}; assert os.geteuid()==65534 and n=='1' and c.get('CapEff:')==0 and c.get('CapPrm:')==0'"

# The sandbox adapter uses a root-only trusted supervisor for fixed file
# operations. It drops project commands to nobody and sets no_new_privs.
USER root
WORKDIR /workspace
CMD ["python3", "-c", "import time; time.sleep(600)"]
