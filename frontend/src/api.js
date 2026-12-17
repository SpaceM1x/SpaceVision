const API_URL =
  import.meta.env.VITE_API_URL || `${window.location.protocol}//${window.location.hostname}:8000`;
const heatmapCache = new Map();
const heatmapImageCache = new Map();

async function parseResponse(response) {
  if (!response.ok) {
    const text = await response.text();
    let message = text || "Ошибка API";
    try {
      const data = JSON.parse(text);
      if (data && typeof data.detail === "string") {
        message = data.detail;
      } else if (data && Array.isArray(data.detail)) {
        message = data.detail.map((item) => item.msg || String(item)).join("; ");
      }
    } catch {
      // The body is not JSON — keep the raw text.
    }
    throw new Error(message);
  }
  return response.json();
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 12000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

export async function login(username, password) {
  const response = await fetchWithTimeout(`${API_URL}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  return parseResponse(response);
}

export async function getRoads(token) {
  const response = await fetchWithTimeout(
    `${API_URL}/roads/geojson`,
    {
      headers: { Authorization: `Bearer ${token}` },
    },
    60000
  );
  return parseResponse(response);
}

export async function getRoadsStatus(token) {
  const response = await fetchWithTimeout(`${API_URL}/roads/status`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function uploadRoads(formData, token) {
  const response = await fetchWithTimeout(
    `${API_URL}/roads/upload`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body: formData,
    },
    120000
  );
  return parseResponse(response);
}

export async function clearRoads(token) {
  const response = await fetchWithTimeout(`${API_URL}/roads`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function getPointRisk(
  token,
  lat,
  lon,
  method = "formula",
  areaHa = 1,
  distances = {}
) {
  const params = new URLSearchParams({
    lat: String(lat),
    lon: String(lon),
    method,
  });
  if (method === "formula") {
    params.set("area_ha", String(areaHa));
    if (distances.roadDistanceM != null) {
      params.set("road_distance_m", String(distances.roadDistanceM));
    }
    if (distances.settlementDistanceM != null) {
      params.set("settlement_distance_m", String(distances.settlementDistanceM));
    }
  }
  const response = await fetchWithTimeout(
    `${API_URL}/risk/point?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
    },
    120000
  );
  return parseResponse(response);
}

