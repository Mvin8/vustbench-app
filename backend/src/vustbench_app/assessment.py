"""Optional city-level inputs for criteria that evaluate a territory change."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    land_take_m2: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    territory_area_m2: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    expected_damage: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    reference_damage: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def paired_damage(self):
        if (self.expected_damage is None) != (self.reference_damage is None):
            raise ValueError("Ожидаемый ущерб и база сравнения должны быть указаны вместе.")
        return self
