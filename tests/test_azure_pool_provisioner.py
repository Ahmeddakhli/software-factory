import os
from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "azure" / "provision_code_interpreter_pool.sh"
SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
USER_ID = "11111111-1111-1111-1111-111111111111"
ENDPOINT = (
    "https://uaenorth.dynamicsessions.io/subscriptions/"
    f"{SUBSCRIPTION}/resourceGroups/rg-software-factory-sandbox/"
    "sessionPools/sfpythonpool"
)


def fake_tools(tmp_path, *, verify_fails=False, canary_fails=False):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "commands.log"
    az = bindir / "az"
    az.write_text(
        "#!" + sys.executable + "\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "with open(os.environ['AZ_TEST_LOG'], 'a', encoding='utf-8') as f: f.write(' '.join(args) + '\\n')\n"
        "if args[:2] == ['account', 'show']: print('" + SUBSCRIPTION + "')\n"
        "elif args[:2] == ['group', 'exists']: print('false')\n"
        "elif args[:3] == ['ad', 'signed-in-user', 'show']: print('" + USER_ID + "')\n"
        "elif args[:3] == ['role', 'assignment', 'list']: print('')\n"
        "elif args[:3] == ['role', 'assignment', 'create']: print('/roleAssignments/factory-test')\n"
        "elif args[:3] == ['containerapp', 'sessionpool', 'show']:\n"
        "  print('" + ENDPOINT + "') if '--query' in args else sys.exit(1)\n"
        "elif args[:3] == ['containerapp', 'sessionpool', 'create']: pass\n"
        "elif args[:3] == ['containerapp', 'sessionpool', 'delete']: pass\n"
        "elif args[:3] == ['role', 'assignment', 'delete']: pass\n"
        "elif args[:2] in (['extension', 'add'], ['provider', 'register'], ['group', 'create']): pass\n"
        "else: sys.exit(0)\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    sf = bindir / "sf"
    sf.write_text(
        "#!" + sys.executable + "\n"
        "import os, sys\n"
        "with open(os.environ['AZ_TEST_LOG'], 'a', encoding='utf-8') as f: f.write('SF ' + ' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.exit(1 if os.environ.get('SF_VERIFY_FAIL') == '1' or (os.environ.get('SF_CANARY_FAIL') == '1' and 'canary' in sys.argv) else 0)\n",
        encoding="utf-8",
    )
    sf.chmod(0o755)
    sleep = bindir / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    env["AZ_TEST_LOG"] = str(log)
    if verify_fails:
        env["SF_VERIFY_FAIL"] = "1"
    if canary_fails:
        env["SF_CANARY_FAIL"] = "1"
    return env, log


def test_pool_provision_script_has_valid_bash_syntax():
    result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pool_provision_script_defaults_to_no_mutation(tmp_path):
    env, log = fake_tools(tmp_path)
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "DRY RUN" in result.stdout
    calls = log.read_text(encoding="utf-8")
    assert "account show" in calls
    assert "group create" not in calls
    assert "sessionpool create" not in calls
    assert "role assignment create" not in calls


def test_pool_provision_script_applies_secure_single_session_policy(tmp_path):
    env, log = fake_tools(tmp_path)
    result = subprocess.run(["bash", str(SCRIPT), "--apply"], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "ARM policy verified" in result.stdout
    calls = log.read_text(encoding="utf-8")
    assert "containerapp sessionpool create" in calls
    assert "--container-type PythonLTS" in calls
    assert "--max-sessions 1" in calls
    assert "--network-status EgressDisabled" in calls
    assert "--ready-sessions" not in calls
    assert "--mi-system-assigned" not in calls
    assert "role assignment create" in calls
    assert "Azure ContainerApps Session Executor" in calls
    assert "SF azure-session verify-pool" in calls


def test_pool_provision_script_rolls_back_pool_and_role_if_verification_fails(tmp_path):
    env, log = fake_tools(tmp_path, verify_fails=True)
    result = subprocess.run(["bash", str(SCRIPT), "--apply"], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    calls = log.read_text(encoding="utf-8")
    assert "role assignment delete" in calls
    assert "containerapp sessionpool delete" in calls


def test_pool_provision_script_rejects_unapproved_region_before_mutation(tmp_path):
    env, log = fake_tools(tmp_path)
    result = subprocess.run(
        ["bash", str(SCRIPT), "--apply", "--location", "eastus"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "not in the approved" in result.stderr
    assert not log.exists()



def test_pool_provision_script_requires_billing_ack_before_canary(tmp_path):
    env, log = fake_tools(tmp_path)
    result = subprocess.run(
        ["bash", str(SCRIPT), "--apply", "--run-canary"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "requires --acknowledge-one-session-hour" in result.stderr
    assert not log.exists()


def test_pool_provision_script_can_run_one_shot_canary_after_arm_verification(tmp_path):
    env, log = fake_tools(tmp_path)
    result = subprocess.run(
        [
            "bash", str(SCRIPT), "--apply", "--run-canary",
            "--acknowledge-one-session-hour",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "fixed Azure canary passed" in result.stdout
    calls = log.read_text(encoding="utf-8")
    assert "SF azure-session verify-pool" in calls
    assert "SF azure-session canary" in calls
    assert "containerapp sessionpool delete" not in calls


def test_pool_provision_script_rolls_back_if_billable_canary_fails(tmp_path):
    env, log = fake_tools(tmp_path, canary_fails=True)
    result = subprocess.run(
        [
            "bash", str(SCRIPT), "--apply", "--run-canary",
            "--acknowledge-one-session-hour",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    calls = log.read_text(encoding="utf-8")
    assert "SF azure-session canary" in calls
    assert "role assignment delete" in calls
    assert "containerapp sessionpool delete" in calls
