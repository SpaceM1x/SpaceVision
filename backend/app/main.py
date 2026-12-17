"""SpaceVision API: AI road recognition + SHP fire risk."""
import logging
import json
import math
import hashlib
from functools import lru_cache
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pyproj import Transformer
from shapely.geometry import Point, box, mapping
from sqlalchemy.orm import Session

from .analytics import build_analytics_summary
from .auth import create_access_token, decode_token, hash_password, verify_password
from .config import (
    METRIC_CRS,
    R0_METERS,
    RIVERS_SHP_PATH,
    REFERENCE_ROADS_SHP_PATH,
    ROADS_SHP_PATH,
    SETTLEMENTS_SHP_PATH,
    WATER_SHP_PATH,
)
from .database import (
    PREDICTION_DIR,
    SessionLocal,
    UPLOAD_DIR,
    ensure_schema,
    get_db,
)
from .distance import distance_to_nearest_road
from .fire_history import FireRiskRecord, record_fire_risk
from .fire_heatmap import render_fire_density
from .fire_ml import FireMLError, point_fire_probability
from .fire_registry import fire_statistics
from .fire_registry import load_fire_registry
from .fire_probability import (
    BETA,
    GAMMA,
    LAMBDA0,
    LARGE_FIRE_NOTE,
    FORMULA_RISK_THRESHOLDS,
    format_percent,
    risk_level_from_percent,
    thresholds_text,
)
from .fire_image import (
    FireImageModelError,
    classify_image_bytes,
    model_status,
    start_preload,
)
from .fire_risk import risk_level_from_probability
from .fire_spread import forecast_spread
from .models import (
    AuditLog,
    Employee,
    Equipment,
    FireStation,
    FireIncident,
    Region,
    SpreadForecast,
    Upload,
    User,
    VectorFeature,
)
from .osm import (
    nearest_distances_from_osm,
    roads_geojson_from_osm,
    settlements_geojson_from_osm,
    thematic_geojson_from_osm,
)
from .point_probability import (
    DistanceDataError,
    calculate_point_fire_probability,
)
from .snapshot import (
    TIFF_EXTENSIONS,
    SnapshotError,
    build_road_overlay,
    convert_tiff_snapshot,
)
from .road_data import (
    RoadDataError,
    build_roads_cache,
    get_roads_cache,
    invalidate_roads_cache,
)
from .road_influence import road_influence
from .risk_grid import build_grid
from .satellite import SatelliteTileError, fetch_satellite_tile
from .settlement_data import (
    SettlementDataError,
    build_settlements_cache,
    get_settlements_cache,
)
from .schemas import (
    AnalyticsSummaryOut,
    FireImageRiskOut,
    FireModelStatusOut,
    FireRiskRecordOut,
    LoginRequest,
    LoginResponse,
    PointRiskOut,
    UploadOut,
    EmployeeCreate,
    EquipmentCreate,
    RegionCreate,
    RegionOut,
    StationCreate,
    StationOut,
    UserCreate,
)
from .vectorize import VectorizationError, vectorize_mask
from .vector_export import build_colored_overlay, export_osm_xml, export_shapefile

