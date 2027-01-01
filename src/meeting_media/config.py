import tomllib
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    environment: Literal["development", "production", "fixtures"]
    session_id: Literal[3]
    primary_asr: Literal["elevenlabs"] = "elevenlabs"
    reference_base: str | None = None
    reference_minutes: PositiveInt = 20
    pre_session_start: date
    nonstanding_codes: tuple[str, ...]
    max_pages: PositiveInt = 50
    max_attempts: PositiveInt = 5
    interval_seconds: float = Field(default=0.5, gt=0, le=30)

    def check(self, day: date, session: int):
        if (
            self.environment == "fixtures"
            and session == 2
            and date(2025, 2, 18) <= day <= date(2025, 2, 21)
        ):
            return
        if session != 3 or day < max(self.pre_session_start, date(2026, 1, 1)) or day.year > 2027:
            raise ValueError("outside configured coverage")

    @property
    def root(self):
        return Path(".state") / self.environment

    @classmethod
    def read(cls, path: Path):
        return cls.model_validate(tomllib.loads(path.read_text()))
