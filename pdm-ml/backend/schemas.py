from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
import re

from pydantic import BaseModel, Field, field_validator




class TelemetryData(BaseModel):
    equipment_id: int = Field(ge=1)
    air_temp: float = Field(ge=250, le=350, description="K")
    process_temp: float = Field(ge=250, le=370, description="K")
    rpm: float = Field(ge=0, le=5000)
    torque: float = Field(ge=0, le=150, description="Н·м")
    tool_wear: float = Field(ge=0, le=1000000, description="мин")
    operating_state: Literal['running', 'stopped', 'maintenance'] = 'running'
    simulation_scale: float = Field(default=1, ge=1, le=3600)
    production_model: str = 'ai4i'
    time: Optional[datetime] = None


class LoginIn(BaseModel):
    login: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class EmailRequest(BaseModel):
    email: str = Field(max_length=254)
    purpose: Literal["register", "reset"]

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[A-Za-z0-9_+.%'-]+@[A-Za-z0-9-]+(?:[.][A-Za-z0-9-]+)+", value):
            raise ValueError("Введите адрес электронной почты")
        return value


class EmailConfirm(EmailRequest):
    code: str = Field(pattern=r"^[0-9]{8}$")
    password: str = Field(min_length=8, max_length=72)
    full_name: str = Field(default="", max_length=200)


class UserCreate(BaseModel):
    login: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=6, max_length=128)
    full_name: str = Field(min_length=1, max_length=200)
    role: Literal["admin", "engineer"] = "engineer"


class UserUpdate(BaseModel):
    email: Optional[str] = Field(None, max_length=254)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        return EmailRequest.normalize_email(value) if value is not None else None

    full_name: Optional[str] = Field(None, max_length=200)
    role: Optional[Literal["admin", "engineer"]] = None
    password: Optional[str] = Field(None, min_length=6, max_length=128)
    is_active: Optional[bool] = None


class EquipmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    machine_type: Literal["L", "M", "H"] = "M"
    description: str = Field("", max_length=1000)


class PartIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    category: str = Field("", max_length=100)
    stock: int = Field(ge=0)
    base_price: Decimal = Field(ge=0, description="BYN")


class CartIn(BaseModel):
    part_id: int
    qty: int = Field(ge=1, le=1000)


class AckIn(BaseModel):
    decision: Literal["confirm", "reject"]


class OrderIn(BaseModel):
    currency: Literal["BYN", "USD", "RUB", "CNY"] = "BYN"
    incident_id: Optional[int] = None


class OrderStatusIn(BaseModel):
    status: Literal["new", "in_progress", "done", "cancelled"]


class RateIn(BaseModel):
    rate_to_byn: Decimal = Field(gt=0)


class SimulatorMachineIn(BaseModel):
    equipment_id: int = Field(ge=1)
    phase: Literal['normal','degrading','critical','stopped','maintenance','recovering']
    scenario: Optional[Literal['drive','cooling']] = None
    applied_command_seq: int = Field(default=0, ge=0)


class SimulatorSyncIn(BaseModel):
    machines: list[SimulatorMachineIn] = Field(max_length=20)
