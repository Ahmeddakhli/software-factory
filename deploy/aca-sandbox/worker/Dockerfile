# Build context: repository root
# This is a trusted control/worker image. Project code is always launched as
# the separate unprivileged sfproject account by AcaSandboxSDKClient.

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

WORKDIR /opt/software-factory
COPY pyproject.toml README.md ./
COPY src ./src

RUN python -m pip install --no-cache-dir . \
    && groupadd --gid 10001 sfproject \
    && useradd --uid 10001 --gid 10001 --create-home \
       --home-dir /home/sfproject --shell /usr/sbin/nologin sfproject \
    && install -d -o sfproject -g sfproject -m 0700 /home/sfproject/.tmp \
    && chmod 0700 /home/sfproject /root \
    && install -d -o root -g root -m 0755 /workspace \
    && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
    && test -x /usr/bin/setpriv \
    && test -x /usr/bin/runuser \
    && test -x /usr/bin/timeout \
    && ! command -v sudo \
    && test -z "$(find / -xdev -type f -perm /6000 -print -quit)" \
    && python -I -c "import software_factory.workspace_extract, software_factory.workspace, software_factory.artifacts" \
    && setpriv --no-new-privs --bounding-set=-all --inh-caps=-all --ambient-caps=-all \
       --reuid=10001 --regid=10001 --clear-groups -- env -i \
       HOME=/home/sfproject USER=sfproject LOGNAME=sfproject \
       PATH=/usr/local/bin:/usr/bin:/bin /usr/bin/id -u | grep -qx 10001

USER root
WORKDIR /workspace

# SandboxGroupClient supplies its own idle entrypoint/cmd at sandbox creation.
CMD ["python3", "-c", "import time; time.sleep(600)"]
