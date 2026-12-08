from pathlib import Path

from pydantic import BaseModel, Field

from galguess_data.resources import MANIFEST_URL


class Config(BaseModel):
    galguess_data_dir: Path = Path("data/galguess")
    galguess_resource_manifest_url: str = MANIFEST_URL
    galguess_timeout: float = Field(default=60, gt=0, le=600)
    galguess_selection_timeout: float = Field(default=30, gt=0, le=600)
    galguess_max_guesses: int = Field(default=5, ge=1, le=20)
    galguess_blur_radius: float = Field(default=12, gt=0, le=100)
    galguess_send_timeout: float = Field(default=15, gt=0, le=60)
    galguess_summary_length: int = Field(default=800, ge=1, le=3000)
