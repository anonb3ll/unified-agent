"""Doctor's systemd probes live in a services-level module (task #1722).

The executor, delivery receipts and the Horizon 2 tools used to import
``tools.doctor`` (an adapter) for its service probes, three upward imports in
the layer map. The probes now live in ``unified_agent.service_probes``.
``tools.doctor`` re-exports every moved name, and a patch made through either
module reaches every caller, so tests that patch ``doctor._service_env`` keep
faking the probe the moved code reads.
"""

from __future__ import annotations

import plistlib

import pytest

from unified_agent import hub_client, service_probes, tool_surface
from unified_agent.dispatch import receipt
from unified_agent.executor import daemon
from unified_agent.tools import doctor, horizon2

_HUB = service_probes._SERVICE_UNITS["hub_service"]


@pytest.mark.parametrize("name", service_probes.DOCTOR_REEXPORTS)
def test_doctor_reexports_every_moved_name(name):
    assert getattr(doctor, name) is getattr(service_probes, name)


def test_patch_through_doctor_reaches_the_probe_module(monkeypatch):
    original = service_probes._service_env
    monkeypatch.setattr(doctor, "_service_env", lambda unit: {"UA_X": unit})

    assert service_probes.connector_secret_environment() == ({"UA_X": _HUB}, True)
    assert horizon2.service_probes.connector_secret_environment()[0] == {"UA_X": _HUB}

    monkeypatch.undo()
    assert service_probes._service_env is original
    assert doctor._service_env is original


def test_patch_on_the_probe_module_reaches_doctor_callers(monkeypatch):
    monkeypatch.setattr(service_probes, "_service_env", lambda unit: {"UA_DEPLOYMENT_MODE": "x"})

    assert doctor._hub_setting("UA_DEPLOYMENT_MODE") == ("x", True)


@pytest.mark.parametrize("name", service_probes.DOCTOR_REEXPORTS)
def test_patch_on_the_probe_module_is_read_through_doctor(monkeypatch, name):
    """A direct read of a re-export sees a patch made on ``service_probes``."""
    original = getattr(service_probes, name)
    fake = object()
    # A nested context: undoing it must not also undo conftest's own patches.
    with monkeypatch.context() as patch:
        patch.setattr(service_probes, name, fake)

        assert getattr(doctor, name) is fake
        assert vars(doctor)[name] is fake, "doctor's own bare-name callers see it too"

    assert getattr(doctor, name) is original
    assert getattr(service_probes, name) is original


def test_service_env_patched_on_the_probe_module_answers_direct_doctor_calls(monkeypatch):
    monkeypatch.setattr(service_probes, "_service_env", lambda unit: {"UA_X": "new"})

    assert service_probes.connector_secret_environment() == ({"UA_X": "new"}, True)
    assert doctor._service_env(_HUB) == {"UA_X": "new"}


def test_unit_property_patch_through_doctor_reaches_service_env(monkeypatch):
    monkeypatch.setattr(doctor, "_unit_property", lambda unit, prop: "UA_A=1" if prop else None)
    monkeypatch.setattr(doctor, "_unit_environment_files", lambda unit: [])

    assert service_probes._service_env(_HUB) == {"UA_A": "1"}


def test_receipt_reads_executor_auth_from_the_probe_module(monkeypatch):
    monkeypatch.setattr(
        service_probes,
        "_active_executor_check",
        lambda: {"status": "LIVE", "detail": "x: active, probe_process=separate"},
    )

    assert receipt._executor_auth_proof() == {
        "status": "LIVE",
        "authenticated": True,
        "probe_process": "separate",
    }


def test_executor_fallback_runs_system_doctor_through_the_tool_surface(monkeypatch):
    seen = []

    def fake_system_doctor(**kwargs):
        seen.append(kwargs)
        return {"checks": [], "via": "tool_surface"}

    monkeypatch.setitem(tool_surface.REGISTERED_TOOLS, "system_doctor", fake_system_doctor)
    client = daemon.HubClient(
        agent_label="Executor_Test", hub_url="http://127.0.0.1:9/mcp", bearer_token="t"
    )

    assert client._direct_tool_fallback("system_doctor", {}) == {
        "checks": [],
        "via": "tool_surface",
    }
    assert seen == [{}]


