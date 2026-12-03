from pathlib import Path


def test_aca_worker_image_separates_trusted_root_helpers_from_project_user():
    dockerfile = Path("deploy/aca-sandbox/worker/Dockerfile").read_text(encoding="utf-8")

    assert "FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64" in dockerfile
    assert "groupadd --gid 10001 sfproject" in dockerfile
    assert "useradd --uid 10001 --gid 10001" in dockerfile
    assert "--home-dir /home/sfproject" in dockerfile
    assert "chmod 0700 /home/sfproject /root" in dockerfile
    assert "install -d -o sfproject -g sfproject -m 0700 /home/sfproject/.tmp" in dockerfile
    assert "find / -xdev -type f -perm /6000 -exec chmod a-s {} +" in dockerfile
    assert "test -z \"$(find / -xdev -type f -perm /6000 -print -quit)\"" in dockerfile
    assert "setpriv --no-new-privs --bounding-set=-all --inh-caps=-all --ambient-caps=-all" in dockerfile
    assert "USER root" in dockerfile
    assert "sudo" not in dockerfile.split("&& apt-get install", 1)[1].split("&& rm -rf", 1)[0]
    assert "EXPOSE " not in dockerfile
