from __future__ import annotations
import os
from dataclasses import dataclass
from dotenv import load_dotenv

DEFAULT_BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"


@dataclass(frozen=True)
class Config:
    api_key: str
    base_url: str = DEFAULT_BASE_URL
    db_path: str = "hotel.db"
    max_rps: float = 5.0
    timeout: float = 10.0
    mode: str = "practice"  # "final" requires explicit confirmation

    @classmethod
    def load(cls, mode: str = "practice", final_confirmed: bool = False) -> "Config":
        load_dotenv()
        if mode == "final":
            if not final_confirmed:
                raise PermissionError("Final mode requires explicit confirmation.")
            key = os.getenv("FINAL_API_KEY", "")
        else:
            key = os.getenv("API_KEY", "")
        if not key:
            raise ValueError(f"No API key configured for {mode} mode.")
        return cls(api_key=key, base_url=os.getenv("API_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
                   db_path=os.getenv("DB_PATH", f"hotel_{mode}.db"), mode=mode)
