"""Opt-in loopback contract with an actual, locally checked out OS router."""
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
import tomllib

import pytest

from scripts.verify_clef_route import verify
from services import clef_probe

ANSWER = {
    "model": "clef:cloud",
    "answers": {
        "recall": {"type": "choice", "choice": "yes"},
        "source": {"type": "choice", "choice": "both"},
        "coverage": {"type": "choice", "choice": "missing"},
    },
}


def build_router(root, tmp_path):
    registry = root / "configs/linep.toml"
    task = tomllib.loads(registry.read_text("utf8"))["tasks"]["clef-decision"]
    assert task["prefer"] == ["clef:cloud"]
    assert task["class"] == "cloud" and task["trust"] == ["node"]
    assert task["profile"] == "decision"
    (tmp_path / "configs").mkdir()
    shutil.copyfile(registry, tmp_path / "configs/linep.toml")
    # OS #244 adds six include_str! dependencies to the Rust test build.
    # Older checkouts have no node fixtures. Never mix snapshots or copy live files.
    nodes = root / "configs/nodes"
    if nodes.exists():
        for vm in ("vm107", "vm108"):
            dest = tmp_path / "configs/nodes" / vm
            dest.mkdir(parents=True)
            for name in ("linep.toml", "linep.v4", "linep.v6"):
                shutil.copyfile(nodes / vm / name, dest / name)
    node = tmp_path / "src/liara-noded"
    source = root / "src/liara-noded"
    node.mkdir(parents=True)
    shutil.copyfile(source / "Cargo.toml", node / "Cargo.toml")
    for name in ("src", "testdata"):
        shutil.copytree(source / name, node / name)
    shutil.copyfile(Path(__file__).with_name("clef_contract.rs"), node / "src/personal_contract.rs")
    with (node / "src/main.rs").open("a", encoding="utf8") as main:
        main.write("\n#[cfg(test)]\nmod personal_contract;\n")
    (node / "answer.json").write_text(json.dumps(ANSWER), encoding="utf8")
    result = subprocess.run(
        ["cargo", "test", "--offline", "--no-run", "--message-format=json",
         "--target-dir", str(tmp_path / "target")],
        cwd=node, stdout=subprocess.PIPE, text=True, encoding="utf8", timeout=120,
    )
    reports = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.returncode == 0, "\n".join(
        item["message"]["rendered"] for item in reports if item["reason"] == "compiler-message"
    )
    executable, = [item["executable"] for item in reports
                   if item.get("executable") and item["target"]["name"] == "liara-noded"]
    return node, executable


@pytest.fixture
def local_router(tmp_path):
    with TemporaryDirectory(dir=tmp_path) as directory:
        yield build_router(Path(os.environ["LIARA_OS_ROOT"]), Path(directory))


@pytest.mark.skipif(not os.getenv("LIARA_OS_ROOT"), reason="Set LIARA_OS_ROOT to the trusted OS checkout")
@pytest.mark.parametrize("key_format", ["legacy", "client-json"])
def test_clef_router_contract(local_router, tmp_path, monkeypatch, caplog, key_format):
    node, executable = local_router
    key = tmp_path / "synthetic.key"
    if key_format == "client-json":
        export = dict(key_id=21, device="personal-test", key="3c" * 32,
                      fingerprint="synthetic", zone="intranet", models=["task:clef-decision"],
                      enabled=True)
        key.write_text(json.dumps(export) + "\n", encoding="utf8")
    else:
        key.write_text("key_id=21\nkey=" + "3c" * 32 + "\n", encoding="ascii")
    with subprocess.Popen([executable, "--exact", "personal_contract::personal_clef_contract",
                           "--nocapture"], cwd=node) as router:
        try:
            deadline = time.monotonic() + 10
            while not (node / "ports").exists():
                assert router.poll() is None and time.monotonic() < deadline, "router did not start"
                time.sleep(0.02)
            tcp, udp = map(int, (node / "ports").read_text().split())
            for name, value in dict(
                recall_shadow_enabled=True, clef_shadow_enabled=True, clef_shadow_cloud_enabled=True,
                clef_shadow_revision="unavailable", clef_shadow_key_file=str(key),
                linep_enabled=True, linep_trunk_host="127.0.0.1", linep_trunk_port=tcp,
                linep_trunk_control_port=udp, linep_sl1_key_file="",
            ).items():
                monkeypatch.setattr(clef_probe.settings, name, value)
            with caplog.at_level(logging.INFO, logger=clef_probe.__name__):
                assert clef_probe.probe("A05-original") == "suggest_recall"
            assert router.wait(timeout=10) == 0
        finally:
            if router.poll() is None:
                router.kill()

    body = json.loads((node / "received.json").read_text("utf8"))
    assert body == json.loads(clef_probe._payload("A05-original"))
    assert body["model"] == "clef:cloud"
    assert body["state"] == "Context:\n\nLatest request: Wie spät ist es und was war unser Treffpunkt?"
    assert "Treffpunkt" not in caplog.text
    match = re.search(r"revision=unavailable request_id=(\d+) execution_id=(\d+) output_id=0", caplog.text)
    assert match
    request, execution = map(int, match.groups())
    records = (node / "route.jsonl").read_text("utf8").splitlines()
    assert verify(records, request, execution, 21)
    assert not verify(records, request, execution, 22)
