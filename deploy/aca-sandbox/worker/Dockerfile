# Build context: repository root.
# The runtime image is non-root by default; all project code and helpers run
# as sfproject (UID/GID 10001) with no-new-privileges and no capabilities.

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
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       build-essential \
       ca-certificates \
       composer \
       git \
       libffi-dev \
       libpq-dev \
       libssl-dev \
       libsqlite3-dev \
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
       unzip \
       util-linux \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /wheels /wheels

RUN python -m pip install --only-binary=:all: --no-cache-dir --no-deps /wheels/software_factory-0.1.0-py3-none-any.whl \
    && groupadd --gid 10001 sfproject \
    && useradd --uid 10001 --gid 10001 --create-home \
       --home-dir /home/sfproject --shell /usr/sbin/nologin sfproject \
    && install -d -o sfproject -g sfproject -m 0700 /home/sfproject/.tmp \
    && chmod 0700 /home/sfproject /root \
    && install -d -o sfproject -g sfproject -m 0700 /workspace \
    && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
    && test -x /usr/bin/setpriv \
    && test -x /usr/bin/timeout \
    && ! command -v sudo \
    && test -z "$(find / -xdev -type f -perm /6000 -print -quit)" \
    && python -I -c "import software_factory.workspace_extract, software_factory.workspace, software_factory.artifacts" \
    && setpriv --no-new-privs --bounding-set=-all --inh-caps=-all --ambient-caps=-all \
       --reuid=10001 --regid=10001 --clear-groups -- env -i \
       HOME=/home/sfproject USER=sfproject LOGNAME=sfproject \
       PATH=/usr/local/bin:/usr/bin:/bin /usr/bin/id -u | grep -qx 10001

USER sfproject
WORKDIR /workspace

RUN setpriv --no-new-privs -- /usr/local/bin/python3 -I -c \
    "import os; s=open('/proc/self/status').read().splitlines(); c={x.split()[0]:int(x.split()[1],16) for x in s if x.startswith(('CapEff:','CapPrm:'))}; n=next(x.split()[1] for x in s if x.startswith('NoNewPrivs:')); assert os.geteuid()==10001 and os.getegid()==10001 and c.get('CapEff:')==0 and c.get('CapPrm:')==0 and n=='1'"

# SandboxGroupClient supplies its own idle entrypoint/cmd at sandbox creation.
CMD ["python3", "-c", "import time; time.sleep(600)"]
