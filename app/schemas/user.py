"""User-facing schemas.

Field names are camelCase on the wire to match the Flutter models in
App/mycents_app/lib/models/, and snake_case in Python. `populate_by_name`
lets either spelling be accepted on input.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class UserOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    uid: str = Field(serialization_alias="uid")
    email: str
    display_name: str | None = Field(default=None, serialization_alias="displayName")
    avatar_url: str | None = Field(default=None, serialization_alias="avatarUrl")
    currency: str = "THB"
    monthly_budget: Decimal | None = Field(default=None, serialization_alias="monthlyBudget")
    created_at: datetime = Field(serialization_alias="createdAt")


class UserUpdate(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    display_name: str | None = Field(default=None, alias="displayName", max_length=200)
    avatar_url: str | None = Field(default=None, alias="avatarUrl", max_length=2000)
    monthly_budget: Decimal | None = Field(default=None, alias="monthlyBudget", ge=0)


class DeviceTokenIn(BaseModel):
    """An FCM registration token for this install of the app."""

    token: str = Field(min_length=1, max_length=4096)
    platform: str = Field(default="android", max_length=20)
