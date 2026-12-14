from datetime import datetime
from typing import Any

from pydantic import BaseModel


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    role: str
    username: str
    region_id: int | None = None
    station_id: int | None = None


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "regional"
    region_id: int | None = None
    station_id: int | None = None


class RegionCreate(BaseModel):
    name: str
    code: str | None = None
    center_lat: float | None = None
    center_lon: float | None = None
    min_lat: float | None = None
    min_lon: float | None = None
    max_lat: float | None = None
    max_lon: float | None = None


class RegionOut(RegionCreate):
    id: int

    class Config:
        from_attributes = True


class StationCreate(BaseModel):
    region_id: int
    name: str
    address: str | None = None
    contact_phone: str | None = None
    responsible_person: str | None = None
    lat: float | None = None
    lon: float | None = None
    active: bool = True


class EmployeeCreate(BaseModel):
    station_id: int
    full_name: str
    position: str
    contact_phone: str | None = None
    status: str = "active"


class EquipmentCreate(BaseModel):
    station_id: int
    name: str
    equipment_type: str
    quantity: int = 1
    condition: str | None = None
    availability_status: str = "available"


class StationOut(StationCreate):
    id: int
    employees: list[dict[str, Any]] = []
    equipment: list[dict[str, Any]] = []

    class Config:
        from_attributes = True


class PointRiskOut(BaseModel):
    lat: float
    lon: float
    method: str = "formula"
    road_distance_m: float | None = None
    settlement_distance_m: float | None = None
    road_influence: float
    road_source: str | None = None
    base_probability: float
    fire_probability: float
    risk_level: str
    risk_level_ru: str | None = None
    risk_reason: str
    summary: str | None = None
    area_ha: float | None = None
    explanation: dict[str, Any] | None = None


class FireImageClassOut(BaseModel):
    label: str
    label_ru: str
    probability: float


class FireImageRiskOut(BaseModel):
    available: bool
    model_id: str
    predicted: str | None = None
    predicted_ru: str | None = None
    confidence: float | None = None
    risk_score: float | None = None
    risk_level: str | None = None
    risk_level_ru: str | None = None
    probabilities: list[FireImageClassOut] = []
    reason: str | None = None


class FireModelStatusOut(BaseModel):
    enabled: bool
    model_id: str
    state: str
    error: str | None = None
    labels: list[str] = []


class UploadOut(BaseModel):
    id: int
    title: str
    tile_z: int
    tile_x: int
    tile_y: int
    uploaded_by: str
    created_at: datetime
    mask_url: str | None = None
    overlay_url: str | None = None
    # [south, west, north, east] in WGS84, the order Leaflet expects after pairing.
    geo_bounds: list[float] | None = None
    roads_overlay_url: str | None = None
    multispectral_available: bool = False

    class Config:
        from_attributes = True


class AnalyticsPointOut(BaseModel):
    id: int
    title: str
    created_at: datetime
    road_percentage: float


class UploadAnalyticsOut(BaseModel):
    id: int
    title: str
    created_at: datetime
    uploaded_by: str
    road_percentage: float
    background_percentage: float
    road_pixels: int
    background_pixels: int
    component_count: int
    mean_component_area: float
    largest_component_area: int
    mask_url: str | None = None
    overlay_url: str | None = None


class AnalyticsSummaryOut(BaseModel):
    total_uploads: int
    uploads_with_predictions: int
    global_road_coverage: float
    average_road_percentage: float
    max_road_percentage: float
    average_component_count: float
    timeline: list[AnalyticsPointOut]
    items: list[UploadAnalyticsOut]


class FireRiskRecordOut(BaseModel):
    id: int
    username: str
    lat: float
    lon: float
    fire_probability: float
    risk_level: str
    summary: str
    explanation: dict[str, Any]
    created_at: datetime

    class Config:
        from_attributes = True