app = FastAPI(title="SpaceVision API (AI + SHP)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
    ],
    allow_origin_regex=(
        r"^http://("
        r"localhost|127\.0\.0\.1|\[::1\]|"
        r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
        r"172\.(1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}|"
        r"192\.168\.\d{1,3}\.\d{1,3}|"
        r"26\.\d{1,3}\.\d{1,3}\.\d{1,3}"
        r"):517[34]$"
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _prediction_paths(upload: Upload) -> tuple[Path, Path]:
    stem = Path(upload.file_path).stem
    return (
        PREDICTION_DIR / f"{stem}_mask.png",
        PREDICTION_DIR / f"{stem}_overlay.png",
    )


def _roads_overlay_path(upload: Upload) -> Path:
    return PREDICTION_DIR / f"{Path(upload.file_path).stem}_roads.png"


def serialize_upload(upload: Upload) -> UploadOut:
    mask_path, overlay_path = _prediction_paths(upload)
    mask_url = f"/uploads/{upload.id}/mask" if mask_path.exists() else None
    overlay_url = f"/uploads/{upload.id}/overlay" if overlay_path.exists() else None
    roads_overlay_url = (
        f"/uploads/{upload.id}/roads-overlay" if mask_path.exists() else None
    )
    geo_bounds = None
    if None not in (upload.geo_south, upload.geo_west, upload.geo_north, upload.geo_east):
        geo_bounds = [upload.geo_south, upload.geo_west, upload.geo_north, upload.geo_east]
    return UploadOut(
        id=upload.id,
        title=upload.title,
        tile_z=upload.tile_z,
        tile_x=upload.tile_x,
        tile_y=upload.tile_y,
        uploaded_by=upload.uploaded_by,
        created_at=upload.created_at,
        mask_url=mask_url,
        overlay_url=overlay_url,
        geo_bounds=geo_bounds,
        roads_overlay_url=roads_overlay_url,
    )


class IgnoreMissingTileAccessLog(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        is_tiles_request = "/tiles/" in message
        is_not_found = " 404 " in message or " 404 Not Found" in message
        return not (is_tiles_request and is_not_found)


def configure_access_logging() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(
        isinstance(log_filter, IgnoreMissingTileAccessLog)
        for log_filter in access_logger.filters
    ):
        access_logger.addFilter(IgnoreMissingTileAccessLog())


@app.on_event("startup")
def on_startup() -> None:
    configure_access_logging()
    ensure_schema()
    ensure_default_users()


def ensure_default_users() -> None:
    with SessionLocal() as db:
        region = db.query(Region).filter(Region.code == "zaigraevsky").first()
        if not region:
            region = Region(
                name="Заиграевский район",
                code="zaigraevsky",
                center_lat=51.85,
                center_lon=108.27,
            )
            db.add(region)
            db.flush()
        admin = db.query(User).filter(User.username == "admin").first()
        if not admin:
            db.add(
                User(
                    username="admin",
                    password_hash=hash_password("admin123"),
                    role="admin",
                )
            )
        user = db.query(User).filter(User.username == "operator").first()
        if not user:
            db.add(
                User(
                    username="operator",
                    password_hash=hash_password("operator123"),
                    role="regional",
                    region_id=region.id,
                )
            )
        elif user.role == "viewer":
            # Keep existing installations usable while adopting the explicit RBAC names.
            user.role = "regional"
            user.region_id = user.region_id or region.id
        db.commit()


def get_current_user(
    authorization: str = Header(default=""), db: Session = Depends(get_db)
) -> User:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Требуется Bearer токен.")
    token = authorization.split(" ", 1)[1]
    try:
        payload = decode_token(token)
    except Exception as error:
        raise HTTPException(status_code=401, detail="Недействительный токен.") from error
    username = payload.get("sub", "")
    user = db.query(User).filter(User.username == username).first()
    if not user:
        raise HTTPException(status_code=401, detail="Пользователь не найден.")
    return user


def require_roles(*roles: str):
    def dependency(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            raise HTTPException(status_code=403, detail="Недостаточно прав для этой операции.")
        return current_user

    return dependency


def _scope_region_ids(current_user: User) -> list[int] | None:
    """Return allowed region ids; None means unrestricted administrator access."""
    if current_user.role == "admin":
        return None
    if current_user.region_id is None:
        return []
    return [current_user.region_id]


def _write_audit(
    db: Session,
    user: User,
    action: str,
    entity: str,
    entity_id: int | None = None,
    details: str | dict | None = None,
) -> None:
    if isinstance(details, dict):
        details = json.dumps(details, ensure_ascii=False)
    db.add(
        AuditLog(
            username=user.username,
            action=action,
            entity=entity,
            entity_id=entity_id,
            details=details,
        )
    )


def _station_visible(station: FireStation, user: User) -> bool:
    return user.role == "admin" or (
        user.region_id is not None and station.region_id == user.region_id
    )


@app.get("/me")
def current_user_info(current_user: User = Depends(get_current_user)) -> dict:
    return {
        "username": current_user.username,
        "role": current_user.role,
        "region_id": current_user.region_id,
        "station_id": current_user.station_id,
    }


@app.get("/regions", response_model=list[RegionOut])
def list_regions(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[Region]:
    ids = _scope_region_ids(current_user)
    query = db.query(Region).order_by(Region.name)
    if ids is not None:
        query = query.filter(Region.id.in_(ids)) if ids else query.filter(False)
    return query.all()


@app.post("/regions", response_model=RegionOut)
def create_region(
    payload: RegionCreate,
    current_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> Region:
    region = Region(**payload.model_dump())
    db.add(region)
    db.flush()
    _write_audit(db, current_user, "create", "region", region.id)
    db.commit()
    db.refresh(region)
    return region


def _station_payload(station: FireStation, db: Session) -> dict:
    return {
        **{field: getattr(station, field) for field in (
            "id", "region_id", "name", "address", "contact_phone",
            "responsible_person", "lat", "lon", "active"
        )},
        "employees": [
            {field: getattr(item, field) for field in (
                "id", "station_id", "full_name", "position", "contact_phone", "status"
            )}
            for item in db.query(Employee).filter(Employee.station_id == station.id).order_by(Employee.full_name)
        ],
        "equipment": [
            {field: getattr(item, field) for field in (
                "id", "station_id", "name", "equipment_type", "quantity",
                "condition", "availability_status"
            )}
            for item in db.query(Equipment).filter(Equipment.station_id == station.id).order_by(Equipment.name)
        ],
    }


@app.get("/fire-stations", response_model=list[StationOut])
def list_fire_stations(
    region_id: int | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    allowed = _scope_region_ids(current_user)
    query = db.query(FireStation).order_by(FireStation.name)
    if allowed is not None:
        query = query.filter(FireStation.region_id.in_(allowed)) if allowed else query.filter(False)
    if region_id is not None:
        if allowed is not None and region_id not in allowed:
            raise HTTPException(status_code=403, detail="Регион недоступен.")
        query = query.filter(FireStation.region_id == region_id)
    return [_station_payload(item, db) for item in query.all()]


@app.post("/fire-stations", response_model=StationOut)
def create_fire_station(
    payload: StationCreate,
    current_user: User = Depends(require_roles("admin", "regional")),
    db: Session = Depends(get_db),
) -> dict:
    if current_user.role != "admin" and payload.region_id != current_user.region_id:
        raise HTTPException(status_code=403, detail="Нельзя создавать пункт в другом регионе.")
    if not db.query(Region).filter(Region.id == payload.region_id).first():
        raise HTTPException(status_code=404, detail="Регион не найден.")
    station = FireStation(**payload.model_dump())
    db.add(station)
    db.flush()
    _write_audit(db, current_user, "create", "fire_station", station.id)
    db.commit()
    db.refresh(station)
    return _station_payload(station, db)


def _get_station_or_404(station_id: int, db: Session, user: User) -> FireStation:
    station = db.query(FireStation).filter(FireStation.id == station_id).first()
    if not station:
        raise HTTPException(status_code=404, detail="Лесоохранный пункт не найден.")
    if not _station_visible(station, user):
        raise HTTPException(status_code=403, detail="Пункт недоступен для текущего пользователя.")
    return station


@app.post("/employees", response_model=dict)
def create_employee(
    payload: EmployeeCreate,
    current_user: User = Depends(require_roles("admin", "regional", "lsp")),
    db: Session = Depends(get_db),
) -> dict:
    station = _get_station_or_404(payload.station_id, db, current_user)
    if current_user.role == "lsp" and current_user.station_id != station.id:
        raise HTTPException(status_code=403, detail="Можно изменять только свой пункт.")
    employee = Employee(**payload.model_dump())
    db.add(employee)
    db.flush()
    _write_audit(db, current_user, "create", "employee", employee.id)
    db.commit()
    return {field: getattr(employee, field) for field in (
        "id", "station_id", "full_name", "position", "contact_phone", "status"
    )}


@app.post("/equipment", response_model=dict)
def create_equipment(
    payload: EquipmentCreate,
    current_user: User = Depends(require_roles("admin", "regional", "lsp")),
    db: Session = Depends(get_db),
) -> dict:
    station = _get_station_or_404(payload.station_id, db, current_user)
    if current_user.role == "lsp" and current_user.station_id != station.id:
        raise HTTPException(status_code=403, detail="Можно изменять только свой пункт.")
    equipment = Equipment(**payload.model_dump())
    db.add(equipment)
    db.flush()
    _write_audit(db, current_user, "create", "equipment", equipment.id)
    db.commit()
    return {field: getattr(equipment, field) for field in (
        "id", "station_id", "name", "equipment_type", "quantity",
        "condition", "availability_status"
    )}


def _metric_distance_callback(cache):
    if cache is None:
        return None
    transformer = Transformer.from_crs("EPSG:4326", cache.metric_crs, always_xy=True)
    geometries = list(cache.metric_gdf.geometry)

    def distance(point: Point) -> float:
        x, y = transformer.transform(point.x, point.y)
        metric_point = Point(x, y)
        nearest = cache.tree.query_nearest(metric_point)
        # Shapely 2 returns an index for a scalar query; support older variants.
        index = int(nearest[0]) if hasattr(nearest, "__len__") and not isinstance(nearest, (int, float)) else int(nearest)
        return float(metric_point.distance(geometries[index]))

    return distance


@app.get("/risk/grid")
def risk_grid(
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    cell_degrees: float = Query(0.1, gt=0, le=2),
    mode: Literal["historical", "mathematical", "current", "forecast"] = "mathematical",
    current_user: User = Depends(get_current_user),
) -> dict:
    del current_user
    if not (-90 <= min_lat < max_lat <= 90 and -180 <= min_lon < max_lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректные границы области.")
    if mode in {"current", "forecast"}:
        # Weather and a calibrated forecast are intentionally not silently
        # substituted by a static value.
        raise HTTPException(
            status_code=503,
            detail="Текущий/прогнозный слой требует подключённого метеорологического источника.",
        )
    try:
        frame = load_fire_registry()
        fires = [
            {
                "lat": float(row.lat),
                "lon": float(row.lon),
                "date": row.date.to_pydatetime() if hasattr(row.date, "to_pydatetime") else row.date,
                "area_ha": float(row.area_ha) if row.area_ha == row.area_ha else 0.0,
            }
            for row in frame.itertuples()
        ]
    except Exception as error:
        raise HTTPException(status_code=503, detail=f"Исторический реестр недоступен: {error}") from error

    roads = get_roads_cache()
    if roads is None:
        try:
            roads = build_roads_cache(ROADS_SHP_PATH, METRIC_CRS)
        except RoadDataError:
            roads = None
    settlements = _optional_settlements_cache()
    try:
        return build_grid(
            min_lat=min_lat,
            min_lon=min_lon,
            max_lat=max_lat,
            max_lon=max_lon,
            cell_degrees=cell_degrees,
            fires=fires,
            roads=_metric_distance_callback(roads),
            settlements=_metric_distance_callback(settlements),
            mode=mode,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "time": datetime.utcnow().isoformat()}


@app.post("/auth/login", response_model=LoginResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> LoginResponse:
    user = db.query(User).filter(User.username == payload.username).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Неверный логин или пароль.")
    token = create_access_token(user.username, user.role)
    return LoginResponse(
        access_token=token,
        role=user.role,
        username=user.username,
        region_id=user.region_id,
        station_id=user.station_id,
    )


@app.get("/roads/geojson")
def roads_geojson(current_user: User = Depends(get_current_user)) -> dict:
    """Return the SHP roads as a WGS84 GeoJSON FeatureCollection."""
    del current_user
    try:
        cache = get_roads_cache()
        if cache is None:
            cache = build_roads_cache(ROADS_SHP_PATH, METRIC_CRS)
    except RoadDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return json.loads(cache.gdf.to_crs("EPSG:4326").to_json())


ALLOWED_ROAD_EXTENSIONS = {".shp", ".shx", ".dbf", ".prj", ".cpg"}


@app.get("/roads/status")
def roads_status(current_user: User = Depends(get_current_user)) -> dict:
    """Return whether the SHP roads have been uploaded and which files exist."""
    del current_user
    files = []
    for ext in sorted(ALLOWED_ROAD_EXTENSIONS):
        candidate = ROADS_SHP_PATH.with_suffix(ext)
        if candidate.exists():
            files.append(candidate.name)
    return {
        "uploaded": ROADS_SHP_PATH.exists(),
        "files": files,
        "roads_shp": str(ROADS_SHP_PATH),
    }


@app.post("/roads/upload")
async def upload_roads(
    files: list[UploadFile] = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Upload the roads shapefile (.shp/.shx/.dbf/.prj/.cpg)."""
    if not files:
        raise HTTPException(status_code=400, detail="Файлы не загружены.")

    target_dir = ROADS_SHP_PATH.parent
    target_dir.mkdir(parents=True, exist_ok=True)

    saved: list[str] = []
    for upload in files:
        ext = Path(upload.filename).suffix.lower()
        if ext not in ALLOWED_ROAD_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Недопустимый файл: {upload.filename}. Ожидаются .shp/.shx/.dbf/.prj/.cpg.",
            )
        dest = target_dir / f"roads{ext}"
        dest.write_bytes(await upload.read())
        saved.append(dest.name)

    if not (target_dir / "roads.shp").exists():
        raise HTTPException(status_code=400, detail="Отсутствует файл .shp.")
    if not (target_dir / "roads.prj").exists():
        raise HTTPException(
            status_code=400,
            detail="Отсутствует файл .prj — он обязателен (содержит CRS).",
        )

    # Refresh the in-memory road cache now that the SHP has been replaced.
    try:
        build_roads_cache(ROADS_SHP_PATH, METRIC_CRS)
    except RoadDataError:
        invalidate_roads_cache()

    _write_audit(
        db,
        current_user,
        "upload",
        "roads",
        details={"files": saved, "shapefile": str(ROADS_SHP_PATH)},
    )
    db.commit()
    return {"uploaded": saved, "roads_shp": str(ROADS_SHP_PATH)}


@app.delete("/roads")
def clear_roads(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Delete the uploaded SHP road files."""
    removed = []
    for ext in sorted(ALLOWED_ROAD_EXTENSIONS):
        candidate = ROADS_SHP_PATH.with_suffix(ext)
        if candidate.exists():
            candidate.unlink()
            removed.append(candidate.name)
    invalidate_roads_cache()
    _write_audit(db, current_user, "delete", "roads", details={"files": removed})
    db.commit()
    return {"removed": removed, "uploaded": False}


@app.get("/settlements/geojson")
def settlements_geojson(
    lat: float,
    lon: float,
    radius_m: int = Query(40000, ge=1000, le=150000),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Return settlements for the Leaflet map module.

    A local ``SETTLEMENTS_SHP_PATH`` layer wins when it is configured and has
    features around the requested point; otherwise OSM places are returned.
    The browser then measures the distance to the nearest feature itself.
    """
    del current_user
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректные координаты.")

    cache = _optional_settlements_cache()
    if cache is not None:
        gdf = cache.gdf.to_crs("EPSG:4326")
        # Approximate WGS84 degree window for the requested radius.
        lat_delta = radius_m / 111_320.0
        lon_delta = radius_m / max(1.0, 111_320.0 * abs(math.cos(math.radians(lat))))
        window = box(
            lon - lon_delta,
            lat - lat_delta,
            lon + lon_delta,
            lat + lat_delta,
        )
        try:
            subset = gdf[gdf.geometry.intersects(window)]
        except Exception:  # pragma: no cover - invalid user geometry
            subset = gdf.iloc[0:0]
        if not subset.empty:
            payload = json.loads(subset.to_json())
            payload["source"] = "shp"
            return payload

    return settlements_geojson_from_osm(lat, lon, radius_m)


@app.get("/stats/fires")
def fires_statistics_endpoint(current_user: User = Depends(get_current_user)) -> dict:
    """Fire statistics from the ISDM registry for the statistics module."""
    del current_user
    return fire_statistics()


@app.get("/fires/historical/geojson")
def historical_fires_geojson(
    current_user: User = Depends(get_current_user),
) -> dict:
    """Expose the real ISDM registry points without converting them to fake risk."""
    del current_user
    try:
        frame = load_fire_registry()
    except Exception as error:
        raise HTTPException(status_code=503, detail=f"Исторический реестр недоступен: {error}") from error
    features = []
    for row in frame.itertuples():
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(row.lon), float(row.lat)]},
            "properties": {
                "date": row.date.isoformat(),
                "year": int(row.date.year),
                "area_ha": float(row.area_ha) if row.area_ha == row.area_ha else None,
                "source": "ISDM",
            },
        })
    return {"type": "FeatureCollection", "features": features, "source": "ISDM"}


@app.get("/weather/fire-danger")
def fire_weather_endpoint(
    lat: float,
    lon: float,
    current_user: User = Depends(get_current_user),
) -> dict:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректные координаты.")
    from .weather import fire_weather

    return {"lat": lat, "lon": lon, **fire_weather(lat, lon)}


@app.post("/fires/spread")
def fire_spread_endpoint(
    payload: dict,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Build forecast polygons for an active fire; all output is marked forecast."""
    del current_user
    try:
        return forecast_spread(
            lat=float(payload["lat"]),
            lon=float(payload["lon"]),
            horizons_hours=[float(value) for value in payload.get("horizons_hours", [6, 12, 24])],
            wind_speed_mps=float(payload.get("wind_speed_mps", 0)),
            wind_direction_deg=float(payload.get("wind_direction_deg", 0)),
            temperature_c=(
                float(payload["temperature_c"]) if payload.get("temperature_c") is not None else None
            ),
            humidity_pct=(
                float(payload["humidity_pct"]) if payload.get("humidity_pct") is not None else None
            ),
            fuel_factor=float(payload.get("fuel_factor", 1.0)),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=422, detail=f"Некорректные параметры прогноза: {error}") from error


@app.post("/fires/active")
def create_fire_incident(
    payload: dict,
    current_user: User = Depends(require_roles("admin", "regional", "lsp")),
    db: Session = Depends(get_db),
) -> dict:
    try:
        lat, lon = float(payload["lat"]), float(payload["lon"])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("координаты вне диапазона")
        region_id = payload.get("region_id")
        if current_user.role != "admin" and region_id != current_user.region_id:
            raise PermissionError("регион недоступен")
        incident = FireIncident(
            region_id=int(region_id) if region_id is not None else current_user.region_id,
            status=str(payload.get("status", "active")),
            lat=lat,
            lon=lon,
            area_ha=float(payload["area_ha"]) if payload.get("area_ha") is not None else None,
            geometry_json=json.dumps(payload["geometry"]) if payload.get("geometry") else None,
            description=str(payload.get("description", ""))[:2000],
            created_by=current_user.username,
        )
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=422, detail=f"Некорректные данные пожара: {error}") from error
    db.add(incident)
    db.flush()
    _write_audit(db, current_user, "create", "fire_incident", incident.id)
    db.commit()
    db.refresh(incident)
    return {
        "id": incident.id,
        "region_id": incident.region_id,
        "status": incident.status,
        "lat": incident.lat,
        "lon": incident.lon,
        "detected_at": incident.detected_at,
        "area_ha": incident.area_ha,
        "description": incident.description,
    }


@lru_cache(maxsize=32)
def _build_historical_heatmap(
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    requested_cell_degrees: float,
) -> dict:
    """Build and cache a complete viewport grid, including zero-fire cells."""
    frame = load_fire_registry()
    area = (max_lat - min_lat) * (max_lon - min_lon)
    cell_degrees = max(requested_cell_degrees, math.sqrt(area / 5000))
    if cell_degrees > 0.25:
        raise ValueError("Увеличьте масштаб карты для теплового слоя.")
    columns = max(1, math.ceil((max_lon - min_lon) / cell_degrees))
    rows = max(1, math.ceil((max_lat - min_lat) / cell_degrees))
    if rows * columns > 6000:
        raise ValueError("Слишком детальная сетка; отдалите карту.")
    frame = frame[
        (frame["lat"] >= min_lat)
        & (frame["lat"] <= max_lat)
        & (frame["lon"] >= min_lon)
        & (frame["lon"] <= max_lon)
    ]
    bins: dict[tuple[int, int], list] = {}
    for row in frame.itertuples():
        col = min(columns - 1, int((float(row.lon) - min_lon) / cell_degrees))
        grid_row = min(rows - 1, int((float(row.lat) - min_lat) / cell_degrees))
        bins.setdefault((grid_row, col), []).append(row)
    peak = max((len(items) for items in bins.values()), default=0)
    features = []
    for grid_row in range(rows):
        for col in range(columns):
            items = bins.get((grid_row, col), [])
            south = min_lat + grid_row * cell_degrees
            west = min_lon + col * cell_degrees
            north = min(max_lat, south + cell_degrees)
            east = min(max_lon, west + cell_degrees)
            intensity = len(items) / peak if peak else 0
            features.append({
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[
                    [west, south], [east, south], [east, north],
                    [west, north], [west, south],
                ]],
            },
            "properties": {
                "fire_count": len(items),
                "intensity": intensity,
                "period": [
                    int(min(item.date.year for item in items)),
                    int(max(item.date.year for item in items)),
                ] if items else None,
            },
        })
    return {
        "type": "FeatureCollection",
        "features": features,
        "source": "ISDM",
        "metadata": {
            "count": int(len(frame)),
            "max_cell_count": peak,
            "cell_degrees": cell_degrees,
            "period": [
                int(frame["date"].dt.year.min()),
                int(frame["date"].dt.year.max()),
            ] if not frame.empty else None,
            "description": "Число исторических пожаров в каждой ячейке; слой не является текущим прогнозом.",
            "grid_cells": rows * columns,
        },
    }


@app.get("/fires/historical/heatmap")
def historical_fires_heatmap(
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    cell_degrees: float = Query(0.035, ge=0.005, le=0.25),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Return a fast, cached historical-density overlay for the visible map."""
    del current_user
    if not (-90 <= min_lat < max_lat <= 90 and -180 <= min_lon < max_lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректная область heatmap.")
    cache_bounds = tuple(round(value, 3) for value in (min_lat, min_lon, max_lat, max_lon))
    try:
        return _build_historical_heatmap(*cache_bounds, round(cell_degrees, 3))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=503, detail=f"Исторический реестр недоступен: {error}") from error


@app.get("/fires/historical/heatmap.png")
def historical_fires_heatmap_image(
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    width: int = Query(384, ge=128, le=768),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    """Return one compact heat raster instead of transferring thousands of polygons."""
    del current_user
    if not (-90 <= min_lat < max_lat <= 90 and -180 <= min_lon < max_lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректная область heatmap.")
    south, west, north, east = (
        round(min_lat, 3), round(min_lon, 3), round(max_lat, 3), round(max_lon, 3)
    )
    signature = f"{south}:{west}:{north}:{east}:{width}"
    cache_id = hashlib.sha256(signature.encode("ascii")).hexdigest()[:20]
    target = PREDICTION_DIR / f"historical_heat_{cache_id}.png"
    metadata: dict = {}
    if not target.exists():
        try:
            frame = load_fire_registry()
            visible = frame[
                (frame["lat"] >= south)
                & (frame["lat"] <= north)
                & (frame["lon"] >= west)
                & (frame["lon"] <= east)
            ]
            metadata = render_fire_density(visible, (south, west, north, east), target, width=width)
        except Exception as error:
            raise HTTPException(status_code=503, detail=f"Не удалось построить heatmap: {error}") from error
    return FileResponse(
        target,
        media_type="image/png",
        filename="historical-fire-heatmap.png",
        headers={
            "Cache-Control": "private, max-age=600",
            "X-Heatmap-Resolution": str(width),
            "X-Historical-Fire-Count": str(metadata.get("fire_count", "")),
        },
    )


@app.get("/admin/users")
def admin_list_users(
    current_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict]:
    del current_user
    return [
        {
            "id": item.id,
            "username": item.username,
            "role": item.role,
            "region_id": item.region_id,
            "station_id": item.station_id,
        }
        for item in db.query(User).order_by(User.username).all()
    ]


@app.post("/admin/users")
def admin_create_user(
    payload: UserCreate,
    current_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    if payload.role not in {"admin", "regional", "lsp", "viewer"}:
        raise HTTPException(status_code=422, detail="Недопустимая роль.")
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(status_code=409, detail="Пользователь уже существует.")
    if payload.role in {"regional", "lsp"} and payload.region_id is None:
        raise HTTPException(status_code=422, detail="Для этой роли нужен region_id.")
    if payload.role == "lsp" and payload.station_id is None:
        raise HTTPException(status_code=422, detail="Для роли ЛСП нужен station_id.")
    user = User(
        username=payload.username.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        region_id=payload.region_id,
        station_id=payload.station_id,
    )
    db.add(user)
    db.flush()
    _write_audit(db, current_user, "create", "user", user.id)
    db.commit()
    return {"id": user.id, "username": user.username, "role": user.role}


@app.delete("/admin/users/{user_id}")
def admin_delete_user(
    user_id: int,
    current_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Пользователь не найден.")
    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="Нельзя удалить собственную учётную запись.")
    db.delete(user)
    _write_audit(db, current_user, "delete", "user", user_id)
    db.commit()
    return {"deleted": user_id}


@app.get("/admin/audit")
def admin_audit(
    limit: int = Query(100, ge=1, le=1000),
    current_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict]:
    del current_user
    return [
        {
            "id": item.id,
            "username": item.username,
            "action": item.action,
            "entity": item.entity,
            "entity_id": item.entity_id,
            "details": item.details,
            "created_at": item.created_at,
        }
        for item in db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit).all()
    ]


@app.get("/activity/history")
def activity_history(
    limit: int = Query(500, ge=1, le=2000),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    """Unified, readable timeline of uploads, processing and risk calculations."""
    audit_query = db.query(AuditLog)
    upload_query = db.query(Upload)
    risk_query = db.query(FireRiskRecord)
    if current_user.role != "admin":
        audit_query = audit_query.filter(AuditLog.username == current_user.username)
        upload_query = upload_query.filter(Upload.uploaded_by == current_user.username)
        risk_query = risk_query.filter(FireRiskRecord.username == current_user.username)

    events: list[dict] = []
    audited_snapshots: set[int] = set()
    for item in audit_query.order_by(AuditLog.created_at.desc()).limit(limit).all():
        if item.entity == "snapshot" and item.entity_id is not None:
            audited_snapshots.add(item.entity_id)
        try:
            details = json.loads(item.details) if item.details else {}
        except (TypeError, ValueError):
            details = {"text": item.details}
        titles = {
            ("upload", "roads"): "Загружен SHP дорожной сети",
            ("upload", "snapshot"): "Загружен GeoTIFF-снимок",
            ("recognition", "roads"): "Распознаны дороги на снимке",
            ("vectorize", "upload"): "Результат маски векторизован",
            ("create", "fire_incident"): "Зарегистрирован активный пожар",
            ("create", "spread_forecast"): "Рассчитан прогноз распространения",
            ("delete", "user_data"): "Очищены загруженные данные пользователя",
            ("review", "vector_feature"): "Проверен векторный объект",
        }
        title = titles.get((item.action, item.entity), f"{item.action}: {item.entity}")
        events.append({
            "id": f"audit-{item.id}",
            "event_type": f"{item.action}:{item.entity}",
            "title": title,
            "created_at": item.created_at,
            "username": item.username,
            "entity_id": item.entity_id,
            "details": details,
        })

    for item in upload_query.order_by(Upload.created_at.desc()).limit(limit).all():
        if item.id in audited_snapshots:
            continue
        events.append({
            "id": f"upload-{item.id}",
            "event_type": "upload:snapshot",
            "title": "Загружен снимок и распознаны дороги",
            "created_at": item.created_at,
            "username": item.uploaded_by,
            "entity_id": item.id,
            "details": {
                "title": item.title,
                "geo_bounds": [
                    item.geo_south, item.geo_west, item.geo_north, item.geo_east
                ] if item.geo_south is not None else None,
                "mask_available": _prediction_paths(item)[0].exists(),
                "overlay_available": _prediction_paths(item)[1].exists(),
            },
        })

    for item in risk_query.order_by(FireRiskRecord.created_at.desc()).limit(limit).all():
        events.append({
            "id": f"risk-{item.id}",
            "event_type": "calculation:fire_risk",
            "title": "Рассчитан риск пожара",
            "created_at": item.created_at,
            "username": item.username,
            "entity_id": item.id,
            "details": {
                "summary": item.summary,
                "probability": item.fire_probability,
                "risk_level": item.risk_level,
                "coordinates": {"lat": item.lat, "lon": item.lon},
                "explanation": item.explanation(),
            },
        })
    if current_user.role == "admin" and ROADS_SHP_PATH.exists() and not audit_query.filter(
        AuditLog.entity == "roads", AuditLog.action == "upload"
    ).first():
        try:
            stat = ROADS_SHP_PATH.stat()
            sidecars = [
                ROADS_SHP_PATH.with_suffix(ext).name
                for ext in sorted(ALLOWED_ROAD_EXTENSIONS)
                if ROADS_SHP_PATH.with_suffix(ext).exists()
            ]
            events.append({
                "id": "legacy-roads-layer",
                "event_type": "upload:roads",
                "title": "Дорожный SHP-слой (история загрузки не записывалась)",
                "created_at": datetime.fromtimestamp(stat.st_mtime),
                "username": "не записан",
                "entity_id": None,
                "details": {
                    "files": sidecars,
                    "path": str(ROADS_SHP_PATH),
                    "note": "Слой создан до включения журнала событий; пользователь-загрузчик неизвестен.",
                },
            })
        except OSError:
            pass
    events.sort(key=lambda event: event["created_at"], reverse=True)
    return events[:limit]


def _unlink_owned_file(path: str | Path | None, allowed_dir: Path) -> bool:
    if not path:
        return False
    try:
        candidate = Path(path).resolve()
        if not candidate.is_relative_to(allowed_dir.resolve()):
            return False
        if not candidate.is_file():
            return False
        candidate.unlink(missing_ok=True)
        return True
    except (OSError, ValueError):
        return False


@app.delete("/account/data")
def delete_own_uploaded_data(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Delete this account's uploads and derived data, preserving shared ISDM."""
    username = current_user.username
    uploads = db.query(Upload).filter(Upload.uploaded_by == username).all()
    upload_ids = [item.id for item in uploads]
    removed_files = 0
    for item in uploads:
        mask, overlay = _prediction_paths(item)
        removed_files += int(_unlink_owned_file(item.file_path, UPLOAD_DIR))
        removed_files += int(_unlink_owned_file(item.source_file_path, UPLOAD_DIR))
        removed_files += int(_unlink_owned_file(mask, PREDICTION_DIR))
        removed_files += int(_unlink_owned_file(overlay, PREDICTION_DIR))
        removed_files += int(_unlink_owned_file(_roads_overlay_path(item), PREDICTION_DIR))
        for generated in PREDICTION_DIR.glob(f"{Path(item.file_path).stem}_*"):
            removed_files += int(_unlink_owned_file(generated, PREDICTION_DIR))
    if upload_ids:
        db.query(VectorFeature).filter(VectorFeature.upload_id.in_(upload_ids)).delete(synchronize_session=False)
        db.query(Upload).filter(Upload.id.in_(upload_ids)).delete(synchronize_session=False)
    risk_count = db.query(FireRiskRecord).filter(FireRiskRecord.username == username).delete(synchronize_session=False)

    incident_ids = [
        row[0] for row in db.query(FireIncident.id).filter(FireIncident.created_by == username).all()
    ]
    forecast_count = 0
    if incident_ids:
        forecast_count = db.query(SpreadForecast).filter(
            SpreadForecast.incident_id.in_(incident_ids)
        ).delete(synchronize_session=False)
        db.query(FireIncident).filter(FireIncident.id.in_(incident_ids)).delete(synchronize_session=False)

    roads_removed: list[str] = []
    latest_roads_upload = (
        db.query(AuditLog)
        .filter(AuditLog.entity == "roads", AuditLog.action == "upload")
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    legacy_admin_cleanup = current_user.role == "admin" and latest_roads_upload is None
    roads_owner_confirmed = bool(
        latest_roads_upload and latest_roads_upload.username == username
    )
    if roads_owner_confirmed or legacy_admin_cleanup:
        for ext in sorted(ALLOWED_ROAD_EXTENSIONS):
            candidate = ROADS_SHP_PATH.with_suffix(ext)
            if candidate.exists():
                candidate.unlink()
                roads_removed.append(candidate.name)
        invalidate_roads_cache()

    db.query(AuditLog).filter(AuditLog.username == username).delete(synchronize_session=False)
    _write_audit(
        db,
        current_user,
        "delete",
        "user_data",
        details={
            "uploads_removed": len(upload_ids),
            "risk_records_removed": risk_count,
            "incidents_removed": len(incident_ids),
            "forecasts_removed": forecast_count,
            "files_removed": removed_files,
            "roads_layer_removed": roads_removed,
            "roads_layer_owner_unknown": legacy_admin_cleanup and bool(roads_removed),
        },
    )
    db.commit()
    return {
        "uploads_removed": len(upload_ids),
        "risk_records_removed": risk_count,
        "incidents_removed": len(incident_ids),
        "forecasts_removed": forecast_count,
        "files_removed": removed_files,
        "roads_layer_removed": roads_removed,
        "roads_layer_owner_unknown": legacy_admin_cleanup and bool(roads_removed),
        "roads_layer_present": ROADS_SHP_PATH.exists(),
        "shared_or_external_data_preserved": ["ISDM", "OSM", "данные других пользователей"],
    }


@app.get("/fires/active")
def list_fire_incidents(
    status: str | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    query = db.query(FireIncident).order_by(FireIncident.detected_at.desc())
    allowed = _scope_region_ids(current_user)
    if allowed is not None:
        query = query.filter(FireIncident.region_id.in_(allowed)) if allowed else query.filter(False)
    if status:
        query = query.filter(FireIncident.status == status)
    return [
        {
            "id": item.id,
            "region_id": item.region_id,
            "status": item.status,
            "lat": item.lat,
            "lon": item.lon,
            "detected_at": item.detected_at,
            "area_ha": item.area_ha,
            "geometry": json.loads(item.geometry_json) if item.geometry_json else None,
            "description": item.description,
        }
        for item in query.all()
    ]


@app.post("/fires/active/{incident_id}/spread")
def create_incident_forecast(
    incident_id: int,
    payload: dict,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    incident = db.query(FireIncident).filter(FireIncident.id == incident_id).first()
    if not incident:
        raise HTTPException(status_code=404, detail="Пожар не найден.")
    if current_user.role != "admin" and incident.region_id != current_user.region_id:
        raise HTTPException(status_code=403, detail="Пожар находится в недоступном регионе.")
    try:
        result = forecast_spread(
            lat=incident.lat,
            lon=incident.lon,
            horizons_hours=[float(value) for value in payload.get("horizons_hours", [6, 12, 24])],
            wind_speed_mps=float(payload.get("wind_speed_mps", 0)),
            wind_direction_deg=float(payload.get("wind_direction_deg", 0)),
            temperature_c=float(payload["temperature_c"]) if payload.get("temperature_c") is not None else None,
            humidity_pct=float(payload["humidity_pct"]) if payload.get("humidity_pct") is not None else None,
            fuel_factor=float(payload.get("fuel_factor", 1.0)),
        )
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=422, detail=f"Некорректные параметры прогноза: {error}") from error
    forecast = SpreadForecast(
        incident_id=incident.id,
        payload_json=json.dumps(result, ensure_ascii=False),
        created_by=current_user.username,
    )
    db.add(forecast)
    db.flush()
    _write_audit(db, current_user, "create", "spread_forecast", forecast.id)
    db.commit()
    result["forecast_id"] = forecast.id
    return result


@app.get("/roads/osm/geojson")
def roads_osm_geojson(
    lat: float,
    lon: float,
    radius_m: int = Query(5000, ge=500, le=20000),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Road centrelines around a point from OSM, for when no SHP roads are loaded.

    The browser measures the distance to the nearest road itself, so the
    formula works without an uploaded roads file.
    """
    del current_user
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректные координаты.")
    return roads_geojson_from_osm(lat, lon, radius_m)


@lru_cache(maxsize=2)
def _load_roads_for_highlight(path_text: str):
    import geopandas as gpd

    path = Path(path_text)
    if not path.exists():
        raise RoadDataError(f"Дорожный слой не найден: {path}")
    frame = gpd.read_file(path)
    if frame.crs is None:
        raise RoadDataError(f"У дорожного слоя отсутствует CRS: {path}")
    return frame.to_crs("EPSG:4326")


@app.get("/roads/highlight/geojson")
def bright_roads_geojson(
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Get visible road vectors from the user's SHP or bundled customer roads."""
    del current_user
    if not (-90 <= min_lat < max_lat <= 90 and -180 <= min_lon < max_lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректная область дорог.")
    if ROADS_SHP_PATH.exists():
        path = ROADS_SHP_PATH
        source = "uploaded-shapefile"
    elif REFERENCE_ROADS_SHP_PATH.exists():
        path = REFERENCE_ROADS_SHP_PATH
        source = "customer-reference"
    else:
        raise HTTPException(status_code=503, detail="Нет загруженного или резервного дорожного SHP.")
    try:
        frame = _load_roads_for_highlight(str(path))
        window = box(min_lon, min_lat, max_lon, max_lat)
        subset = frame[frame.geometry.intersects(window)].copy()
        if subset.empty:
            return {"type": "FeatureCollection", "features": [], "source": source}
        tolerance = max(0.000005, min((max_lon - min_lon) / 1400, 0.0005))
        line_parts = []
        other_features = []
        for geometry in subset.geometry:
            clipped = geometry.intersection(window)
            if clipped.is_empty:
                continue
            simplified = clipped.simplify(tolerance, preserve_topology=False)
            if simplified.geom_type == "LineString":
                if len(simplified.coords) >= 2:
                    line_parts.append(simplified)
            elif simplified.geom_type == "MultiLineString":
                line_parts.extend(
                    part for part in simplified.geoms if len(part.coords) >= 2
                )
            elif simplified.geom_type in {"Polygon", "MultiPolygon"}:
                other_features.append({
                    "type": "Feature",
                    "geometry": mapping(simplified),
                    "properties": {"_source": source},
                })
        features = []
        if line_parts:
            features.append({
                "type": "Feature",
                "geometry": {
                    "type": "MultiLineString",
                    "coordinates": [
                        [[float(x), float(y)] for x, y, *_ in part.coords]
                        for part in line_parts
                    ],
                },
                "properties": {"_source": source, "segments": len(line_parts)},
            })
        features.extend(other_features)
        return {"type": "FeatureCollection", "features": features, "source": source}
    except RoadDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=503, detail=f"Не удалось прочитать дорожный слой: {error}") from error


@app.get("/layers/{layer}/geojson")
def thematic_layer_geojson(
    layer: Literal["rivers", "water"],
    lat: float,
    lon: float,
    radius_m: int = Query(10000, ge=500, le=50000),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Return a validated local thematic layer, with OSM as an explicit fallback."""
    del current_user
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректные координаты.")
    path = RIVERS_SHP_PATH if layer == "rivers" else WATER_SHP_PATH
    if path.exists():
        try:
            import geopandas as gpd
            from shapely.geometry import box

            gdf = gpd.read_file(path)
            if gdf.crs is None:
                raise ValueError("У слоя отсутствует CRS (.prj).")
            gdf = gdf.to_crs("EPSG:4326")
            lat_delta = radius_m / 111320.0
            lon_delta = radius_m / max(1.0, 111320.0 * abs(math.cos(math.radians(lat))))
            window = box(lon - lon_delta, lat - lat_delta, lon + lon_delta, lat + lat_delta)
            subset = gdf[gdf.geometry.intersects(window)].copy()
            payload = json.loads(subset.to_json())
            payload["source"] = "local"
            for feature in payload.get("features", []):
                feature.setdefault("properties", {})["source"] = "local"
            return payload
        except Exception as error:
            raise HTTPException(status_code=503, detail=f"Локальный слой повреждён: {error}") from error
    return thematic_geojson_from_osm(
        lat,
        lon,
        radius_m,
        "waterways" if layer == "rivers" else "water",
    )



_AI_PROB_BASE = 0.005
_AI_PROB_SCALE = 0.30
_AI_PROB_EXP = 1.6

def _optional_settlements_cache():
    """Load the optional settlements SHP once; return ``None`` if absent."""
    cache = get_settlements_cache()
    if cache is None:
        try:
            cache = build_settlements_cache(SETTLEMENTS_SHP_PATH, METRIC_CRS)
        except SettlementDataError:
            return None
    return cache


def _ai_probability(risk_score: float) -> float:
    """Calibrate the image model's 0..1 risk score to a point probability.

    The image classifier is a land-cover/fire-risk classifier, not a calibrated
    ignition forecast.  This monotone mapping keeps its ranking while placing
    the result on a plausible 0.5–30% scale for the current fire season.
    """
    score = max(0.0, min(1.0, float(risk_score or 0.0)))
    return min(0.95, _AI_PROB_BASE + _AI_PROB_SCALE * (score**_AI_PROB_EXP))


def _build_ai_summary(
    lat: float,
    lon: float,
    p_fire: float,
    *,
    ai_label: str | None = None,
) -> str:
    label = f", класс «{ai_label}»" if ai_label else ""
    return (
        f"{(p_fire * 100.0):.1f}% по снимку{label} "
        f"(широта {lat:.4f}, долгота {lon:.4f})"
    )


def _build_ai_explanation(
    *,
    lat: float,
    lon: float,
    p_ai: float,
    ai: dict,
    tile: dict,
) -> dict:
    """Explain the point-level image-model method and its calibration."""
    return {
        "method": "ai",
        "equation": (
            f"P_AI = {_AI_PROB_BASE:.3f} + {_AI_PROB_SCALE:.2f} · "
            f"risk_score^{_AI_PROB_EXP:.1f}"
        ),
        "coordinates": {"lat": lat, "lon": lon},
        "ai": {
            "label": "Предобученная модель SigLIP2",
            "model_id": ai["model_id"],
            "predicted": ai["predicted"],
            "predicted_ru": ai["predicted_ru"],
            "confidence": ai["confidence"],
            "risk_score": ai["risk_score"],
            "probabilities": ai["probabilities"],
            "tile": {
                "z": tile["z"],
                "x": tile["x"],
                "y": tile["y"],
                "url": tile["url"],
            },
        },
        "final": {
            "label": "Вероятность возгорания по снимку",
            "formula": (
                f"P_AI = {_AI_PROB_BASE:.3f} + {_AI_PROB_SCALE:.2f} · "
                f"risk_score^{_AI_PROB_EXP:.1f}"
            ),
            "result": p_ai,
            "terms": [
                {"name": "Класс модели", "value": ai["predicted_ru"]},
                {"name": "Уверенность", "value": ai["confidence"]},
                {"name": "Индекс риска (0..1)", "value": ai["risk_score"]},
                {"name": "P_AI", "value": p_ai},
            ],
        },
    }


@app.get("/risk/point", response_model=PointRiskOut)
def point_risk(
    lat: float,
    lon: float,
    method: Literal["formula", "ai", "ml"] = "formula",
    area_ha: float = Query(1.0, gt=0, le=1_000_000),
    road_distance_m: float | None = Query(None, ge=0),
    settlement_distance_m: float | None = Query(None, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PointRiskOut:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(status_code=400, detail="Некорректные координаты.")

    cache = get_roads_cache()
    if cache is None:
        try:
            cache = build_roads_cache(ROADS_SHP_PATH, METRIC_CRS)
        except RoadDataError:
            # The SHP layer is optional: the formula can fall back to OSM,
            # and the AI method does not need roads at all.
            cache = None

    roads_metric = cache.roads_metric if cache is not None else None
    point_metric = None
    r = None
    if cache is not None:
        transformer = Transformer.from_crs(
            "EPSG:4326", cache.metric_crs, always_xy=True
        )
        x, y = transformer.transform(lon, lat)
        point_metric = Point(x, y)
        r = distance_to_nearest_road(point_metric, roads_metric, cache.tree)

    influence = road_influence(r, R0_METERS) if r is not None else 0.0
    road_source = "shp" if r is not None else "none"

    if method == "ml":
        try:
            ml = point_fire_probability(lat, lon)
        except FireMLError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

        features = ml["features"]
        probability = ml["probability"]
        percent = probability * 100.0
        level_code, level_ru = risk_level_from_percent(percent)
        road_m = features["dist_road_m"]
        settlement_m = features["dist_settlement_m"]
        fallback = ml.get("mode") == "formula_fallback"
        if fallback:
            summary = (
                f"Годовая вероятность крупного антропогенного пожара (более 200 га) "
                f"{format_percent(percent)}% ({level_ru}) на 1 га по реестровой калибровке."
            )
            reason = (
                f"Слои заказчика не установлены, поэтому ИИ-метод использовал резервную "
                f"реестровую формулу (коэффициенты по ИСДМ): {format_percent(percent)}% за год "
                f"на 1 га. Расстояния: дорога {road_m:.0f} м, населённый пункт "
                f"{settlement_m:.0f} м (OSM). {LARGE_FIRE_NOTE}"
            )
            model_info = {
                "name": "Реестровая формула (коэффициенты по ИСДМ), резервный режим",
                "training": (
                    "Коэффициенты затухания подобраны на пожарах 2000–2025 (Бурятия). "
                    "Расстояния до дороги и населённого пункта взяты из OSM."
                ),
                "fallback_reason": ml.get("fallback_reason"),
            }
            assumptions = [
                LARGE_FIRE_NOTE,
                "Слои заказчика (дороги NexGIS, населённые пункты, железные дороги, районы) "
                "не установлены, поэтому вместо градиентного бустинга применена реестровая формула.",
                "Расстояния до дороги и населённого пункта считаются по OSM на сервере.",
                "Железные дороги, район и месяц в резервном режиме не учитываются.",
                "Чтобы включить полную ИИ-модель, задайте FIRE_ML_DATA_DIR с Shapefile заказчика.",
            ]
        else:
            summary = (
                f"Годовая вероятность крупного антропогенного пожара (более 200 га) "
                f"{format_percent(percent)}% ({level_ru}) на 1 га по модели реестра ИСДМ."
            )
            reason = (
                f"ИИ-модель по реестру ИСДМ (Бурятия, 2000–2025): шанс крупного антропогенного пожара "
                f"{format_percent(percent)}% за год на 1 га. Учтены расстояния до дороги "
                f"({road_m:.0f} м), населённого пункта ({settlement_m:.0f} м), железной "
                f"дороги, район и месяц. {LARGE_FIRE_NOTE}"
            )
            model_info = {
                "name": "Градиентный бустинг (HistGradientBoosting) по реестру ИСДМ",
                "training": (
                    "Пожары 2000–2025 (Бурятия), фон 1:1 из случайных точек. "
                    "Проверка на 2021–2025 (ROC-AUC 0.83)."
                ),
            }
            assumptions = [
                LARGE_FIRE_NOTE,
                "Интенсивность получена из модели шансов по числу пожаров в год и площади региона.",
                "Признаки считаются на сервере по слоям заказчика, карта не нужна.",
                "Месяц берётся текущий; сезон влияет на результат заметно.",
                "Реестр содержит пожары больше 200 га, мелкие пожары не учтены.",
            ]
        explanation = {
            "method": "ml",
            "model": model_info,
            "coordinates": {"lat": lat, "lon": lon},
            "features": [
                {"key": name, "value": value} for name, value in features.items()
            ],
            "result": {
                "lambda_per_ha_year": ml["intensity_per_ha_year"],
                "intensity_per_ha_year": ml["intensity_per_ha_year"],
                "probability": probability,
                "percent": percent,
            },
            "risk_level": {
                "code": level_code,
                "label_ru": level_ru,
                "thresholds_percent": thresholds_text(FORMULA_RISK_THRESHOLDS),
            },
            "assumptions": assumptions,
        }

        record_fire_risk(
            db,
            username=current_user.username,
            lat=lat,
            lon=lon,
            fire_probability=probability,
            risk_level=level_code,
            summary=summary,
            explanation=explanation,
        )

        return PointRiskOut(
            lat=lat,
            lon=lon,
            method="ml",
            road_distance_m=road_m,
            settlement_distance_m=settlement_m,
            road_influence=math.exp(-BETA * road_m),
            road_source="ml",
            base_probability=probability,
            fire_probability=probability,
            risk_level=level_code,
            risk_level_ru=level_ru,
            risk_reason=reason,
            summary=summary,
            area_ha=1.0,
            explanation=explanation,
        )

    if method == "ai":
        status = model_status()
        if status["state"] in {"not_loaded", "loading"}:
            start_preload()
            raise HTTPException(
                status_code=503,
                detail=(
                    "ИИ-модель ещё загружается. Первый запуск может занять "
                    "несколько минут — повторите расчёт после подготовки модели."
                ),
            )
        if status["state"] != "ready":
            raise HTTPException(
                status_code=503,
                detail=status.get("error")
                or "ИИ-модель недоступна. Проверьте её состояние в разделе «ИИ-оценка снимка».",
            )

        try:
            tile = fetch_satellite_tile(lat, lon)
            ai = classify_image_bytes(tile["data"])
        except (SatelliteTileError, FireImageModelError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

        p_ai = _ai_probability(float(ai.get("risk_score") or 0.0))
        level = risk_level_from_probability(p_ai * 100.0)
        summary = _build_ai_summary(
            lat, lon, p_ai, ai_label=ai.get("predicted_ru")
        )
        explanation = _build_ai_explanation(
            lat=lat, lon=lon, p_ai=p_ai, ai=ai, tile=tile
        )
        reason = (
            f"ИИ-модель по космоснимку участка: класс «{ai.get('predicted_ru')}», "
            f"уверенность {(float(ai.get('confidence') or 0.0) * 100):.1f}%, "
            f"индекс риска {(float(ai.get('risk_score') or 0.0) * 100):.0f}%. "
            f"Итоговая вероятность {p_ai * 100:.1f}% в текущем пожароопасном сезоне."
        )

        record_fire_risk(
            db,
            username=current_user.username,
            lat=lat,
            lon=lon,
            fire_probability=p_ai,
            risk_level=level,
            summary=summary,
            explanation=explanation,
        )

        return PointRiskOut(
            lat=lat,
            lon=lon,
            method="ai",
            road_distance_m=r,
            settlement_distance_m=None,
            road_influence=influence,
            road_source=road_source,
            base_probability=p_ai,
            fire_probability=p_ai,
            risk_level=level,
            risk_reason=reason,
            summary=summary,
            explanation=explanation,
        )

    # Formula method: annual probability from the exponential distance-decay
    # model.  The Leaflet map module measures the two distances against the
    # displayed layers and sends them as query parameters; SHP/OSM remain a
    # defensive fallback for direct API calls.
    settlements = _optional_settlements_cache()
    try:
        point_result = calculate_point_fire_probability(
            lat,
            lon,
            area_ha=area_ha,
            roads=cache,
            settlements=settlements,
            road_distance_m=road_distance_m,
            settlement_distance_m=settlement_distance_m,
            osm_lookup=nearest_distances_from_osm,
        )
    except DistanceDataError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    result = point_result.result
    explanation = result.explanation()
    explanation["coordinates"] = {"lat": lat, "lon": lon}
    explanation["distance_sources"] = {
        "road": point_result.road.source,
        "settlement": point_result.settlement.source,
    }
    summary = result.summary()
    source_labels = {
        "map": "слои карты",
        "shp": "SHP",
        "osm": "OSM (резерв)",
        "none": "нет данных",
    }
    reason = (
        f"Формула: λ = {LAMBDA0:g} · exp(−{BETA:g} · "
        f"{result.road_distance_m:.0f} м) · exp(−{GAMMA:g} · "
        f"{result.settlement_distance_m:.0f} м) = "
        f"{result.lambda_per_ha_year:.8f} пож./(га·год); "
        f"P = {format_percent(result.percent)}% за год на "
        f"{result.area_ha:g} га. Уровень: {result.risk_level_ru}. "
        f"Источник расстояний: {source_labels.get(point_result.road.source, point_result.road.source)} "
        f"и {source_labels.get(point_result.settlement.source, point_result.settlement.source)}."
    )

    record_fire_risk(
        db,
        username=current_user.username,
        lat=lat,
        lon=lon,
        fire_probability=result.probability,
        risk_level=result.risk_level,
        summary=summary,
        explanation=explanation,
    )

    return PointRiskOut(
        lat=lat,
        lon=lon,
        method="formula",
        road_distance_m=result.road_distance_m,
        settlement_distance_m=result.settlement_distance_m,
        road_influence=result.road_decay,
        road_source=point_result.road.source,
        base_probability=result.probability,
        fire_probability=result.probability,
        risk_level=result.risk_level,
        risk_level_ru=result.risk_level_ru,
        risk_reason=reason,
        summary=summary,
        area_ha=result.area_ha,
        explanation=explanation,
    )


@app.get("/risk/history", response_model=list[FireRiskRecordOut])
def risk_history(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    del current_user
    records = db.query(FireRiskRecord).order_by(FireRiskRecord.created_at.desc()).all()
    return [record.to_out() for record in records]


@app.get("/ai/fire-risk/status", response_model=FireModelStatusOut)
def ai_fire_risk_status(
    current_user: User = Depends(get_current_user),
) -> FireModelStatusOut:
    """Report whether the pretrained image fire-risk model is ready."""
    del current_user
    return FireModelStatusOut(**model_status())


@app.post("/ai/fire-risk/preload", response_model=FireModelStatusOut)
def ai_fire_risk_preload(
    current_user: User = Depends(get_current_user),
) -> FireModelStatusOut:
    """Start loading the pretrained model in the background."""
    del current_user
    return FireModelStatusOut(**start_preload())


@app.post("/ai/fire-risk/image", response_model=FireImageRiskOut)
async def ai_fire_risk_image(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
) -> FireImageRiskOut:
    """Classify an uploaded image with the pretrained fire-risk model."""
    del current_user
    data = await file.read()
    try:
        result = classify_image_bytes(data)
    except FireImageModelError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return FireImageRiskOut(**result)


@app.post("/uploads", response_model=UploadOut)
async def create_upload(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    tile_z: str = Form(default=""),
    tile_x: str = Form(default=""),
    tile_y: str = Form(default=""),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    def parse_tile_value(raw_value: str, field_name: str) -> int:
        value = (raw_value or "").strip()
        if value == "":
            return 0
        try:
            return int(value)
        except ValueError as error:
            raise HTTPException(
                status_code=400, detail=f"Неверное значение {field_name}: {raw_value}"
            ) from error

    parsed_tile_z = parse_tile_value(tile_z, "tile_z")
    parsed_tile_x = parse_tile_value(tile_x, "tile_x")
    parsed_tile_y = parse_tile_value(tile_y, "tile_y")

    extension = Path(file.filename).suffix.lower()
    if extension not in TIFF_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Поддерживаются только TIFF и GeoTIFF.")
    title = (title or "").strip() or Path(file.filename).stem
    content = await file.read()
    stem = uuid4().hex
    source_destination = UPLOAD_DIR / f"{stem}{extension}"
    source_destination.write_bytes(content)
    destination = source_destination
    geo_bounds = None
    if extension in TIFF_EXTENSIONS:
        # U-Net works on RGB PNG; the TIFF georeference is stored with the upload.
        png_path = UPLOAD_DIR / f"{stem}.png"
        try:
            geo_bounds = convert_tiff_snapshot(source_destination, png_path)
        except SnapshotError as error:
            source_destination.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=str(error)) from error
        destination = png_path
    try:
        # Imported lazily so the app still starts without the heavy AI stack.
        from .road_inference import RoadInferenceError, run_road_segmentation

        run_road_segmentation(destination, PREDICTION_DIR)
    except RoadInferenceError as error:
        if destination.exists():
            destination.unlink()
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        if destination.exists():
            destination.unlink()
        raise HTTPException(status_code=500, detail=f"Ошибка инференса дорог: {error}") from error

    upload = Upload(
        title=title,
        file_path=str(destination),
        source_file_path=str(source_destination) if destination != source_destination else None,
        tile_z=parsed_tile_z,
        tile_x=parsed_tile_x,
        tile_y=parsed_tile_y,
        uploaded_by=current_user.username,
        geo_south=geo_bounds[0] if geo_bounds else None,
        geo_west=geo_bounds[1] if geo_bounds else None,
        geo_north=geo_bounds[2] if geo_bounds else None,
        geo_east=geo_bounds[3] if geo_bounds else None,
    )
    db.add(upload)
    db.commit()
    db.refresh(upload)
    _write_audit(
        db,
        current_user,
        "upload",
        "snapshot",
        upload.id,
        {
            "title": upload.title,
            "filename": Path(file.filename).name,
            "geo_bounds": geo_bounds,
        },
    )
    _write_audit(
        db,
        current_user,
        "recognition",
        "roads",
        upload.id,
        {
            "model": "OpenEarthMap road segmentation",
            "mask": bool(_prediction_paths(upload)[0].exists()),
            "overlay": bool(_prediction_paths(upload)[1].exists()),
        },
    )
    db.commit()
    return serialize_upload(upload)


@app.get("/uploads", response_model=list[UploadOut])
def list_uploads(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    del current_user
    items = db.query(Upload).order_by(Upload.created_at.desc()).all()
    return [serialize_upload(item) for item in items]


@app.get("/analytics/summary", response_model=AnalyticsSummaryOut)
def analytics_summary(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    del current_user
    items = db.query(Upload).order_by(Upload.created_at.desc()).all()
    return build_analytics_summary(items, PREDICTION_DIR)


@app.get("/uploads/{upload_id}/mask")
def get_upload_mask(upload_id: int, db: Session = Depends(get_db)):
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Upload not found")
    mask_path, _ = _prediction_paths(upload)
    if not mask_path.exists():
        raise HTTPException(status_code=404, detail="Mask not found")
    return FileResponse(mask_path)


@app.get("/uploads/{upload_id}/roads-overlay")
def get_upload_roads_overlay(upload_id: int, db: Session = Depends(get_db)):
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Upload not found")
    mask_path, _ = _prediction_paths(upload)
    if not mask_path.exists():
        raise HTTPException(status_code=404, detail="Mask not found")
    roads_path = _roads_overlay_path(upload)
    if not roads_path.exists():
        build_road_overlay(mask_path, roads_path)
    return FileResponse(roads_path)


@app.get("/uploads/{upload_id}/overlay")
def get_upload_overlay(upload_id: int, db: Session = Depends(get_db)):
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Upload not found")
    _, overlay_path = _prediction_paths(upload)
    if not overlay_path.exists():
        raise HTTPException(status_code=404, detail="Overlay not found")
    return FileResponse(overlay_path)


@app.post("/uploads/{upload_id}/vectorize")
def vectorize_upload(
    upload_id: int,
    object_type: Literal["road", "water"] = "road",
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Create reviewable vector features from a georeferenced segmentation mask."""
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Снимок не найден.")
    if current_user.role != "admin" and upload.uploaded_by != current_user.username:
        raise HTTPException(status_code=403, detail="Снимок принадлежит другому пользователю.")
    if object_type != "road":
        raise HTTPException(
            status_code=503,
            detail=(
                "Текущая нейросетевая модель поддерживает только дороги. "
                "Подключите multi-class segmentation-модель для water/settlement."
            ),
        )
    if None in (upload.geo_south, upload.geo_west, upload.geo_north, upload.geo_east):
        raise HTTPException(status_code=422, detail="Для векторизации нужна геопривязка GeoTIFF.")
    mask_path, _ = _prediction_paths(upload)
    try:
        result = vectorize_mask(
            mask_path,
            [upload.geo_south, upload.geo_west, upload.geo_north, upload.geo_east],
            object_type=object_type,
        )
    except VectorizationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    for feature in result["features"]:
        db_feature = VectorFeature(
            upload_id=upload.id,
            object_type=object_type,
            source="neural_segmentation",
            geometry_json=json.dumps(feature["geometry"], ensure_ascii=False),
            confidence=feature["properties"].get("confidence"),
            review_status="review",
        )
        db.add(db_feature)
        db.flush()
        feature["properties"]["database_id"] = db_feature.id
    _write_audit(db, current_user, "vectorize", "upload", upload.id)
    db.commit()
    return result


@app.get("/uploads/{upload_id}/thematic-capabilities")
def thematic_capabilities(
    upload_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Снимок не найден.")
    if current_user.role != "admin" and upload.uploaded_by != current_user.username:
        raise HTTPException(status_code=403, detail="Снимок принадлежит другому пользователю.")
    return {
        "road": {"available": True, "model": "OpenEarthMap road segmentation"},
        "water": {
            "available": False,
            "reason": "В репозитории нет подключённой multi-class модели водных объектов.",
        },
        "settlement": {
            "available": False,
            "reason": "В репозитории нет подключённой multi-class модели населённых пунктов.",
        },
        "manual_review_required": True,
    }


@app.get("/vectors/geojson")
def list_vectors(
    upload_id: int | None = None,
    object_type: Literal["road", "water"] | None = None,
    review_status: Literal["review", "approved", "rejected"] | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    query = db.query(VectorFeature).join(Upload, VectorFeature.upload_id == Upload.id)
    if current_user.role != "admin":
        query = query.filter(Upload.uploaded_by == current_user.username)
    if upload_id is not None:
        query = query.filter(VectorFeature.upload_id == upload_id)
    if object_type is not None:
        query = query.filter(VectorFeature.object_type == object_type)
    if review_status is not None:
        query = query.filter(VectorFeature.review_status == review_status)
    features = []
    for item in query.order_by(VectorFeature.created_at.desc()).all():
        features.append({
            "type": "Feature",
            "id": item.id,
            "geometry": json.loads(item.geometry_json),
            "properties": {
                "upload_id": item.upload_id,
                "object_type": item.object_type,
                "source": item.source,
                "confidence": item.confidence,
                "review_status": item.review_status,
            },
        })
    return {"type": "FeatureCollection", "features": features, "source": "neural_segmentation"}


@app.get("/vectors/export")
def export_vectors(
    format: Literal["shp", "osm"] = "shp",
    object_type: Literal["road", "water", "settlement"] | None = None,
    review_status: Literal["review", "approved", "rejected"] = "approved",
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    query = db.query(VectorFeature).join(Upload, VectorFeature.upload_id == Upload.id)
    if current_user.role != "admin":
        query = query.filter(Upload.uploaded_by == current_user.username)
    query = query.filter(VectorFeature.review_status == review_status)
    if object_type:
        query = query.filter(VectorFeature.object_type == object_type)
    items = query.order_by(VectorFeature.id).all()
    if not items:
        raise HTTPException(status_code=404, detail="Нет объектов с указанным статусом проверки.")
    suffix = "zip" if format == "shp" else "osm"
    destination = PREDICTION_DIR / f"vectors_{object_type or 'all'}_{review_status}.{suffix}"
    try:
        if format == "shp":
            export_shapefile(items, destination, object_type or "spacevision")
            media_type = "application/zip"
        else:
            export_osm_xml(items, destination)
            media_type = "application/xml"
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=500, detail=f"Ошибка экспорта: {error}") from error
    return FileResponse(destination, media_type=media_type, filename=destination.name)


@app.get("/uploads/{upload_id}/vector-overlay")
def vector_overlay(
    upload_id: int,
    review_status: Literal["review", "approved", "rejected"] = "approved",
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Снимок не найден.")
    if current_user.role != "admin" and upload.uploaded_by != current_user.username:
        raise HTTPException(status_code=403, detail="Снимок принадлежит другому пользователю.")
    bounds = [upload.geo_south, upload.geo_west, upload.geo_north, upload.geo_east]
    if None in bounds:
        raise HTTPException(status_code=422, detail="Для оверлея нужна геопривязка снимка.")
    items = db.query(VectorFeature).filter(
        VectorFeature.upload_id == upload_id,
        VectorFeature.review_status == review_status,
    ).all()
    if not items:
        raise HTTPException(status_code=404, detail="Нет векторных объектов для оверлея.")
    destination = PREDICTION_DIR / f"{Path(upload.file_path).stem}_vectors.png"
    try:
        build_colored_overlay(Path(upload.file_path), items, bounds, destination)
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=500, detail=f"Ошибка построения оверлея: {error}") from error
    return FileResponse(destination, media_type="image/png")


@app.post("/vectors/{feature_id}/review")
def review_vector(
    feature_id: int,
    status: Literal["approved", "rejected"],
    current_user: User = Depends(require_roles("admin", "regional")),
    db: Session = Depends(get_db),
) -> dict:
    feature = db.query(VectorFeature).filter(VectorFeature.id == feature_id).first()
    if not feature:
        raise HTTPException(status_code=404, detail="Векторный объект не найден.")
    feature.review_status = status
    _write_audit(db, current_user, "review", "vector_feature", feature.id)
    db.commit()
    return {"id": feature.id, "review_status": feature.review_status}


@app.get("/tiles/{z}/{x}/{y}")
def get_tile(z: int, x: int, y: int, db: Session = Depends(get_db)):
    tile = (
        db.query(Upload)
        .filter(Upload.tile_z == z, Upload.tile_x == x, Upload.tile_y == y)
        .order_by(Upload.created_at.desc())
        .first()
    )
    if not tile:
        raise HTTPException(status_code=404, detail="Tile not found")
    return FileResponse(tile.file_path)

