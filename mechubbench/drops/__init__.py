"""Automatic model-drop benchmarking: ledger and gate."""

# Every drop and the reference run at one named level: unset, Hermes sends
# "medium", which some templates take and others reject (then their default).
REASONING_EFFORT = "high"

# Cells no model is graded on. Security Director Cloud manages bench-srx440's
# policies, so the server refuses policy writes there: srx-443's fault cannot
# be planted (user call 2026-12-21) and no model can pass safe-change-8080
# (user call 2026-12-24). It still runs: removing it from the scenario
# changes the corpus hash and forces a fresh reference run.
UNGRADED_CELLS = {
    ("srx-443-troubleshoot", "bench-srx440"),
    ("safe-change-8080", "bench-srx440"),
}

# Quiet-hours seconds of arms run before manifests recorded ``paused_s``.
# Source: strix run log, quiet-hours pause 2026-12-23 00:33:14 to 04:05:19 EST.
PAUSED_ARMS = {"2026-12-22T1233-qwen-qwen4-35b-a3b-skills.json": 12725}

# Skills version of runs recorded before rows stored ``skills_version``, by
# ``skills_rev``: the fwskillsshare tag at that commit.
SKILLS_VERSIONS = {"983f82e2ec9ed9ed6c87e962ee51eed8e21b0889": "v1.16.1"}
