from pathlib import Path


def test_aca_worker_image_has_nonroot_supervisor_and_capability_scoped_project_drop():
    dockerfile = Path("deploy/aca-sandbox/worker/Dockerfile").read_text(encoding="utf-8")
    smoke_test = Path("deploy/aca-sandbox/worker/smoke-test.sh").read_text(encoding="utf-8")

    assert "FROM python:3.12-slim-bookworm@sha256:" in dockerfile
    assert "COPY src/software_factory /usr/local/lib/python3.12/site-packages/software_factory" in dockerfile
    assert "pip install" not in dockerfile
    assert "USER sfsupervisor" in dockerfile
    assert "USER root" not in dockerfile
    assert "groupadd --gid 10001 sfsupervisor" in dockerfile
    assert "groupadd --gid 10002 sfproject" in dockerfile
    assert "useradd --uid 10001 --gid 10001 --groups sfproject" in dockerfile
    assert "install -d -o root -g sfsupervisor -m 0750 /opt/software-factory/supervisor" in dockerfile
    assert "setcap cap_setuid,cap_setgid=ep" in dockerfile
    assert "setcap cap_kill=ep" in dockerfile
    assert "setcap cap_chown=ep" in dockerfile
    assert "--reuid=65534 --regid=10002 --clear-groups --no-new-privs" in dockerfile
    assert "CapEff:" in dockerfile
    assert "CapPrm:" in dockerfile
    assert "NoNewPrivs:" in dockerfile
    assert "find / -xdev -type f -perm /6000 -exec chmod a-s {} +" in dockerfile
    assert "test -z \"$(find / -xdev -type f -perm /6000 -print -quit)\"" in dockerfile
    assert "composer" in dockerfile
    assert "php-cli" in dockerfile
    assert "nodejs" in dockerfile
    assert "npm" in dockerfile
    assert "git" in dockerfile
    assert "procps" in dockerfile
    assert "util-linux" in dockerfile
    assert "sudo" not in dockerfile.split("apt-get install -y --no-install-recommends", 1)[1].split("&& rm -rf", 1)[0]
    assert "EXPOSE " not in dockerfile
    assert "test \"$(id -u)\" = \"10001\"" in smoke_test
    assert "getcap \"$SUPERVISOR_SETPRIV\" | grep -q 'cap_setuid'" in smoke_test
    assert "getcap \"$SUPERVISOR_SETPRIV\" | grep -q 'cap_setgid'" in smoke_test
    assert "NoNewPrivs:" in smoke_test
    assert "CapEff:" in smoke_test
    assert "CapPrm:" in smoke_test
    assert "[[ ! -r /run/sf-private ]]" in smoke_test
    assert "[[ ! -x /opt/software-factory/supervisor/setpriv ]]" in smoke_test
    assert "chmod 2770" not in smoke_test
    assert "test " not in smoke_test
    assert "project-supervisor" in smoke_test
