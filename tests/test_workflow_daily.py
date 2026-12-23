"""每天按指定分钟触发，验证校时、重启及跨时区日期。"""

from datetime import UTC, datetime

import pytest

from backend.contracts.workflows.entries import graph_entries
from backend.service.application.workflows.worker.daily import DailySchedule
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)
from tests.test_workflow_entry_delivery import _branches


def _daily(at="08:00", offset="+08:00"):
    graph, _ = _branches()
    node = graph.nodes[0].model_copy(update={
        "node_type_id": "core.event.daily", "parameters": {"at": at, "utc_offset": offset},
    })
    return graph_entries(graph.model_copy(update={"nodes": (node,)}))[0]


@pytest.mark.parametrize("at,offset", [
    ("08:00", "+14:01"), ("09:00", "-12:30"), ("24:00", "+00:00"), ("08:61", "+08:00"),
])
def test_invalid_clock(at, offset):
    with pytest.raises(ValueError):
        _daily(at, offset)


def test_daily_does_not_replay_after_time_change_or_restart(tmp_path):
    entry = _daily("00:00", "+05:30")
    assert entry.key == "daily:detect" and entry.offset_minutes == 330 and entry.minute == 0
    spec = {"key": entry.key, "offset_minutes": entry.offset_minutes, "minute": entry.minute}
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path))
    now = int(datetime(2026, 12, 20, 18, 29, tzinfo=UTC).timestamp() // 60)
    timer = DailySchedule(storage, "r", lambda: now)
    assert not timer.claim(spec)
    now += 1
    assert timer.claim(spec)
    assert not timer.claim(spec)
    assert not DailySchedule(storage, "r", lambda: now).claim(spec)
    now -= 1
    restored = DailySchedule(storage, "r", lambda: now)
    now += 1
    assert not restored.claim(spec)
    now += 1440
    assert not restored.claim(spec)
    now += 1439
    assert not restored.claim(spec)
    now += 1
    assert restored.claim(spec)
