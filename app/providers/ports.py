from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class EmailMessage:
    to_email: str
    to_name: str
    subject: str
    text: str


class EmailProvider(Protocol):
    def send(self, message: EmailMessage) -> None: ...
