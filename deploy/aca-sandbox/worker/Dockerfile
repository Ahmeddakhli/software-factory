# Build context: repository root.
# Runtime supervisor is a dedicated non-root account. Privileged helper binaries
# live in a root-owned directory inaccessible to project UID/GID 65534.

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

COPY src/software_factory /usr/local/lib/python3.12/site-packages/software_factory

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
       libcap2-bin \
       nodejs \
       npm \
       passwd \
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

RUN groupadd --gid 10001 sfsupervisor \
    && groupadd --gid 10002 sfproject \
    && useradd --uid 10001 --gid 10001 --groups sfproject --home-dir /home/sfsupervisor --create-home --shell /usr/sbin/nologin sfsupervisor \
    && install -d -o root -g sfsupervisor -m 0750 /opt/software-factory/supervisor \
    && install -o root -g sfsupervisor -m 0750 /usr/bin/setpriv /opt/software-factory/supervisor/setpriv \
    && install -o root -g sfsupervisor -m 0750 /usr/bin/pkill /opt/software-factory/supervisor/pkill \
    && install -o root -g sfsupervisor -m 0750 /usr/bin/chown /opt/software-factory/supervisor/chown \
    && setcap cap_setuid,cap_setgid=ep /opt/software-factory/supervisor/setpriv \
    && setcap cap_kill=ep /opt/software-factory/supervisor/pkill \
    && setcap cap_chown=ep /opt/software-factory/supervisor/chown \
    && install -d -o sfsupervisor -g sfproject -m 0700 /run/sf-private \
    && install -d -o sfsupervisor -g sfproject -m 2770 /workspace \
    && install -d -o nobody -g sfproject -m 0700 /tmp/sf-nobody-home \
    && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
    && test -z "$(find / -xdev -type f -perm /6000 -print -quit)" \
    && test "$(id -u sfsupervisor)" = "10001" \
    && test "$(id -u nobody)" = "65534" \
    && test "$(getent group sfproject | cut -d: -f3)" = "10002" \
    && getcap /opt/software-factory/supervisor/setpriv | grep -q cap_setuid \
    && getcap /opt/software-factory/supervisor/setpriv | grep -q cap_setgid \
    && getcap /opt/software-factory/supervisor/pkill | grep -q cap_kill \
    && getcap /opt/software-factory/supervisor/chown | grep -q cap_chown \
    && test -x /opt/software-factory/supervisor/setpriv \
    && test -x /opt/software-factory/supervisor/pkill \
    && test -x /opt/software-factory/supervisor/chown \
    && command -v prlimit >/dev/null \
    && command -v timeout >/dev/null \
    && command -v php >/dev/null \
    && command -v composer >/dev/null \
    && command -v node >/dev/null \
    && command -v npm >/dev/null \
    && command -v git >/dev/null \
    && ! command -v sudo >/dev/null 2>&1 \
    && python -I -c "import software_factory.workspace_extract, software_factory.workspace, software_factory.artifacts" \
    && setpriv --reuid=10001 --regid=10001 --groups=10001,10002 -- /opt/software-factory/supervisor/setpriv --reuid=65534 --regid=10002 --clear-groups --no-new-privs -- env -i HOME=/tmp/sf-nobody-home USER=nobody LOGNAME=nobody PATH=/usr/local/bin:/usr/bin:/bin /usr/local/bin/python3 -I -c "import os; s=open('/proc/self/status').read().splitlines(); n=next(x.split()[1] for x in s if x.startswith('NoNewPrivs:')); c={x.split()[0]:int(x.split()[1],16) for x in s if x.startswith(('CapEff:','CapPrm:'))}; assert os.geteuid()==65534 and os.getegid()==10002 and n=='1' and c.get('CapEff:')==0 and c.get('CapPrm:')==0" \
    && setpriv --reuid=10001 --regid=10001 --groups=10001,10002 -- /opt/software-factory/supervisor/setpriv --reuid=65534 --regid=10002 --clear-groups --no-new-privs -- env -i HOME=/tmp/sf-nobody-home USER=nobody LOGNAME=nobody PATH=/usr/local/bin:/usr/bin:/bin /bin/bash -c 'test ! -x /opt/software-factory/supervisor/setpriv && test ! -x /opt/software-factory/supervisor/pkill && test ! -x /opt/software-factory/supervisor/chown'

USER sfsupervisor
ENV HOME=/home/sfsupervisor
WORKDIR /workspace
CMD ["python3", "-c", "import time; time.sleep(600)"]
