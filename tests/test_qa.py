from qa import score


def test_wrong_explanation() -> None:
    result = score(
        {"page": ["/map"], "path": ["/map FleetMap DeviceDetails"]},
        {"page": ["/map"], "path": ["/map Status DeviceDetails"]},
    )
    assert result["page"]["recall"] == [1, 1]
    assert result["path"]["precision"] == [0, 1]


def test_unmeasured_is_unknown() -> None:
    from benchmark_knowledge import distribution

    assert distribution([]) == {"n": 0, "p50": None, "p95": None, "p99": None}