def test_hub_auth_probe_uses_the_transport_client_without_fallback(monkeypatch):
    seen = []

    def fake_ping(self):
        seen.append((isinstance(self, hub_client.HubClient), self.allow_fallback))

    monkeypatch.setattr(hub_client.HubClient, "ping", fake_ping)

    ok, detail = service_probes._hub_auth_probe("http://127.0.0.1:9/mcp", "tok", 0.1)

    assert ok, detail
    assert seen == [(True, False)]


def test_executor_client_adds_only_the_fallback_to_the_probed_transport():
    """The probe builds ``hub_client.HubClient``; the executor's subclass must
    not change the request, or the probe would vouch for a different path."""
    own = {
        name
        for name in vars(daemon.HubClient)
        if not (name.startswith("__") and name.endswith("__"))
    }
    assert own == {"_direct_tool_fallback"}
    assert daemon.HubClient.__bases__ == (hub_client.HubClient,)


def test_unit_check_designed_exit_policy_stays_with_doctor(monkeypatch):
    """Doctor's timer exit-code tables apply only through doctor's wrapper."""
    monkeypatch.setattr(
        service_probes,
        "_service_probe",
        lambda unit, timeout: {
            "LoadState": "loaded",
            "ActiveState": "inactive",
            "LastExitCode": "1",
        },
    )
    monkeypatch.setattr(doctor, "_steward_audit_gate_tripped", lambda: True)
    monkeypatch.setitem(
        doctor._TIMER_DESIGNED_EXIT_EVIDENCE,
        "steward_audit_cron",
        {"1": lambda: True},
    )
    unit = doctor._TIMER_UNITS["steward_audit_cron"]

    assert doctor._unit_check("steward_audit_cron", unit)["status"] == "DEGRADED"
    assert service_probes._unit_check("steward_audit_cron", unit)["status"] == "MISCONFIGURED"


@pytest.mark.parametrize("root", ["<array/>", "<string>fixture</string>", "<true/>", ""])
def test_moved_probe_preserves_main_non_mapping_plist_guard(tmp_path, monkeypatch, root):
    path = tmp_path / "fixture.plist"
    path.write_text('<?xml version="1.0"?><plist version="1.0">' + root + "</plist>")
    monkeypatch.setattr(service_probes, "_mac_launchagent_plist", lambda unit: path)
    assert service_probes._mac_launchagent_environment_layers("fixture.service") == ({}, {}, False)


def test_valid_launchagent_layers_survive_the_move(tmp_path, monkeypatch):
    import plistlib

    path = tmp_path / "fixture.plist"
    path.write_bytes(
        plistlib.dumps(
            {
                "EnvironmentVariables": {"UA_FIXTURE": "ok"},
                "ProgramArguments": ["/usr/bin/fixture-launcher"],
            }
        )
    )
    monkeypatch.setattr(service_probes, "_mac_launchagent_plist", lambda unit: path)
    assert service_probes._mac_launchagent_environment_layers("fixture.service") == (
        {"UA_FIXTURE": "ok"},
        {},
        True,
    )


