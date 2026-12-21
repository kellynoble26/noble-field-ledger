"""Items the payroll jobs pass around."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class Need:
    noticed_at: datetime
    mailbox: str
    sender: str
    subject: str
    message_date: datetime
    needed: str
    reason: str
    message_id: str

    @property
    def dedupe(self) -> str:
        return f"{self.mailbox}|{self.message_id}|{self.reason}"
