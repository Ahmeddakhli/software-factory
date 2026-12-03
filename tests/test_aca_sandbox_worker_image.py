from pathlib import Path


def test_aca_worker_image_has_root_supervisor_and_nonroot_project_execution():
    dockerfile = Path("deploy/aca-sandbox/worker/Dockerfile").read_text(encoding="utf-8")

    assert "FROM python:3.12-slim-bookworm@sha256:" in dockerfile
    assert "COPY src/software_factory /usr/local/lib/python3.12/site-packages/software_factory" in dockerfile
    assert "pip install" not in dockerfile
    assert "USER root" in dockerfile
    assert "id -u nobody" in dockerfile
    assert "id -g nobody" in dockerfile
    assert "command -v prlimit" in dockerfile
    assert "command -v timeout" in dockerfile
    assert "command -v pkill" in dockerfile
    assert "command -v setpriv" in dockerfile
    assert "setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs --" in dockerfile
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
