from contextlib import closing
from pathlib import Path

import pytest

from dokimos.core.models import Finding
from dokimos.store import db, findings


def test_conflicts_preserve_notification(tmp_path: Path) -> None:
    with closing(db.connect(tmp_path / "state.db")) as conn:

        def notification(ticket: str, symptom: str) -> str:
            return findings.add_finding(conn, Finding("/alerts", "Missing", symptom, ticket_key=ticket))

        key = notification("ALERT-1", "Silent")
        original = findings.finding_detail(conn, key, 1)
        for ticket, symptom in [("BILL-1", "Silent"), ("ALERT-1", "Slow")]:
            with pytest.raises(ValueError, match="conflict"):
                notification(ticket, symptom)
        assert findings.finding_detail(conn, key, 1) == original and len(findings.list_findings(conn)) == 1