export async function getSettlements(token, lat, lon, radiusM = 40000) {
  const params = new URLSearchParams({
    lat: String(lat),
    lon: String(lon),
    radius_m: String(radiusM),
  });
  const response = await fetchWithTimeout(
    `${API_URL}/settlements/geojson?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
    },
    30000
  );
  return parseResponse(response);
}

export async function getOsmRoads(token, lat, lon, radiusM = 5000) {
  const params = new URLSearchParams({
    lat: String(lat),
    lon: String(lon),
    radius_m: String(radiusM),
  });
  const response = await fetchWithTimeout(
    `${API_URL}/roads/osm/geojson?${params.toString()}`,
    {
      headers: { Authorization: `Bearer ${token}` },
    },
    30000
  );
  return parseResponse(response);
}

export async function getFireStatistics(token) {
  const response = await fetchWithTimeout(
    `${API_URL}/stats/fires`,
    {
      headers: { Authorization: `Bearer ${token}` },
    },
    30000
  );
  return parseResponse(response);
}

export async function getFireModelStatus(token) {
  const response = await fetchWithTimeout(`${API_URL}/ai/fire-risk/status`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function preloadFireModel(token) {
  const response = await fetchWithTimeout(`${API_URL}/ai/fire-risk/preload`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function classifyFireImage(formData, token) {
  // The first request may load a ~370 MB model on the server.
  const response = await fetchWithTimeout(
    `${API_URL}/ai/fire-risk/image`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body: formData,
    },
    600000
  );
  return parseResponse(response);
}

export async function getUploads(token) {
  const response = await fetchWithTimeout(`${API_URL}/uploads`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function uploadTile(formData, token) {
  // The first request may download and load the road segmentation model.
  const response = await fetchWithTimeout(
    `${API_URL}/uploads`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body: formData,
    },
    600000
  );
  return parseResponse(response);
}

export async function getAnalyticsSummary(token) {
  const response = await fetchWithTimeout(`${API_URL}/analytics/summary`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function getRiskHistory(token) {
  const response = await fetchWithTimeout(`${API_URL}/risk/history`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function getThematicLayer(token, layer, lat, lon, radiusM = 10000) {
  const params = new URLSearchParams({ lat: String(lat), lon: String(lon), radius_m: String(radiusM) });
  const response = await fetchWithTimeout(
    `${API_URL}/layers/${layer}/geojson?${params}`,
    { headers: { Authorization: `Bearer ${token}` } },
    30000
  );
  return parseResponse(response);
}

export async function getFireWeather(token, lat, lon) {
  const params = new URLSearchParams({ lat: String(lat), lon: String(lon) });
  const response = await fetchWithTimeout(`${API_URL}/weather/fire-danger?${params}`, {
    headers: { Authorization: `Bearer ${token}` },
  }, 15000);
  return parseResponse(response);
}

export async function forecastFireSpread(token, payload) {
  const response = await fetchWithTimeout(`${API_URL}/fires/spread`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  }, 15000);
  return parseResponse(response);
}

export async function getActiveFires(token, status = "active") {
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  const response = await fetchWithTimeout(`${API_URL}/fires/active${query}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function getHistoricalFires(token, options = {}) {
  const params = new URLSearchParams({ limit: String(options.limit ?? 1000) });
  const response = await fetchWithTimeout(`${API_URL}/fires/historical/geojson?${params}`, {
    headers: { Authorization: `Bearer ${token}` },
  }, 60000);
  return parseResponse(response);
}

export async function getBrightRoads(token, bounds) {
  const params = new URLSearchParams({
    min_lat: String(bounds.minLat),
    min_lon: String(bounds.minLon),
    max_lat: String(bounds.maxLat),
    max_lon: String(bounds.maxLon),
  });
  const response = await fetchWithTimeout(
    `${API_URL}/roads/highlight/geojson?${params}`,
    { headers: { Authorization: `Bearer ${token}` } },
    30000
  );
  return parseResponse(response);
}

export async function getActivityHistory(token) {
  const response = await fetchWithTimeout(`${API_URL}/activity/history?limit=500`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function clearMyUploadedData(token) {
  const response = await fetchWithTimeout(`${API_URL}/account/data`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  }, 60000);
  return parseResponse(response);
}

export async function getHistoricalFireHeatmap(token, bounds, cellDegrees = 0.035) {
  const rounded = {
    minLat: Number(bounds.minLat.toFixed(3)),
    minLon: Number(bounds.minLon.toFixed(3)),
    maxLat: Number(bounds.maxLat.toFixed(3)),
    maxLon: Number(bounds.maxLon.toFixed(3)),
  };
  const cacheKey = [
    rounded.minLat, rounded.minLon, rounded.maxLat, rounded.maxLon, cellDegrees,
  ].join(":");
  if (heatmapCache.has(cacheKey)) return heatmapCache.get(cacheKey);
  const params = new URLSearchParams({
    min_lat: String(rounded.minLat),
    min_lon: String(rounded.minLon),
    max_lat: String(rounded.maxLat),
    max_lon: String(rounded.maxLon),
    cell_degrees: String(cellDegrees),
  });
  const response = await fetchWithTimeout(
    `${API_URL}/fires/historical/heatmap?${params}`,
    { headers: { Authorization: `Bearer ${token}` } },
    60000
  );
  const result = await parseResponse(response);
  heatmapCache.set(cacheKey, result);
  if (heatmapCache.size > 24) heatmapCache.delete(heatmapCache.keys().next().value);
  return result;
}

export async function getHistoricalFireHeatmapImage(token, bounds, width = 384) {
  const rounded = {
    minLat: Number(bounds.minLat.toFixed(3)),
    minLon: Number(bounds.minLon.toFixed(3)),
    maxLat: Number(bounds.maxLat.toFixed(3)),
    maxLon: Number(bounds.maxLon.toFixed(3)),
  };
  const cacheKey = [
    rounded.minLat, rounded.minLon, rounded.maxLat, rounded.maxLon, width,
  ].join(":");
  if (heatmapImageCache.has(cacheKey)) return heatmapImageCache.get(cacheKey);
  const params = new URLSearchParams({
    min_lat: String(rounded.minLat),
    min_lon: String(rounded.minLon),
    max_lat: String(rounded.maxLat),
    max_lon: String(rounded.maxLon),
    width: String(width),
  });
  const response = await fetchWithTimeout(
    `${API_URL}/fires/historical/heatmap.png?${params}`,
    { headers: { Authorization: `Bearer ${token}` } },
    30000
  );
  if (!response.ok) return parseResponse(response);
  const result = {
    url: URL.createObjectURL(await response.blob()),
    bounds: rounded,
    fireCount: Number(response.headers.get("X-Historical-Fire-Count") || 0),
  };
  heatmapImageCache.set(cacheKey, result);
  if (heatmapImageCache.size > 12) {
    const oldestKey = heatmapImageCache.keys().next().value;
    const oldest = heatmapImageCache.get(oldestKey);
    if (oldest?.url) URL.revokeObjectURL(oldest.url);
    heatmapImageCache.delete(oldestKey);
  }
  return result;
}

export async function vectorizeUpload(token, uploadId, objectType = "road") {
  const response = await fetchWithTimeout(
    `${API_URL}/uploads/${uploadId}/vectorize?object_type=${encodeURIComponent(objectType)}`,
    { method: "POST", headers: { Authorization: `Bearer ${token}` } },
    120000
  );
  return parseResponse(response);
}

export async function getVectors(token, filters = {}) {
  const params = new URLSearchParams();
  Object.entries(filters).forEach(([key, value]) => {
    if (value != null && value !== "") params.set(key, String(value));
  });
  const response = await fetchWithTimeout(`${API_URL}/vectors/geojson?${params}`, {
    headers: { Authorization: `Bearer ${token}` },
  }, 30000);
  return parseResponse(response);
}

export async function getThematicCapabilities(token, uploadId) {
  const response = await fetchWithTimeout(`${API_URL}/uploads/${uploadId}/thematic-capabilities`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export function vectorExportUrl(token, options = {}) {
  const params = new URLSearchParams({
    format: options.format || "shp",
    review_status: options.reviewStatus || "approved",
  });
  if (options.objectType) params.set("object_type", options.objectType);
  return {
    url: `${API_URL}/vectors/export?${params}`,
    token,
  };
}

export function vectorOverlayUrl(uploadId, reviewStatus = "approved") {
  return `${API_URL}/uploads/${uploadId}/vector-overlay?review_status=${encodeURIComponent(reviewStatus)}`;
}

export async function downloadVectorExport(token, options = {}) {
  const { url } = vectorExportUrl(token, options);
  const response = await fetchWithTimeout(url, {
    headers: { Authorization: `Bearer ${token}` },
  }, 120000);
  if (!response.ok) return parseResponse(response);
  return response.blob();
}

export async function getRegions(token) {
  const response = await fetchWithTimeout(`${API_URL}/regions`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function getFireStations(token, regionId = null) {
  const query = regionId == null ? "" : `?region_id=${encodeURIComponent(regionId)}`;
  const response = await fetchWithTimeout(`${API_URL}/fire-stations${query}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return parseResponse(response);
}

export async function getRiskGrid(token, bounds, options = {}) {
  const params = new URLSearchParams({
    min_lat: String(bounds.minLat),
    min_lon: String(bounds.minLon),
    max_lat: String(bounds.maxLat),
    max_lon: String(bounds.maxLon),
    cell_degrees: String(options.cellDegrees ?? 0.1),
    mode: options.mode ?? "mathematical",
  });
  const response = await fetchWithTimeout(`${API_URL}/risk/grid?${params}`, {
    headers: { Authorization: `Bearer ${token}` },
  }, 60000);
  return parseResponse(response);
}

export { API_URL };