class TestDarwinExecutorEnv:
    @staticmethod
    def _executor_launchagent(
        monkeypatch,
        tmp_path,
        *,
        env_file_text=None,
        launcher_text=None,
        plist_env=None,
    ):
        """A LaunchAgent plist whose ProgramArguments delegate to a .sh launcher."""
        home = tmp_path / "home"
        launch_agents = home / "Library" / "LaunchAgents"
        launch_agents.mkdir(parents=True)
        launcher = tmp_path / "run-executor-agy.sh"
        if launcher_text is not None:
            launcher.write_text(launcher_text)
        plist = launch_agents / "com.unified-agent.executor-agy.plist"
        with plist.open("wb") as fh:
            plistlib.dump(
                {
                    "Label": "com.unified-agent.executor-agy",
                    "EnvironmentVariables": plist_env or {},
                    "ProgramArguments": [str(launcher)],
                },
                fh,
            )
        files = []
        if env_file_text is not None:
            env_file = tmp_path / "executor.env"
            env_file.write_text(env_file_text)
            files.append(env_file)
        monkeypatch.setattr(doctor, "_mac_home", lambda: home)
        monkeypatch.setattr(doctor.sys, "platform", "darwin")
        monkeypatch.setattr(doctor, "_unit_property", lambda unit, prop: None)
        monkeypatch.setattr(doctor, "_unit_environment_files", lambda unit: files)

    def test_service_env_layers_plist_env_files_then_launcher_exports(self, monkeypatch, tmp_path):
        self._executor_launchagent(
            monkeypatch,
            tmp_path,
            plist_env={"UA_PLIST_ONLY": "plist", "UA_OVERLAP": "plist"},
            env_file_text="UA_OVERLAP=env-file\nUA_EXECUTOR_AGENT=env_file_agent\n",
            launcher_text="#!/bin/sh\nexport UA_EXECUTOR_AGENT=server_agent3\n",
        )
        env = doctor._service_env("unified-agent-executor.service")
        assert env["UA_PLIST_ONLY"] == "plist"
        assert env["UA_OVERLAP"] == "env-file"
        assert env["UA_EXECUTOR_AGENT"] == "server_agent3"

    def test_shell_comments_in_executor_env(self, monkeypatch, tmp_path):
        self._executor_launchagent(
            monkeypatch,
            tmp_path,
            env_file_text=(
                "UA_HTTP_HUB_URL=http://localhost:8765/mcp # hub's URL\n"
                "QUOTED='a # b'\t# comment\n"
                "FRAGMENT=abc#def # comment\n"
                "ESCAPED=a\\ #b # comment\n"
                "EMPTY= # comment\n"
                "LITERAL=#value\n"
            ),
            launcher_text="#!/bin/sh\n",
        )
        assert doctor._service_env("unified-agent-executor.service") == {
            "UA_HTTP_HUB_URL": "http://localhost:8765/mcp",
            "QUOTED": "a # b",
            "FRAGMENT": "abc#def",
            "ESCAPED": "a #b",
            "EMPTY": "",
            "LITERAL": "#value",
        }

    def test_systemd_env_keeps_inline_hash(self, monkeypatch, tmp_path):
        path = tmp_path / "executor.env"
        path.write_text("LABEL=value # literal\n")
        monkeypatch.setattr(doctor.sys, "platform", "linux")
        monkeypatch.setattr(doctor, "_unit_property", lambda unit, prop: "")
        monkeypatch.setattr(doctor, "_unit_environment_files", lambda unit: [path])
        assert doctor._service_env("unified-agent-executor.service") == {"LABEL": "value # literal"}

    def test_active_executor_check_uses_agent_from_delegated_launcher(self, monkeypatch, tmp_path):
        """Task #1233: the Mac executor's identity lives in the repo launcher
        the plist delegates to, not in any env file — the doctor must read it."""
        self._executor_launchagent(
            monkeypatch,
            tmp_path,
            env_file_text="UA_EXECUTOR_TOKEN=tok-mac\n",
            launcher_text="#!/bin/sh\nexport UA_EXECUTOR_AGENT=server_agent3\n",
        )
        monkeypatch.delenv("UA_EXECUTOR_AGENT", raising=False)
        monkeypatch.delenv("UA_EXECUTOR_TOKEN", raising=False)
        monkeypatch.delenv("UA_AGENT_BEARER_TOKEN", raising=False)
        monkeypatch.delenv("UA_AGENT_TOKENS", raising=False)
        monkeypatch.setattr(
            doctor,
            "_service_probe",
            lambda unit, timeout: {"LoadState": "loaded", "ActiveState": "active"},
        )
        seen = []
        monkeypatch.setattr(
            doctor.config,
            "http_hub_url",
            lambda agent, explicit=None: seen.append(agent) or "http://127.0.0.1:8765/mcp",
        )
        monkeypatch.setattr(doctor, "_hub_auth_probe", lambda url, token, timeout: (True, "ok"))

        res = doctor._active_executor_check()

        assert res["status"] == "LIVE"
        assert seen == ["server_agent3"]

    def test_missing_delegated_launcher_makes_agent_label_undetermined(self, monkeypatch, tmp_path):
        """The plist exists but its .sh launcher is unreadable — 'cannot tell',
        not 'unset'."""
        self._executor_launchagent(
            monkeypatch,
            tmp_path,
            env_file_text="UA_EXECUTOR_TOKEN=tok-mac\n",
            launcher_text=None,
        )
        monkeypatch.delenv("UA_EXECUTOR_AGENT", raising=False)
        monkeypatch.setattr(
            doctor,
            "_service_probe",
            lambda unit, timeout: {"LoadState": "loaded", "ActiveState": "active"},
        )

        res = doctor._active_executor_check()

        assert res["status"] == "UNKNOWN"
        assert "cannot determine UA_EXECUTOR_AGENT" in res["detail"]

    def test_dynamic_agent_export_makes_label_undetermined(self, monkeypatch, tmp_path):
        """An export the launcher does not pin literally (a ${...} expansion)
        cannot be known by inspection — report 'cannot tell', not 'unset'."""
        self._executor_launchagent(
            monkeypatch,
            tmp_path,
            env_file_text="UA_EXECUTOR_TOKEN=tok-mac\n",
            launcher_text='#!/bin/sh\nexport UA_EXECUTOR_AGENT="${UA_EXECUTOR_AGENT:-server_agent3}"\n',
        )
        monkeypatch.delenv("UA_EXECUTOR_AGENT", raising=False)
        monkeypatch.setattr(
            doctor,
            "_service_probe",
            lambda unit, timeout: {"LoadState": "loaded", "ActiveState": "active"},
        )

        res = doctor._active_executor_check()

        assert res["status"] == "UNKNOWN"
        assert "cannot determine UA_EXECUTOR_AGENT" in res["detail"]

    def test_service_env_reads_launchagent_file_when_systemctl_absent(self, monkeypatch, tmp_path):
        env_file = tmp_path / "executor.env"
        env_file.write_text("UA_EXECUTOR_TOKEN=tok-mac\n")
        monkeypatch.setattr(doctor.sys, "platform", "darwin")
        monkeypatch.setattr(doctor, "_unit_property", lambda unit, prop: None)
        monkeypatch.setattr(doctor, "_unit_environment_files", lambda unit: [env_file])
        env = doctor._service_env("unified-agent-executor.service")
        assert env is not None
        assert env["UA_EXECUTOR_TOKEN"] == "tok-mac"

    @pytest.mark.parametrize(
        "body",
        [
            b"<plist/>",
            b'<plist version="1.0"><array/></plist>',
            b'<plist version="1.0"><string>x</string></plist>',
        ],
    )
    def test_non_dict_plist_root_is_an_empty_undetermined_layer(self, monkeypatch, tmp_path, body):
        """Task #1803: a plist whose root is not a dict (``<plist/>`` loads as
        None) used to raise AttributeError out of every _service_env caller.
        It is read like an unparseable plist: an empty layer, 'cannot tell'."""
        home = tmp_path / "home"
        agents = home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        (agents / "com.unified-agent.executor-agy.plist").write_bytes(body)
        env_file = tmp_path / "executor.env"
        env_file.write_text("UA_EXECUTOR_TOKEN=tok-mac\n")
        monkeypatch.setattr(doctor, "_mac_home", lambda: home)
        monkeypatch.setattr(doctor.sys, "platform", "darwin")
        monkeypatch.setattr(doctor, "_unit_property", lambda unit, prop: None)
        monkeypatch.setattr(doctor, "_unit_environment_files", lambda unit: [env_file])

        layers = doctor._mac_launchagent_environment_layers("unified-agent-executor.service")

        assert layers == ({}, {}, False)
        assert doctor._service_env("unified-agent-executor.service") is None

    def test_unit_check_names_the_launchagent(self, monkeypatch):
        monkeypatch.setattr(doctor.sys, "platform", "darwin")
        monkeypatch.setattr(
            doctor,
            "_service_probe",
            lambda unit, timeout: {"LoadState": "loaded", "ActiveState": "active"},
        )
        res = doctor._unit_check("active_executor_service", "unified-agent-executor.service")
        assert res["status"] == "LIVE"
        assert "com.unified-agent.executor-agy" in res["detail"]
