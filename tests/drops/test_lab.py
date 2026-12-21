import json

import pytest

from mechubbench.drops import lab
from mechubbench.drops.lab import BENCH_GUESTS, LabRefused


class FakeCluster:
    """Fake ssh: serves pvesh JSON, records qm/pct commands, flips status on start."""

    def __init__(self, overrides=None, running=()):
        self.cmds = []
        self.items = {}
        for vmid in BENCH_GUESTS:
            self.items[vmid] = {
                "vmid": vmid,
                "name": f"g{vmid}",
                "type": "qemu" if vmid in (624, 632) else "lxc",
                "node": "pve2" if vmid == 611 else "pve3",
                "status": "running" if vmid in running else "stopped",
                "tags": "bench;disposable",
            }
        for vmid, changes in (overrides or {}).items():
            if changes is None:
                del self.items[vmid]
            else:
                self.items[vmid].update(changes)

    def __call__(self, host, argv):
        self.cmds.append((host, argv))
        if argv[0] == "pvesh":
            return json.dumps(list(self.items.values()))
        verb, vmid = argv[1], int(argv[2])
        self.items[vmid]["status"] = "running" if verb == "start" else "stopped"
        return ""

    def actions(self):
        return [(h, a) for h, a in self.cmds if a[0] != "pvesh"]


class StuckCluster(FakeCluster):
    """Starts of `stuck` guests are accepted but the guest never runs."""

    def __init__(self, stuck, **kwargs):
        super().__init__(**kwargs)
        self.stuck = stuck

    def __call__(self, host, argv):
        if argv[0] != "pvesh" and argv[1] == "start" and int(argv[2]) in self.stuck:
            self.cmds.append((host, argv))
            return ""
        return super().__call__(host, argv)


@pytest.mark.parametrize(
    "override",
    [
        {"tags": "protected;test"},
        {"tags": "disposable; protected"},
        {"tags": "Disposable,PROTECTED"},
        {"type": "vm"},
        {"tags": "disposable;protected"},
        {"tags": "bench"},
        {"tags": None},
        None,  # missing from the cluster
    ],
)
def test_refuses_protected_or_untagged(override):
    cluster = FakeCluster({633: override})
    with pytest.raises(LabRefused):
        lab.power_up(cluster, sleep=lambda s: None)
    assert cluster.actions() == []


def test_starts_only_stopped_guests_on_their_own_node():
    cluster = FakeCluster(running=(634,))
    prior = lab.power_up(cluster, sleep=lambda s: None)
    assert prior[634] == "running" and prior[611] == "stopped"
    assert sorted(cluster.actions()) == sorted(
        [
            ("pve2.mechub.org", ["pct", "start", "611"]),
            ("pve3.mechub.org", ["qm", "start", "624"]),
            ("pve3.mechub.org", ["qm", "start", "632"]),
            ("pve3.mechub.org", ["pct", "start", "633"]),
            ("pve3.mechub.org", ["pct", "start", "635"]),
        ]
    )


def test_power_up_times_out_when_guest_never_runs():
    cluster = StuckCluster(stuck=(632,))
    now = [0.0]
    with pytest.raises(TimeoutError) as info:
        lab.power_up(
            cluster,
            sleep=lambda s: now.__setitem__(0, now[0] + s),
            clock=lambda: now[0],
        )
    assert info.value.prior[611] == "stopped"
    shutdowns = [a for a in cluster.actions() if a[1][1] == "shutdown"]
    assert ("pve2.mechub.org", ["pct", "shutdown", "611"]) in shutdowns


def test_restore_power_stops_only_what_it_started():
    cluster = FakeCluster(running=(634, 611, 624, 632, 633, 635))
    prior = {611: "stopped", 632: "running", 633: "stopped", 634: "running"}
    lab.restore_power(prior, cluster)
    assert cluster.actions() == [
        ("pve2.mechub.org", ["pct", "shutdown", "611"]),
        ("pve3.mechub.org", ["pct", "shutdown", "633"]),
    ]


def test_restore_power_per_guest_check_and_aggregate_error():
    cluster = FakeCluster(
        {611: {"tags": "protected"}}, running=(611, 624, 632, 633, 634, 635)
    )
    prior = {611: "stopped", 632: "stopped", 633: "stopped"}
    with pytest.raises(LabRefused, match="611"):
        lab.restore_power(prior, cluster)
    assert cluster.actions() == [
        ("pve3.mechub.org", ["qm", "shutdown", "632"]),
        ("pve3.mechub.org", ["pct", "shutdown", "633"]),
    ]


def test_restore_power_accepts_string_keys_and_reports_bad_ones():
    cluster = FakeCluster(running=(611, 633))
    with pytest.raises(LabRefused) as info:
        prior = {"611": "stopped", "abc": "stopped", "999": "stopped"}
        lab.restore_power(prior, cluster)
    assert "abc" in str(info.value) and "999" in str(info.value)
    assert cluster.actions() == [("pve2.mechub.org", ["pct", "shutdown", "611"])]


class FakeMCP:
    def __init__(self, fingerprints, probe_error=None):
        self.fingerprints, self.probe_error = fingerprints, probe_error

    def call_tool(self, name, args, truncate=True):
        if name == "get_router_list":
            if self.probe_error:
                raise self.probe_error
            return []
        return {"fingerprint": self.fingerprints[args["router_name"]]}


def test_lab_healthy_reports_golden_drift(monkeypatch):
    monkeypatch.setattr(lab, "check_golden", lambda m, i, g: ["r2"])
    assert lab.lab_healthy(FakeMCP({}), [], {}) == ["golden drift: r2"]
    monkeypatch.setattr(lab, "check_golden", lambda m, i, g: [])
    assert lab.lab_healthy(FakeMCP({}), [], {}) == []


def test_lab_healthy_never_raises(monkeypatch):
    def boom(*args):
        raise RuntimeError("down")

    monkeypatch.setattr(lab, "check_golden", boom)
    problems = lab.lab_healthy(FakeMCP({}, probe_error=ValueError("x")), [], {})
    assert len(problems) == 2


def test_wait_for_mcp_retries_then_times_out():
    now = [0.0]
    def sleep(seconds):
        now[0] += seconds

    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise OSError("booting")

    lab.wait_for_mcp(flaky, sleep, lambda: now[0])
    assert len(attempts) == 3
    with pytest.raises(TimeoutError):
        lab.wait_for_mcp(lambda: 1 / 0, sleep, lambda: now[0])


def test_power_up_rolls_back_on_keyboard_interrupt():
    cluster = StuckCluster(stuck=(632,))

    def interrupt(seconds):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt) as info:
        lab.power_up(cluster, sleep=interrupt)
    assert info.value.prior[611] == "stopped"
    shutdowns = [a for a in cluster.actions() if a[1][1] == "shutdown"]
    assert ("pve2.mechub.org", ["pct", "shutdown", "611"]) in shutdowns
