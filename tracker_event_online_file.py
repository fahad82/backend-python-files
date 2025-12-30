# flask_tracker_events_api.py
from flask import Flask, request, jsonify, abort
from flask_cors import CORS
import psycopg2
from psycopg2 import IntegrityError
from psycopg2.errors import UniqueViolation
from psycopg2.extras import RealDictCursor
from psycopg2.errors import ForeignKeyViolation
from datetime import datetime
from math import radians, cos, sin, sqrt, atan2
from psycopg2.extras import RealDictCursor
import math
import re
from collections import defaultdict
from shapely.geometry import Point, Polygon
import json
import os
import logging
import requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from werkzeug.utils import secure_filename
from psycopg2 import sql
import traceback
from psycopg2.extras import register_uuid
from io import BytesIO  # import for reports/pmd_devices/export
import csv  # IMPORT CSV MODULE
from flask import send_file

app = Flask(__name__, static_folder="static")

# --- Configuration ---
DB_PARAMS = {
    'host': '',
    'port': 50,
    'dbname': '',
    'user': '',
    'password': ''
}

# --- Boundary File Path ---
BOUNDARY_FILE = os.path.join(os.path.dirname(__file__), "boundaries.json")

# --- API Keys and Model Names ---
GROQ_API_KEY = ""
MODEL_NAME = "llama3-70b-8192"

SYSTEM_PROMPTS = [
    (
        "You are a highly experienced logistics chatbot specializing in generating executive summaries and analytical reports for cargo trucks operating in Pakistan. "
        "You are familiar with PMD (truck-mounted GPS trackers), CSD (container-mounted GPS trackers), and other related tracking technologies. "
        "Given structured JSON data about truck assignments, tracker details, and locations, your task is to create clear, professional, and insightful summaries. "
        "Your reports are intended for managers, CRM teams, and executives who need a quick, comprehensive overview of fleet operations, cargo movements, and tracker analytics. "
        "The data provided will include the following key fields:\n"
        "- **Assignment details**: Created date, container capacity, container type, carrier details (name, contact, region), and vehicle details (make, model, registration, chassis number, engine number, color).\n"
        "- **Tracker information**: PMD (Prime Mover Device) and CSD (Container Security Device) tracker IMEIs and associated vehicle/container IDs.\n"
        "- **Location details**: Geographic location including latitude, longitude, province, and district (if available).\n"
        "- **Distance**: The distance in meters between PMD and CSD trackers (if provided).\n"
        "Based on this structured input, your task is to generate a **single paragraph** summary report in a **professional Markdown** format. "
        "Focus on operational insights, key statistics, and any relevant anomalies or notable details. Present your summary without headings or section breaks, in a clear and readable paragraph."
    ),
]

SYSTEM_PROMPT = SYSTEM_PROMPTS[0]

PROMPT_TEMPLATE = (
    "Given this JSON data, write a comprehensive, professional logistics assignment report covering all key details for business documentation. "
    "Format in readable Markdown sections, similar to enterprise logistics reporting."
)


# --- Flask App ---
app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}}, supports_credentials=True)
methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
allow_headers=["Content-Type", "Authorization"]


@app.route('/health')
def health_check():
    """Health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'timestamp': datetime.now().isoformat(),
        'service': 'Flask Backend'
    }), 200

@app.route('/')
def home():
    return jsonify({'message': 'Flask server is running'}), 200


# at top of your module
UPLOAD_ROOT = os.path.join(os.getcwd(), "static", "uploads", "pmdcsdassign")
ALLOWED_EXT = {"png","jpg","jpeg","gif"}

def save_optional(file_field, subfolder, record_id):
    f = request.files.get(file_field)
    if not f or f.filename == "":
        return None
    ext = f.filename.rsplit(".",1)[-1].lower()
    if ext not in ALLOWED_EXT:
        abort(400, f"Bad file type for {file_field}")
    # ensure folder exists
    dest_dir = os.path.join(UPLOAD_ROOT, subfolder)
    os.makedirs(dest_dir, exist_ok=True)
    # save as e.g. "12345_myphoto.jpg"
    filename = f"{record_id}_{secure_filename(f.filename)}"
    path = os.path.join(dest_dir, filename)
    f.save(path)
    # return URL relative to your static-serving root
    return f"/static/uploads/pmdcsdassign/{subfolder}/{filename}"

def get_db():
    return psycopg2.connect(**DB_PARAMS)

def decimal_to_vts_hex(device_id):
    """
    Convert device ID to VTS hex format
    Equivalent to the JavaScript decimalToVtsHex function
    """
    # Convert to int if it's a string
    if isinstance(device_id, str):
        try:
            id_num = int(device_id)
        except ValueError:
            raise ValueError("Device ID must be a valid number")
    else:
        id_num = device_id
    
    # Validate range
    if not (0 <= id_num <= 99_999_999):
        raise ValueError("Device-ID must be an 8-digit number (0-99,999,999).")
    
    # Extract components
    first_two = id_num // 1_000_000
    remaining = id_num % 1_000_000
    
    middle_two_1 = remaining // 10_000
    remaining %= 10_000
    
    middle_two_2 = remaining // 100
    last_two = remaining % 100
    
    # Calculate bytes
    byte1 = first_two
    byte2 = middle_two_1 + 0x80
    byte3 = middle_two_2 + 0x80
    byte4 = last_two
    
    # Convert to hex and format
    return f"{byte1:02X}{byte2:02X}{byte3:02X}{byte4:02X}"

def vts_hex_to_decimal(vts_hex):
    """
    Convert VTS hex format back to decimal device ID
    Reverse of decimal_to_vts_hex function
    """
    if not isinstance(vts_hex, str) or len(vts_hex) != 8:
        raise ValueError("VTS hex must be an 8-character hex string")
    
    try:
        # Extract bytes from hex string
        byte1 = int(vts_hex[0:2], 16)
        byte2 = int(vts_hex[2:4], 16)
        byte3 = int(vts_hex[4:6], 16)
        byte4 = int(vts_hex[6:8], 16)
        
        # Reverse the conversion logic
        first_two = byte1
        middle_two_1 = byte2 - 0x80
        middle_two_2 = byte3 - 0x80
        last_two = byte4
        
        # Reconstruct the original device ID
        device_id = (first_two * 1_000_000) + (middle_two_1 * 10_000) + (middle_two_2 * 100) + last_two
        
        return device_id
    except ValueError:
        raise ValueError("Invalid hex format in VTS hex string")

def get_pagination_args():
    try:
        page = int(request.args.get('page', 1))
        per_page = int(request.args.get('per_page', 10))
        if page < 1 or per_page < 1:
            raise ValueError()
    except ValueError:
        abort(400, 'Invalid pagination parameters')
    offset = (page - 1) * per_page
    return page, per_page, offset

# -------------------------------------
#  Utility Functions for Region Extraction
# -------------------------------------
# --- Load boundaries once on startup ---
try:
    with open(BOUNDARY_FILE, encoding='utf-8') as f:
        boundaries = json.load(f)
except Exception as e:
    print("Failed to load boundaries.json:", e)
    boundaries = {}

def coords_to_comma_separated(coords):
    """Convert list of [lon, lat] to 'lat1,lon1,lat2,lon2,...' (Leaflet-friendly)"""
    return ",".join(f"{lat},{lon}" for lon, lat in coords)

def find_region(lat, lon):
    point = Point(lon, lat)
    results = []
    # Districts
    for fence in boundaries.get("district_boundaries", []):
        polygon = Polygon(fence["coordinates"])
        if polygon.contains(point):
            coords_str = coords_to_comma_separated(fence["coordinates"])
            results.append({
                "type": "district",
                "name": fence["name"],
                "desc": fence.get("desc", ""),
                "coordinates": fence["coordinates"],           # Raw coordinates (GeoJSON-style)
                "coordinates_str": coords_str                  # Comma-separated, Leaflet-friendly
            })
    # Provinces/Federal Territories
    for fence in boundaries.get("province_boundaries", []):
        polygon = Polygon(fence["coordinates"])
        if polygon.contains(point):
            coords_str = coords_to_comma_separated(fence["coordinates"])
            results.append({
                "type": "province",
                "name": fence["name"],
                "desc": fence.get("desc", ""),
                "coordinates": fence["coordinates"],
                "coordinates_str": coords_str
            })
    return results

# -------------------------------------
# Utility Functions for AI Dashboard Summary
# -------------------------------------

def get_assignment_and_region_summary(group_id, lat, lon, distance_meters=None):
    ASSIGNMENT_API = f"https://vtssmartsolutions.com/api/pmd-csd-assignments-list-full/{group_id}"
    REGION_API = "https://vtssmartsolutions.com/api/geo/region-lookup"

    try:
        assignment_resp = requests.get(ASSIGNMENT_API, timeout=10)
        assignment_resp.raise_for_status()
        assignment = assignment_resp.json()
    except Exception as e:
        return {"error": f"Assignment API call failed: {e}"}

    try:
        region_resp = requests.get(REGION_API, params={"lat": lat, "lon": lon}, timeout=10)
        region_resp.raise_for_status()
        region_data = region_resp.json()
        province = district = None
        for item in region_data.get("results", []):
            if item.get("type") == "province":
                province = item.get("name")
            elif item.get("type") == "district":
                district = item.get("name")
    except Exception as e:
        province = district = None

    summary = {
        "province": province,
        "district": district,
        "distance_meters": distance_meters,
        "assignment": assignment
    }
    return summary

def ask_groq(data_dict, prompt_template):
    json_data = json.dumps(data_dict, indent=2, ensure_ascii=False)
    user_content = (
        f"{prompt_template}\n\n"
        f"Here is the structured data as JSON:\n{json_data}\n"
        "Generate your answer in professional business language. Use Markdown if needed."
    )

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content}
    ]

    payload = {
        "model": MODEL_NAME,
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": 600
    }

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }

    response = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers=headers,
        json=payload
    )

    if not response.ok:
        raise Exception(f"API Error {response.status_code}: {response.text}")

    data = response.json()
    return data["choices"][0]["message"]["content"].strip()

# ------------------------------------------------------------------------
# Utility Function to get all grouped CSD_PMDs and then show the latest details with distances
# ------------------------------------------------------------------------

# Setup logging
logging.basicConfig(level=logging.DEBUG)

# Helper to get the latest device data (lat, lon) from tracker2 API
def get_device_location(device_ids):
    conn = get_db()
    device_locations = {}

    # Query to get the latest latitude and longitude for the given devices
    query = """
        WITH latest_records AS (
            SELECT t.device_id, MAX(t.id) as latest_id
            FROM tracker2 t
            WHERE t.device_id = ANY(%s)
            GROUP BY t.device_id
        )
        SELECT t.device_id, t.latitude_dd AS latitude, t.longitude_dd AS longitude
        FROM tracker2 t
        INNER JOIN latest_records lr 
            ON t.device_id = lr.device_id 
            AND t.id = lr.latest_id
    """
    
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, (device_ids,))
        rows = cur.fetchall()

    conn.close()

    # Log the fetched data
    logging.debug(f"Device Locations: {rows}")

    for row in rows:
        device_locations[row['device_id']] = {
            'latitude': row['latitude'],
            'longitude': row['longitude']
        }

    return device_locations

# Haversine formula to calculate the distance between two coordinates
def calculate_distance(lat1, lon1, lat2, lon2):
    R = 6371  # Earth radius in kilometers
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    c = 2 * atan2(sqrt(a), sqrt(1 - a))
    return R * c * 1000  # Return distance in meters

# Helper to get the latest device data (lat, lon, and other details) from tracker2 based on vts_id
def get_device_location_by_vts(vts_ids):
    conn = get_db()
    device_locations = {}

    # Query to get the latest latitude and longitude for devices matching the vts_id
    query = """
        WITH latest_records AS (
            SELECT t.device_id, MAX(t.id) as latest_id
            FROM tracker2 t
            WHERE t.device_id = ANY(%s)
            GROUP BY t.device_id
        )
        SELECT t.device_id, t.latitude_dd AS latitude, t.longitude_dd AS longitude, t.gps_datetime, t.ip, t.direction, t.speed, t.type
        FROM tracker2 t
        INNER JOIN latest_records lr 
            ON t.device_id = lr.device_id 
            AND t.id = lr.latest_id
    """
    
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, (vts_ids,))
        rows = cur.fetchall()

    conn.close()

    for row in rows:
        device_locations[row['device_id']] = {
            'latitude': row['latitude'],
            'longitude': row['longitude'],
            'gps_datetime': row['gps_datetime'],
            'ip': row['ip'],
            'direction': row['direction'],
            'speed': row['speed'],
            'type': row['type']
        }

    return device_locations

# ---------------------------------------------
# Utility Function to get PMD-CSD Assignments with full details
# ---------------------------------------------

def pmd_csd_assignments_list_full():
    page, per_page, offset = get_pagination_args()
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM pmd_csd_assignments")
            total = cur.fetchone()[0]
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    pca.*,
                    pmd.imei as pmd_imei,
                    -- ... all previous device fields ...
                    pmd.vehicle_id as pmd_vehicle_id,
                    csd.imei as csd_imei,
                    -- ... all previous csd fields ...
                    csd.container_id as csd_container_id,
                    -- Vehicle fields
                    v.id as vehicle_id,
                    v.registration_number as vehicle_registration_number,
                    v.make as vehicle_make,
                    v.model as vehicle_model,
                    v.year as vehicle_year,
                    v.color as vehicle_color,
                    v.chassis_number as vehicle_chassis_number,
                    v.engine_number as vehicle_engine_number,
                    v.carrier_id as vehicle_carrier_id,
                    v.created_at as vehicle_created_at,
                    v.updated_at as vehicle_updated_at,
                    -- Container fields
                    c.id as container_id,
                    c.plate_number as container_plate_number,
                    c.type as container_type,
                    c.capacity_tons as container_capacity_tons,
                    c.carrier_id as container_carrier_id,
                    c.created_at as container_created_at,
                    c.updated_at as container_updated_at,
                    -- Carrier info (vehicle)
                    cv.id as vehicle_carrier_id_full,
                    cv.code as vehicle_carrier_code,
                    cv.name as vehicle_carrier_name,
                    cv.contact_person as vehicle_carrier_contact_person,
                    cv.phone as vehicle_carrier_phone,
                    cv.email as vehicle_carrier_email,
                    cv.address as vehicle_carrier_address,
                    cv.city as vehicle_carrier_city,
                    cv.region as vehicle_carrier_region,
                    cv.created_at as vehicle_carrier_created_at,
                    cv.updated_at as vehicle_carrier_updated_at,
                    -- Carrier info (container)
                    cc.id as container_carrier_id_full,
                    cc.code as container_carrier_code,
                    cc.name as container_carrier_name,
                    cc.contact_person as container_carrier_contact_person,
                    cc.phone as container_carrier_phone,
                    cc.email as container_carrier_email,
                    cc.address as container_carrier_address,
                    cc.city as container_carrier_city,
                    cc.region as container_carrier_region,
                    cc.created_at as container_carrier_created_at,
                    cc.updated_at as container_carrier_updated_at

                FROM pmd_csd_assignments pca
                LEFT JOIN pmd_devices pmd ON pca.pmd_id = pmd.id
                LEFT JOIN csd_devices csd ON pca.csd_id = csd.id
                LEFT JOIN vehicles v ON pmd.vehicle_id = v.id
                LEFT JOIN containers c ON csd.container_id = c.id
                LEFT JOIN carriers cv ON v.carrier_id = cv.id
                LEFT JOIN carriers cc ON c.carrier_id = cc.id
                ORDER BY pca.created_at DESC
                LIMIT %s OFFSET %s
            """, (per_page, offset))
            rows = cur.fetchall()
    finally:
        conn.close()
    total_pages = math.ceil(total / per_page) if per_page else 0
    return jsonify({'total': total, 'page': page, 'per_page': per_page, 'total_pages': total_pages, 'data': rows})

def pmd_csd_assignments_list_full(record_id: str = None):
    conn = get_db()
    try:
        # ==== 1) SINGLE RECORD PATH ====
        if record_id:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                  SELECT 
                    pca.*,
                    pmd.imei      AS pmd_imei,
                    pmd.vehicle_id AS pmd_vehicle_id,
                    csd.imei      AS csd_imei,
                    csd.container_id AS csd_container_id,
                    v.*,
                    c.*,
                    cv.*,
                    cc.*
                  FROM pmd_csd_assignments pca
                  LEFT JOIN pmd_devices pmd ON pca.pmd_id = pmd.id
                  LEFT JOIN csd_devices csd ON pca.csd_id = csd.id
                  LEFT JOIN vehicles v ON pmd.vehicle_id = v.id
                  LEFT JOIN containers c ON csd.container_id = c.id
                  LEFT JOIN carriers cv ON v.carrier_id = cv.id
                  LEFT JOIN carriers cc ON c.carrier_id = cc.id
                  WHERE pca.id = %s
                """, (record_id,))
                row = cur.fetchone()
            return jsonify(data=row)

        # ==== 2) PAGINATED LIST PATH ====
        page, per_page, offset = get_pagination_args()
        # total count
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM pmd_csd_assignments")
            total = cur.fetchone()[0]

        # fetch one page
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                  pca.*,
                  pmd.imei      AS pmd_imei,
                  pmd.vehicle_id AS pmd_vehicle_id,
                  csd.imei      AS csd_imei,
                  csd.container_id AS csd_container_id,
                  v.*,
                  c.*,
                  cv.*,
                  cc.*
                FROM pmd_csd_assignments pca
                LEFT JOIN pmd_devices pmd ON pca.pmd_id = pmd.id
                LEFT JOIN csd_devices csd ON pca.csd_id = csd.id
                LEFT JOIN vehicles v ON pmd.vehicle_id = v.id
                LEFT JOIN containers c ON csd.container_id = c.id
                LEFT JOIN carriers cv ON v.carrier_id = cv.id
                LEFT JOIN carriers cc ON c.carrier_id = cc.id
                ORDER BY pca.created_at DESC
                LIMIT %s OFFSET %s
            """, (per_page, offset))
            rows = cur.fetchall()

        total_pages = math.ceil(total / per_page) if per_page else 0
        return jsonify({
            'total': total,
            'page': page,
            'per_page': per_page,
            'total_pages': total_pages,
            'data': rows
        })
    finally:
        conn.close()

def pmd_csd_assignment_group_detail(group_id):
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    pca.*,
                    pmd.imei as pmd_imei,
                    pmd.vehicle_id as pmd_vehicle_id,
                    csd.imei as csd_imei,
                    csd.container_id as csd_container_id,
                    v.id as vehicle_id,
                    v.registration_number as vehicle_registration_number,
                    v.make as vehicle_make,
                    v.model as vehicle_model,
                    v.year as vehicle_year,
                    v.color as vehicle_color,
                    v.chassis_number as vehicle_chassis_number,
                    v.engine_number as vehicle_engine_number,
                    v.carrier_id as vehicle_carrier_id,
                    v.created_at as vehicle_created_at,
                    v.updated_at as vehicle_updated_at,
                    c.id as container_id,
                    c.plate_number as container_plate_number,
                    c.type as container_type,
                    c.capacity_tons as container_capacity_tons,
                    c.carrier_id as container_carrier_id,
                    c.created_at as container_created_at,
                    c.updated_at as container_updated_at,
                    cv.id as vehicle_carrier_id_full,
                    cv.code as vehicle_carrier_code,
                    cv.name as vehicle_carrier_name,
                    cv.contact_person as vehicle_carrier_contact_person,
                    cv.phone as vehicle_carrier_phone,
                    cv.email as vehicle_carrier_email,
                    cv.address as vehicle_carrier_address,
                    cv.city as vehicle_carrier_city,
                    cv.region as vehicle_carrier_region,
                    cv.created_at as vehicle_carrier_created_at,
                    cv.updated_at as vehicle_carrier_updated_at,
                    cc.id as container_carrier_id_full,
                    cc.code as container_carrier_code,
                    cc.name as container_carrier_name,
                    cc.contact_person as container_carrier_contact_person,
                    cc.phone as container_carrier_phone,
                    cc.email as container_carrier_email,
                    cc.address as container_carrier_address,
                    cc.city as container_carrier_city,
                    cc.region as container_carrier_region,
                    cc.created_at as container_carrier_created_at,
                    cc.updated_at as container_carrier_updated_at,
                    -- DRIVER INFO via latest/active assignment
                    d.id as driver_id,
                    d.name as driver_name,
                    d.cnic_number as driver_cnic_number,
                    d.license_number as driver_license_number,
                    d.phone as driver_phone,
                    d.address as driver_address,
                    d.date_of_birth as driver_date_of_birth,
                    d.joining_date as driver_joining_date,
                    d.emergency_contact as driver_emergency_contact,
                    d.blood_group as driver_blood_group,
                    d.carrier_id as driver_carrier_id,
                    d.created_at as driver_created_at,
                    d.updated_at as driver_updated_at

                FROM pmd_csd_assignments pca
                LEFT JOIN pmd_devices pmd ON pca.pmd_id = pmd.id
                LEFT JOIN csd_devices csd ON pca.csd_id = csd.id
                LEFT JOIN vehicles v ON pmd.vehicle_id = v.id
                LEFT JOIN containers c ON csd.container_id = c.id
                LEFT JOIN carriers cv ON v.carrier_id = cv.id
                LEFT JOIN carriers cc ON c.carrier_id = cc.id
                -- Get the latest/active vehicle_driver_assignment and its driver
                LEFT JOIN LATERAL (
                    SELECT vda.*
                    FROM vehicle_driver_assignments vda
                    WHERE vda.vehicle_id = v.id
                    ORDER BY 
                        CASE WHEN vda.end_time IS NULL THEN 0 ELSE 1 END,
                        vda.end_time DESC NULLS LAST,
                        vda.start_time DESC
                    LIMIT 1
                ) vda ON true
                LEFT JOIN drivers d ON vda.driver_id = d.id
                WHERE pca.id = %s
                LIMIT 1
            """, (group_id,))
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        abort(404, f"PMD-CSD assignment group with id={group_id} not found")
    return jsonify(row)

def vehicle_driver_assignments_list_full():
    """
    Returns all vehicle-driver assignments, with full vehicle and driver info for each row.
    """
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    vda.*,
                    -- Vehicle fields
                    v.registration_number as vehicle_registration_number,
                    v.make as vehicle_make,
                    v.model as vehicle_model,
                    v.year as vehicle_year,
                    v.color as vehicle_color,
                    v.chassis_number as vehicle_chassis_number,
                    v.engine_number as vehicle_engine_number,
                    v.carrier_id as vehicle_carrier_id,
                    v.created_at as vehicle_created_at,
                    v.updated_at as vehicle_updated_at,
                    -- Driver fields
                    d.name as driver_name,
                    d.cnic_number as driver_cnic_number,
                    d.license_number as driver_license_number,
                    d.phone as driver_phone,
                    d.address as driver_address,
                    d.date_of_birth as driver_date_of_birth,
                    d.joining_date as driver_joining_date,
                    d.emergency_contact as driver_emergency_contact,
                    d.blood_group as driver_blood_group,
                    d.carrier_id as driver_carrier_id,
                    d.created_at as driver_created_at,
                    d.updated_at as driver_updated_at
                FROM vehicle_driver_assignments vda
                LEFT JOIN vehicles v ON vda.vehicle_id = v.id
                LEFT JOIN drivers d ON vda.driver_id = d.id
                ORDER BY vda.created_at DESC
            """)
            rows = cur.fetchall()
    finally:
        conn.close()
    return jsonify({"total": len(rows), "data": rows})

# ------------------------------
# Existing tracker_events APIs
# ------------------------------

@app.route('/api/events', methods=['GET'])
def get_events():
    params, where = [], []
    event_type = request.args.get('event_type')
    object_name = request.args.get('object_name')
    from_time = request.args.get('from_time')
    to_time = request.args.get('to_time')
    search = request.args.get('search')

    if event_type:
        types = event_type.split(',')
        where.append("event_type = ANY(%s)")
        params.append(types)
    if object_name:
        where.append("object_name = %s")
        params.append(object_name)
    if from_time:
        where.append("event_time >= %s")
        params.append(from_time)
    if to_time:
        where.append("event_time <= %s")
        params.append(to_time)
    if search:
        where.append("(address ILIKE %s OR event_type ILIKE %s OR object_name ILIKE %s)")
        params.extend([f"%{search}%"]*3)

    where_clause = f"WHERE {' AND '.join(where)}" if where else ''
    count_q = f"SELECT COUNT(*) FROM tracker_events {where_clause}"
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(count_q, params)
        total = cur.fetchone()[0]

    page, per_page, offset = get_pagination_args()
    data_q = f"""
        SELECT * FROM tracker_events
        {where_clause}
        ORDER BY event_time DESC
        LIMIT %s OFFSET %s
    """
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(data_q, params + [per_page, offset])
        rows = cur.fetchall()
    conn.close()
    total_pages = math.ceil(total / per_page) if per_page else 0
    return jsonify({'total': total,'page': page,'per_page': per_page,'total_pages': total_pages,'data': rows})

@app.route('/api/csd_events', methods=['GET'])
def get_csd_events():
    csd_id = request.args.get('csd_id')
    hours = request.args.get('hours', type=int, default=1)
    if not csd_id:
        abort(400, 'Missing required parameter: csd_id')

    now_pk = datetime.now(ZoneInfo("Asia/Karachi"))
    from_time = now_pk - timedelta(hours=hours)
    from_time_str = from_time.strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT * FROM csd_packets
            WHERE device_id = %s AND date_time_pakistan >= %s
            ORDER BY date_time_pakistan DESC
        """, (csd_id, from_time_str))
        events = cur.fetchall()
    conn.close()
    return jsonify({'csd_id': csd_id, 'from_time': from_time_str, 'data': events})

@app.route('/api/csd_recent', methods=['GET'])
def get_csd_recent():
    hours = request.args.get('hours', type=int, default=1)
    now_pk = datetime.now(ZoneInfo("Asia/Karachi"))
    from_time = now_pk - timedelta(hours=hours)
    from_time_str = from_time.strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        # Find all unique device_ids in the last N hours
        cur.execute("""
            SELECT DISTINCT device_id FROM csd_packets
            WHERE date_time_pakistan >= %s
        """, (from_time_str,))
        device_ids = [row['device_id'] for row in cur.fetchall()]

        # For each device_id, get its events in the last N hours
        results = []
        for csd_id in device_ids:
            cur.execute("""
                SELECT * FROM csd_packets
                WHERE device_id = %s AND date_time_pakistan >= %s
                ORDER BY date_time_pakistan DESC
            """, (csd_id, from_time_str))
            events = cur.fetchall()
            results.append({'csd_id': csd_id, 'events': events})
    conn.close()
    return jsonify({'from_time': from_time_str, 'data': results})


@app.route('/api/csd_recent_packets', methods=['GET'])
def get_csd_recent_packets():
    hours = request.args.get('hours', type=int, default=24)

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # One latest row per device_id in last N hours
            cur.execute("""
                SELECT DISTINCT ON (cp.device_id)
                       cp.*
                FROM csd_packets cp
                WHERE cp.created_at >= NOW() - (%s || ' hours')::interval
                  AND (
                        cp.packet_type = %s         -- '82'
                        OR cp.packet_type ILIKE 'sat%%'  -- satellite / satallite / satelite / etc.
                      )
                ORDER BY cp.device_id, cp.created_at DESC, cp.id DESC
            """, (str(hours), '82'))

            rows = cur.fetchall()
            
            # Process each row to add device inventory info
            for row in rows:
                if row['packet_type'] == '82':
                    # Convert hex device_id to decimal for packet_type 82
                    try:
                        decimal_device_id = vts_hex_to_decimal(row['device_id'])
                        # Join with device_inventory using decimal device_id
                        cur.execute("""
                            SELECT device_id, imei, iradium_imei 
                            FROM device_inventory 
                            WHERE device_id = %s
                        """, (str(decimal_device_id),))
                        inv_data = cur.fetchone()
                        if inv_data:
                            row['inv_device_id'] = inv_data['device_id']
                            row['inv_imei'] = inv_data['imei']
                            row['inv_iradium_imei'] = inv_data['iradium_imei']
                        else:
                            row['inv_device_id'] = None
                            row['inv_imei'] = None
                            row['inv_iradium_imei'] = None
                        row['decimal_device_id'] = decimal_device_id
                    except (ValueError, TypeError):
                        # If conversion fails, set to None
                        row['inv_device_id'] = None
                        row['inv_imei'] = None
                        row['inv_iradium_imei'] = None
                        row['decimal_device_id'] = None
                else:
                    # For satellite packets, join by iradium_imei
                    cur.execute("""
                        SELECT device_id, imei, iradium_imei 
                        FROM device_inventory 
                        WHERE iradium_imei = %s
                    """, (row['device_id'],))
                    inv_data = cur.fetchone()
                    if inv_data:
                        row['inv_device_id'] = inv_data['device_id']
                        row['inv_imei'] = inv_data['imei']
                        row['inv_iradium_imei'] = inv_data['iradium_imei']
                    else:
                        row['inv_device_id'] = None
                        row['inv_imei'] = None
                        row['inv_iradium_imei'] = None
                    row['decimal_device_id'] = None

            # DB time in PKT for display (no ZoneInfo needed)
            cur.execute("SELECT (NOW() AT TIME ZONE 'Asia/Karachi') AS local_time_pk")
            local_time_pk = cur.fetchone()['local_time_pk'].strftime('%Y-%m-%d %H:%M:%S')

        return jsonify({
            'from_time': f'NOW() - {hours} hours (by created_at)',
            'local_time_pk': local_time_pk,
            'hours': hours,
            'packet_types': ['82', 'sat*'],
            'count': len(rows),
            'data': rows
        })
    finally:
        conn.close()

@app.route('/api/trucks', methods=['GET'])
def get_trucks():
    conn = get_db()
    page, per_page, offset = get_pagination_args()
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(DISTINCT object_name) FROM tracker_events")
        total = cur.fetchone()[0]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT object_name FROM tracker_events ORDER BY object_name LIMIT %s OFFSET %s",
            (per_page, offset)
        )
        trucks = [r[0] for r in cur.fetchall()]
    conn.close()
    total_pages = math.ceil(total / per_page) if per_page else 0
    return jsonify({'total': total,'page': page,'per_page': per_page,'total_pages': total_pages,'data': trucks})

@app.route('/api/trucks/<object_name>/events', methods=['GET'])
def get_truck_events(object_name):
    conn = get_db()
    page, per_page, offset = get_pagination_args()
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM tracker_events WHERE object_name = %s", (object_name,))
        total = cur.fetchone()[0]
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT * FROM tracker_events WHERE object_name = %s ORDER BY event_time DESC LIMIT %s OFFSET %s",
            (object_name, per_page, offset)
        )
        rows = cur.fetchall()
    conn.close()
    total_pages = math.ceil(total / per_page) if per_page else 0
    return jsonify({'total': total,'page': page,'per_page': per_page,'total_pages': total_pages,'data': rows})

@app.route('/api/event-types', methods=['GET'])
def get_event_types():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT event_type, COUNT(*) AS count FROM tracker_events GROUP BY event_type ORDER BY count DESC")
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/events/recent', methods=['GET'])
def get_recent_events():
    limit = int(request.args.get('limit', 10))
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM tracker_events ORDER BY event_time DESC LIMIT %s", (limit,))
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/events/stats', methods=['GET'])
def get_stats():
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM tracker_events"); total_events = cur.fetchone()[0]
        cur.execute("SELECT COUNT(DISTINCT object_name) FROM tracker_events"); unique_trucks = cur.fetchone()[0]
        cur.execute("SELECT COUNT(DISTINCT event_type) FROM tracker_events"); unique_types = cur.fetchone()[0]
    conn.close()
    return jsonify({'total_events': total_events,'unique_trucks': unique_trucks,'event_types': unique_types})

@app.route('/api/events/geojson', methods=['GET'])
def get_events_geojson():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT event_type, event_time, object_name, address, longitude, latitude FROM tracker_events")
        rows = cur.fetchall()
    features = [{
        "type": "Feature",
        "geometry": {"type": "Point","coordinates":[r['longitude'],r['latitude']]},
        "properties":{
            "event": r['event_type'],
            "time": r['event_time'].isoformat() if r['event_time'] else None,
            "address": r['address'],
            "object_name": r['object_name']
        }
    } for r in rows]
    conn.close()
    return jsonify({"type":"FeatureCollection","features":features})

@app.route('/api/trucks/<object_name>', methods=['DELETE'])
def delete_truck_events(object_name):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM tracker_events WHERE object_name = %s", (object_name,))
        deleted = cur.rowcount
        conn.commit()
    conn.close()
    return jsonify({'deleted': deleted})

@app.route('/api/events/by-location', methods=['GET'])
def get_by_location():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT address, COUNT(*) AS count FROM tracker_events GROUP BY address ORDER BY count DESC")
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/events/export', methods=['GET'])
def export_events():
    export_type = request.args.get('type', 'json')
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM tracker_events ORDER BY event_time DESC")
        rows = cur.fetchall()
    conn.close()
    if export_type == 'csv':
        import csv
        from io import StringIO
        output = StringIO()
        writer = csv.DictWriter(output, fieldnames=rows[0].keys()) if rows else None
        if writer:
            writer.writeheader()
            writer.writerows(rows)
        return output.getvalue(), 200, {'Content-Type':'text/csv'}
    return jsonify(rows)

@app.route('/api/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok'})
# ------------------------------
# List-with-status & Unlink-from-trip Endpoints
# ------------------------------
def get_current_trip_for_entity(entity_type, entity_id):
    """
    entity_type: one of 'pmd', 'csd', 'container'
    entity_id: id of the entity
    """
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        if entity_type == 'pmd':
            # Get assignment IDs for this PMD
            cur.execute("SELECT id FROM pmd_csd_assignments WHERE pmd_id = %s", (entity_id,))
            assignment_ids = [row['id'] for row in cur.fetchall()]
        elif entity_type == 'csd':
            cur.execute("SELECT id FROM pmd_csd_assignments WHERE csd_id = %s", (entity_id,))
            assignment_ids = [row['id'] for row in cur.fetchall()]
        elif entity_type == 'container':
            # Get CSDs for this container
            cur.execute("SELECT id FROM csd_devices WHERE container_id = %s", (entity_id,))
            csd_ids = [row['id'] for row in cur.fetchall()]
            assignment_ids = []
            for csd_id in csd_ids:
                cur.execute("SELECT id FROM pmd_csd_assignments WHERE csd_id = %s", (csd_id,))
                assignment_ids += [row['id'] for row in cur.fetchall()]
        # Add more entity_type logic as needed (vehicle, driver, eseal, etc.)
        else:
            assignment_ids = []
        if not assignment_ids:
            conn.close()
            return None
        # Now, for each assignment, see if there's an active trip
        for assignment_id in assignment_ids:
            cur.execute("""
                SELECT t.*, r.name as route_name, r.origin, r.destination, 
                       r.route_type, r.origin_lat, r.origin_long, 
                       r.destination_lat, r.destination_long
                FROM trips t
                LEFT JOIN routes r ON t.route_id = r.id
                WHERE t.paired_assignment = %s AND t.status IN ('planned', 'active')
                ORDER BY t.departure_time DESC LIMIT 1
            """, (assignment_id,))
            trip = cur.fetchone()
            if trip:
                conn.close()
                return trip
    conn.close()
    return None

# @app.route('/api/pmd-devices/list-with-status-search', methods=['GET'])
# def pmd_devices_with_status_search():   # <-- use a different name
#     search = request.args.get('search')
#     conn = get_db()
#     params, where = [], []
#     if search:
#         like = f"%{search}%"
#         where.append("""(
#             imei ILIKE %s OR
#             sim1_number ILIKE %s OR
#             operator1 ILIKE %s OR
#             device_id ILIKE %s
#         )""")
#         params += [like] * 4
#     where_clause = f"WHERE {' OR '.join(where)}" if where else ''
#     with conn.cursor(cursor_factory=RealDictCursor) as cur:
#         cur.execute(f"SELECT * FROM pmd_devices {where_clause}", params)
#         rows = cur.fetchall()
#         for row in rows:
#             trip = get_current_trip_for_entity('pmd', row['id'])
#             row['is_assigned'] = bool(trip)
#             row['current_trip'] = trip
#     conn.close()
#     return jsonify(rows)

@app.route('/api/pmd-devices/list-with-status', methods=['GET'])
def pmd_devices_with_status():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM pmd_devices")
        rows = cur.fetchall()
        for row in rows:
            trip = get_current_trip_for_entity('pmd', row['id'])
            row['is_assigned'] = bool(trip)
            row['current_trip'] = trip
    conn.close()
    return jsonify(rows)

#new Api of short records of pmd_device 

@app.route('/api/csd-devices/list-with-status', methods=['GET'])
def csd_devices_with_status():
    # Get pagination parameters
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 20))
    offset = (page - 1) * per_page
    
    conn = get_db()
    
    try:
        # Get total count using regular cursor
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM csd_devices")
            total = cur.fetchone()[0]
            
        # Get paginated results using RealDictCursor
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT c.*, cont.plate_number as container_plate_number
                FROM csd_devices c
                LEFT JOIN containers cont ON c.container_id = cont.id
                ORDER BY c.created_at DESC, c.id DESC
                LIMIT %s OFFSET %s
            """, [per_page, offset])
            rows = cur.fetchall()
            
            # Add assignment status for each row
            for row in rows:
                trip = get_current_trip_for_entity('csd', row['id'])
                row['is_assigned'] = bool(trip)
                row['current_trip'] = trip
    finally:
        conn.close()
    
    # Calculate pagination info
    import math
    total_pages = math.ceil(total / per_page) if per_page else 0
    
    return jsonify({
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'data': rows
    })

@app.route('/api/containers/list-with-status', methods=['GET'])
def containers_with_status():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM containers")
        rows = cur.fetchall()
        for row in rows:
            trip = get_current_trip_for_entity('container', row['id'])
            row['is_assigned'] = bool(trip)
            row['current_trip'] = trip
    conn.close()
    return jsonify(rows)

@app.route('/api/eseal-devices/list-with-status', methods=['GET'])
def eseal_devices_with_status():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM eseal_devices")
        rows = cur.fetchall()
        for row in rows:
            # No assignment logic yet
            row['is_assigned'] = False
            row['current_trip'] = None
    conn.close()
    return jsonify(rows)

@app.route('/api/vehicles/not-assign', methods=['GET'])
def vehicles_with__notAssign_status():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT * FROM vehicles
            WHERE id NOT IN (
                SELECT DISTINCT vehicle_id FROM pmd_devices WHERE vehicle_id IS NOT NULL
            )
        """)
        rows = cur.fetchall()
        for row in rows:
            row['is_assigned'] = False
            row['current_trip'] = None
    conn.close()
    return jsonify(rows)

@app.route('/api/vehicles/list-with-status', methods=['GET'])
def vehicles_with_status():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM vehicles")
        rows = cur.fetchall()
        for row in rows:
            # Add carrier details
            cur.execute("SELECT * FROM carriers WHERE id = %s", (row['carrier_id'],))
            carrier = cur.fetchone()
            row['carrier'] = carrier
            del row['carrier_id']
            # Still no assignment logic
            row['is_assigned'] = False
            row['current_trip'] = None
    conn.close()
    return jsonify(rows)

@app.route('/api/drivers/list-with-status', methods=['GET'])
def drivers_with_status():
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM drivers")
        rows = cur.fetchall()
        for row in rows:
            # Add carrier details
            cur.execute("SELECT * FROM carriers WHERE id = %s", (row['carrier_id'],))
            carrier = cur.fetchone()
            row['carrier'] = carrier
            del row['carrier_id']
            # Still no assignment logic
            row['is_assigned'] = False
            row['current_trip'] = None
    conn.close()
    return jsonify(rows)

# ------------------------------------------------
# ---------- Unlink from trip endpoints ----------
# ------------------------------------------------

def get_current_trip(entity_column, entity_id):
    """
    Universal function for PMD, CSD, Container entities.
    entity_column: one of 'pmd_id', 'csd_id', 'container_id'
    entity_id: the ID to check
    """
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        if entity_column == 'pmd_id':
            # Find all assignment IDs for this PMD
            cur.execute("SELECT id FROM pmd_csd_assignments WHERE pmd_id = %s", (entity_id,))
            assignment_ids = [row['id'] for row in cur.fetchall()]
        elif entity_column == 'csd_id':
            # Find all assignment IDs for this CSD
            cur.execute("SELECT id FROM pmd_csd_assignments WHERE csd_id = %s", (entity_id,))
            assignment_ids = [row['id'] for row in cur.fetchall()]
        elif entity_column == 'container_id':
            # Find all CSDs for this container
            cur.execute("SELECT id FROM csd_devices WHERE container_id = %s", (entity_id,))
            csd_ids = [row['id'] for row in cur.fetchall()]
            assignment_ids = []
            for csd_id in csd_ids:
                cur.execute("SELECT id FROM pmd_csd_assignments WHERE csd_id = %s", (csd_id,))
                assignment_ids += [row['id'] for row in cur.fetchall()]
        else:
            # For unknown types, return None
            assignment_ids = []

        # Now check for active trip(s) for these assignments
        if not assignment_ids:
            conn.close()
            return None
        for assignment_id in assignment_ids:
            cur.execute("""
                SELECT * FROM trips
                WHERE paired_assignment = %s AND status IN ('planned', 'active')
                ORDER BY departure_time DESC LIMIT 1
            """, (assignment_id,))
            trip = cur.fetchone()
            if trip:
                conn.close()
                return trip
    conn.close()
    return None

@app.route('/api/pmd-devices/<pmd_id>/unlink', methods=['POST'])
def unlink_pmd(pmd_id):
    trip = get_current_trip('pmd_id', pmd_id)
    if not trip:
        return jsonify({'message': 'PMD is not assigned'}), 400
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("UPDATE trips SET status = 'finished', updated_at = now() WHERE id = %s", (trip['id'],))
        conn.commit()
    conn.close()
    return jsonify({'message': 'PMD unlinked from trip', 'trip_id': trip['id']})

@app.route('/api/csd-devices/<csd_id>/unlink', methods=['POST'])
def unlink_csd(csd_id):
    trip = get_current_trip('csd_id', csd_id)
    if not trip:
        return jsonify({'message': 'CSD is not assigned'}), 400
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("UPDATE trips SET status = 'finished', updated_at = now() WHERE id = %s", (trip['id'],))
        conn.commit()
    conn.close()
    return jsonify({'message': 'CSD unlinked from trip', 'trip_id': trip['id']})

@app.route('/api/containers/<container_id>/unlink', methods=['POST'])
def unlink_container(container_id):
    # Find a csd_device linked to this container that is assigned to a trip
    conn = get_db()
    trip = None
    csd_id = None
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id FROM csd_devices WHERE container_id = %s", (container_id,))
        csd_ids = [csd['id'] for csd in cur.fetchall()]
        for csd in csd_ids:
            t = get_current_trip('csd_id', csd)
            if t:
                trip = t
                csd_id = csd
                break
    if not trip:
        return jsonify({'message': 'Container is not assigned'}), 400
    conn2 = get_db()
    with conn2.cursor() as cur2:
        cur2.execute("UPDATE trips SET status = 'finished', updated_at = now() WHERE id = %s", (trip['id'],))
        conn2.commit()
    conn2.close()
    return jsonify({'message': 'Container unlinked from trip', 'trip_id': trip['id'], 'csd_id': csd_id})

@app.route('/api/eseal-devices/<eseal_id>/unlink', methods=['POST'])
def unlink_eseal(eseal_id):
    trip = get_current_trip('eseal_id', eseal_id)
    if not trip:
        return jsonify({'message': 'eSeal is not assigned'}), 400
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("UPDATE trips SET status = 'finished', updated_at = now() WHERE id = %s", (trip['id'],))
        conn.commit()
    conn.close()
    return jsonify({'message': 'eSeal unlinked from trip', 'trip_id': trip['id']})

@app.route('/api/vehicles/<vehicle_id>/unlink', methods=['POST'])
def unlink_vehicle(vehicle_id):
    trip = get_current_trip('vehicle_id', vehicle_id)
    if not trip:
        return jsonify({'message': 'Vehicle is not assigned'}), 400
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("UPDATE trips SET status = 'finished', updated_at = now() WHERE id = %s", (trip['id'],))
        conn.commit()
    conn.close()
    return jsonify({'message': 'Vehicle unlinked from trip', 'trip_id': trip['id']})

@app.route('/api/drivers/<driver_id>/unlink', methods=['POST'])
def unlink_driver(driver_id):
    trip = get_current_trip('driver_id', driver_id)
    if not trip:
        return jsonify({'message': 'Driver is not assigned'}), 400
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("UPDATE trips SET status = 'finished', updated_at = now() WHERE id = %s", (trip['id'],))
        conn.commit()
    conn.close()
    return jsonify({'message': 'Driver unlinked from trip', 'trip_id': trip['id']})

# -----------------------------------------------------------------
# Special handler for drivers create with carrier boundary check
# -----------------------------------------------------------------
@app.route('/api/drivers', methods=['POST'])
def drivers_create():
    data = request.json or {}
    
    # Fields expected in the driver creation request
    fields = [
        'name', 'cnic_number', 'license_number', 'phone', 
        'address', 'date_of_birth', 'joining_date', 'emergency_contact', 
        'blood_group', 'carrier_id'
    ]
    
    # Date fields that need special handling
    date_fields = ['date_of_birth', 'joining_date']
    # Fields that can be NULL if empty (no unique constraint issue)
    nullable_unique_fields = ['license_number']
    # Required fields that cannot be NULL or empty
    required_fields = ['name', 'carrier_id']  # Removed cnic_number from required
    
    cols, vals = [], []
    
    # Collect the data for the fields
    for f in fields:
        if f in data:
            value = data[f]
            
            # Handle date fields - convert empty strings to None
            if f in date_fields and (value == "" or value is None):
                value = None
            
            # Handle nullable unique constraint fields - convert empty strings to None
            if f in nullable_unique_fields and (value == "" or value is None):
                value = None
            
            # Handle CNIC specifically - provide default value if empty since it has NOT NULL constraint
            if f == 'cnic_number' and (value == "" or value is None):
                value = "N/A"  # Use "N/A" as default for empty CNIC
                
            # Handle required fields - abort if empty or None
            if f in required_fields and (value == "" or value is None):
                abort(400, f"Field '{f}' is required and cannot be empty")
            
            # Add the field if it has a value or is allowed to be None
            if value is not None or f in (date_fields + nullable_unique_fields):
                cols.append(f)
                vals.append(value)
    
    if not cols:
        abort(400, "No valid fields provided")
    
    # Prepare SQL for driver insertion
    cols_sql = ", ".join(cols)
    params = ", ".join(["%s"] * len(vals))
    sql = f"INSERT INTO drivers ({cols_sql}) VALUES ({params}) RETURNING *"
    
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                new_driver = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                abort(400, str(e))
            except Exception as ex:
                conn.rollback()
                abort(500, f"Database error: {ex}")
    finally:
        conn.close()
    
    return jsonify(new_driver), 201

# -----------------------------------------------------------------
# Special handler for CSD devices create with date field handling
# -----------------------------------------------------------------
def csd_devices_create():
    data = request.json or {}
    
    # Fields expected in the CSD device creation request
    fields = [
        'imei', 'sim1_number', 'operator1', 'sim2_number', 'operator2', 
        'tracker_model', 'network', 'last_updated', 'container_id', 
        'device_id', 'vts_id', 'purchase_date', 'next_invoice_date', 
        'configuration_date', 'ready_to_install'
    ]
    
    # Date fields that need special handling
    date_fields = ['purchase_date', 'next_invoice_date', 'configuration_date', 'last_updated']
    
    cols, vals = [], []
    
    # Collect the data for the fields
    for f in fields:
        if f in data:
            value = data[f]
            # Handle date fields - skip empty strings entirely
            if f in date_fields and (value == "" or value is None):
                continue
            # Only add non-None values
            if value is not None:
                cols.append(f)
                vals.append(value)
    
    if not cols:
        abort(400, "No valid fields provided")
    
    # Prepare SQL for CSD device insertion
    cols_sql = ", ".join(cols)
    params = ", ".join(["%s"] * len(vals))
    sql = f"INSERT INTO csd_devices ({cols_sql}) VALUES ({params}) RETURNING *"
    
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                new_csd = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                if isinstance(e, UniqueViolation):
                    detail = "CSD device with this IMEI or device ID already exists"
                    abort(409, detail)
                abort(400, str(e))
            except Exception as ex:
                conn.rollback()
                abort(500, f"Database error: {ex}")
    finally:
        conn.close()
    
    return jsonify(new_csd), 201

# -----------------------------------------------------------------
# Special handler for PMD devices create with date field handling
# -----------------------------------------------------------------
def pmd_devices_create():
    data = request.json or {}
    
    # Fields expected in the PMD device creation request
    fields = [
        'imei', 'sim1_number', 'operator1', 'sim2_number', 'operator2', 
        'tracker_model', 'network', 'purchase_date', 'next_invoice_date', 
        'device_id', 'vts_id', 'last_updated', 'vehicle_id', 
        'configuration_date', 'ready_to_install'
    ]
    
    # Date fields that need special handling
    date_fields = ['purchase_date', 'next_invoice_date', 'configuration_date', 'last_updated']
    
    cols, vals = [], []
    
    # Collect the data for the fields
    for f in fields:
        if f in data:
            value = data[f]
            # Handle date fields - skip empty strings entirely
            if f in date_fields and (value == "" or value is None):
                continue
            # Only add non-None values
            if value is not None:
                cols.append(f)
                vals.append(value)
    
    if not cols:
        abort(400, "No valid fields provided")
    
    # Check for vehicle uniqueness - vehicle should only be assigned to one PMD device
    vehicle_id = data.get('vehicle_id')
    if vehicle_id is not None:
        conn = get_db()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Check if this vehicle is already assigned to another PMD device
                cur.execute("""
                    SELECT p.id, p.imei, v.registration_number 
                    FROM pmd_devices p 
                    JOIN vehicles v ON p.vehicle_id = v.id
                    WHERE p.vehicle_id = %s
                """, (vehicle_id,))
                existing_pmd = cur.fetchone()
                
                if existing_pmd:
                    abort(409, f"Vehicle '{existing_pmd['registration_number']}' is already assigned to PMD device with IMEI '{existing_pmd['imei']}'")
        finally:
            conn.close()
    
    # Prepare SQL for PMD device insertion
    cols_sql = ", ".join(cols)
    params = ", ".join(["%s"] * len(vals))
    sql = f"INSERT INTO pmd_devices ({cols_sql}) VALUES ({params}) RETURNING *"
    
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                new_pmd = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                if isinstance(e, UniqueViolation):
                    detail = "PMD device with this IMEI or device ID already exists"
                    abort(409, detail)
                abort(400, str(e))
            except Exception as ex:
                conn.rollback()
                abort(500, f"Database error: {ex}")
    finally:
        conn.close()
    
    return jsonify(new_pmd), 201


# ==============================
# 1. DASHBOARD SUMMARY & LIST ENDPOINTS (simple)
# ==============================

# --- Route List with Event Count for Dropdown ---
@app.route('/api/routes/event-counts', methods=['GET'])
def get_routes_with_event_counts():
    """
    Purpose: Route dropdown with event counts
    Input: None
    Output: [ {"id": 1, "name": "Bela", "event_count": 5}, ... ]
    """
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT r.id, r.name,
                COUNT(te.id) AS event_count
            FROM routes r
            LEFT JOIN tracker_events te
                ON te.address ILIKE '%' || r.name || '%'
            GROUP BY r.id, r.name
            ORDER BY r.name
        """)
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

# --- Simple Filters for Fence, Battery, Install Events ---
@app.route('/api/events/fence', methods=['GET'])
def get_fence_events():
    """
    Purpose: Fence Events filter button
    Input: None
    Output: [ {...event...}, ... ]
    """
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT * FROM tracker_events
            WHERE event_type ILIKE '%fence%'
            ORDER BY event_time DESC LIMIT 100
        """)
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/events/battery', methods=['GET'])
def get_battery_events():
    """
    Purpose: Battery Alerts filter button
    Input: None
    Output: [ {...event...}, ... ]
    """
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT * FROM tracker_events
            WHERE event_type ILIKE '%battery%'
            ORDER BY event_time DESC LIMIT 100
        """)
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/events/install', methods=['GET'])
def get_install_events():
    """
    Purpose: Install/De-Install filter button
    Input: None
    Output: [ {...event...}, ... ]
    """
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT * FROM tracker_events
            WHERE event_type ILIKE '%install%'
            ORDER BY event_time DESC LIMIT 100
        """)
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

# ==============================
# 2. ADVANCED GROUPED/CATEGORY ENDPOINTS (for widgets, legend, sidebar)
# ==============================

# --- Grouped Events by Category & Subgroup (for grouped widgets) ---
@app.route('/api/events/grouped', methods=['GET'])
def get_grouped_events():
    """
    Purpose: Get events grouped by event_type (category) and subgroup (from parentheses in event_type)
    Input: 
        event_type (optional): Only include event_types containing this string
        limit (optional, int): Max events per group, default 10
    Output:
    [
      {
        "category": "FENCE IN",
        "subgroup": "SAPT, Karachi",
        "events": [ ... ]
      },
      ...
    ]
    """
    event_type = request.args.get('event_type')
    limit = int(request.args.get('limit', 10))
    conn = get_db()
    params, where = [], []
    if event_type:
        where.append("event_type ILIKE %s")
        params.append(f"%{event_type}%")
    where_clause = f"WHERE {' AND '.join(where)}" if where else ""
    query = f"""
        SELECT id, event_type, event_time, object_name, address, longitude, latitude
        FROM tracker_events
        {where_clause}
        ORDER BY event_time DESC
    """
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, params)
        rows = cur.fetchall()
    conn.close()
    grouped = defaultdict(lambda: defaultdict(list))
    pattern = re.compile(r'^(?P<cat>[^(]+?)(?:\s*\((?P<sub>[^)]+)\))?$')
    for r in rows:
        m = pattern.match(r['event_type'])
        if m:
            cat = m.group('cat').strip()
            sub = m.group('sub') or '(no zone)'
        else:
            cat = r['event_type']
            sub = '(no zone)'
        if len(grouped[cat][sub]) < limit:
            grouped[cat][sub].append(r)
    result = []
    for cat, subgroups in grouped.items():
        for sub, events in subgroups.items():
            result.append({
                "category": cat,
                "subgroup": sub,
                "events": events
            })
    return jsonify(result)

# --- Event Categories and Subgroups with Counts (for legend/sidebar) ---
@app.route('/api/events/categories', methods=['GET'])
def get_event_categories():
    """
    Purpose: See all event_type/subgroup combos and their counts (for colored legends, sidebar)
    Input: None
    Output: [ { "category": "...", "subgroup": "...", "count": ... }, ... ]
    """
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT event_type FROM tracker_events")
        rows = cur.fetchall()
    conn.close()
    counter = defaultdict(lambda: defaultdict(int))
    pattern = re.compile(r'^(?P<cat>[^(]+?)(?:\s*\((?P<sub>[^)]+)\))?$')
    for r in rows:
        m = pattern.match(r['event_type'])
        if m:
            cat = m.group('cat').strip()
            sub = m.group('sub') or '(no zone)'
        else:
            cat = r['event_type']
            sub = '(no zone)'
        counter[cat][sub] += 1
    result = []
    for cat, subgroups in counter.items():
        for sub, count in subgroups.items():
            result.append({
                "category": cat,
                "subgroup": sub,
                "count": count
            })
    return jsonify(result)

# --- Recent Events for a Category/Subgroup ---
@app.route('/api/events/recent-grouped', methods=['GET'])
def get_recent_grouped_events():
    """
    Purpose: Get the N most recent events for a (category, subgroup) combo
    Input:
        category (required, str)
        subgroup (optional, str)
        limit (optional, int, default 5)
    Output: [ {...event...}, ... ]
    """
    category = request.args.get('category')
    subgroup = request.args.get('subgroup')
    limit = int(request.args.get('limit', 5))
    if not category:
        return jsonify({"error": "category required"}), 400
    conn = get_db()
    params = []
    where = []
    if subgroup:
        where.append("event_type ILIKE %s")
        params.append(f"{category} ({subgroup})")
    else:
        where.append("event_type ILIKE %s")
        params.append(f"{category}%")
    where_clause = f"WHERE {' AND '.join(where)}"
    query = f"""
        SELECT * FROM tracker_events
        {where_clause}
        ORDER BY event_time DESC
        LIMIT %s
    """
    params.append(limit)
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, params)
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

# --- Raw Ungrouped Events for Any Category ---
@app.route('/api/events/by-category', methods=['GET'])
def get_events_by_category():
    """
    Purpose: Get all events matching a given category (all subgroups)
    Input:
        category (required, str)
        limit (optional, int, default 25)
    Output: [ {...event...}, ... ]
    """
    category = request.args.get('category')
    limit = int(request.args.get('limit', 25))
    if not category:
        return jsonify({"error": "category required"}), 400
    conn = get_db()
    params = [f"{category}%"]
    query = """
        SELECT * FROM tracker_events
        WHERE event_type ILIKE %s
        ORDER BY event_time DESC
        LIMIT %s
    """
    params.append(limit)
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, params)
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/trips/full', methods=['GET'])
def get_trips_full():
    """
    Returns a user-friendly trip list with readable names for PMD, CSD, and Route.
    Removes all attributes with null values from the response.
    """
    conn = get_db()
    page, per_page, offset = get_pagination_args()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT 
                t.id AS trip_id,
                t.status,
                t.departure_time,
                t.expected_arrival,
                t.paired_assignment,
                pca.pmd_id,
                pca.csd_id,
                pmd.tracker_model AS pmd_model,
                pmd.imei AS pmd_imei,
                csd.tracker_model AS csd_model,
                csd.imei AS csd_imei,
                r.name AS route_name,
                r.origin AS route_origin,
                r.destination AS route_destination
            FROM trips t
            LEFT JOIN pmd_csd_assignments pca ON t.paired_assignment = pca.id
            LEFT JOIN pmd_devices pmd ON pca.pmd_id = pmd.id
            LEFT JOIN csd_devices csd ON pca.csd_id = csd.id
            LEFT JOIN routes r ON t.route_id = r.id
            ORDER BY r.created_at DESC
            LIMIT %s OFFSET %s
        """, (per_page, offset))
        rows = cur.fetchall()
        # Get total count for pagination
        cur.execute("SELECT COUNT(*) AS count FROM trips")
        row = cur.fetchone()
        total = row['count'] if row else 0

    conn.close()
    total_pages = math.ceil(total / per_page) if per_page else 0

    # REMOVE all attributes that are None/null in each row
    cleaned_rows = [{k: v for k, v in row.items() if v is not None} for row in rows]

    return jsonify({
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'data': cleaned_rows
    })

@app.route('/api/routes/full', methods=['GET'])
def get_routes_full():
    """
    Returns a user-friendly route list with origin and destination details.
    """
    conn = get_db()
    page, per_page, offset = get_pagination_args()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT 
                r.id AS route_id,
                r.name AS route_name,
                r.origin AS route_origin,
                r.destination AS route_destination
            FROM routes r
            ORDER BY r.created_at DESC
        """, (per_page, offset))
        rows = cur.fetchall()
        # Get total count for pagination
        cur.execute("SELECT COUNT(*) AS count FROM routes")
        row = cur.fetchone()
        total = row['count'] if row else 0

    conn.close()
    total_pages = math.ceil(total / per_page) if per_page else 0
    return jsonify({
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'data': rows
    })

@app.route('/api/route-stops', methods=['GET'])
def get_route_stops_by_route():
    route_id = request.args.get('route_id')
    if not route_id:
        abort(400, "route_id is required")
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT * FROM route_stops WHERE route_id = %s ORDER BY stop_order",
            (route_id,)
        )
        rows = cur.fetchall()
    conn.close()
    return jsonify({'data': rows})

@app.route('/api/geo/region-lookup', methods=['GET', 'POST'])
def api_region_lookup():
    if request.method == 'POST':
        data = request.json or {}
        lat = data.get('lat')
        lon = data.get('lon')
    else:
        lat = request.args.get('lat')
        lon = request.args.get('lon')
    try:
        lat = float(lat)
        lon = float(lon)
    except Exception:
        return jsonify({'error': 'Invalid or missing lat/lon'}), 400

    matches = find_region(lat, lon)
    if matches:
        return jsonify({'results': matches})
    return jsonify({'results': [], 'message': 'No region found'}), 404

@app.route('/api/geo/health', methods=['GET'])
def api_geo_health():
    return jsonify({'status': 'ok', 'loaded_regions': {
        'districts': len(boundaries.get("district_boundaries", [])),
        'provinces': len(boundaries.get("province_boundaries", [])),
    }})

# _____________________________________________________________________
# API to group PMD-CSD assignments and show distances
# _______________________________________________________________________
def _to_str(u):
    # Safely stringify UUIDs or anything else
    return None if u is None else str(u)
    
@app.route('/api/pmd-csd-grouped-with-latest-details', methods=['GET'])
def show_group_api_with_latest_details():
    conn = get_db()
    group_data = {}          # { "<group_uuid>": [ {pmd, csd, distance_meters}, ... ] }
    vts_ids = set()          # collect all VTS IDs seen (PMDs + CSDs)

    try:
        # ---- Step 1: fetch PMDâ€“CSD assignments
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    pca.id        AS group_id,
                    pmd.vts_id    AS pmd_vts_id,
                    csd.vts_id    AS csd_vts_id
                FROM pmd_csd_assignments pca
                LEFT JOIN pmd_devices pmd ON pca.pmd_id = pmd.id
                LEFT JOIN csd_devices csd ON pca.csd_id = csd.id
            """)
            rows = cur.fetchall()

        # ---- Step 2: unique VTS IDs (skip NULLs)
        for r in rows:
            if r['pmd_vts_id'] is not None:
                vts_ids.add(r['pmd_vts_id'])
            if r['csd_vts_id'] is not None:
                vts_ids.add(r['csd_vts_id'])

        # ---- Step 3: latest locations by VTS (your helper)
        # Expecting: { <vts_id>: {latitude, longitude, gps_datetime, ip, direction, speed, type}, ... }
        device_locations = get_device_location_by_vts(list(vts_ids))

        # ---- Step 4: build grouped response (JSON-safe)
        for r in rows:
            group_id_key = _to_str(r['group_id']) or "null"

            # init bucket
            if group_id_key not in group_data:
                group_data[group_id_key] = []

            pmd_vts_id = r['pmd_vts_id']
            csd_vts_id = r['csd_vts_id']

            pmd_loc = device_locations.get(pmd_vts_id) if pmd_vts_id is not None else None
            csd_loc = device_locations.get(csd_vts_id) if csd_vts_id is not None else None

            if not (pmd_loc and csd_loc):
                # If either side missing, skip adding this pair
                continue

            # make sure we can compute distance (coerce to float safely)
            try:
                p_lat = float(pmd_loc['latitude'])
                p_lng = float(pmd_loc['longitude'])
                c_lat = float(csd_loc['latitude'])
                c_lng = float(csd_loc['longitude'])
            except (KeyError, TypeError, ValueError):
                # malformed location; skip this pair
                continue

            distance = calculate_distance(p_lat, p_lng, c_lat, c_lng)

            group_data[group_id_key].append({
                'pmd': {
                    'vts_id': _to_str(pmd_vts_id),
                    'latitude': p_lat,
                    'longitude': p_lng,
                    'gps_datetime': pmd_loc.get('gps_datetime'),
                    'ip': pmd_loc.get('ip'),
                    'direction': pmd_loc.get('direction'),
                    'speed': pmd_loc.get('speed'),
                    'type': pmd_loc.get('type'),
                },
                'csd': {
                    'vts_id': _to_str(csd_vts_id),
                    'latitude': c_lat,
                    'longitude': c_lng,
                    'gps_datetime': csd_loc.get('gps_datetime'),
                    'ip': csd_loc.get('ip'),
                    'direction': csd_loc.get('direction'),
                    'speed': csd_loc.get('speed'),
                    'type': csd_loc.get('type'),
                },
                'distance_meters': distance
            })

        return jsonify(group_data)

    finally:
        conn.close()
# ---------------------------------------------
# DASHBOARD SUMMARY
# ---------------------------------------------
@app.route('/api/dashboard-summary', methods=['GET'])
def api_dashboard_summary():
    result = {}
    try:
        conn = get_db()
        cur = conn.cursor()

        # Total PMDs
        cur.execute("SELECT COUNT(*) FROM pmd_devices")
        result['total_pmds'] = cur.fetchone()[0]
        logging.info(f"Total PMDs: {result['total_pmds']}")

        # Total CSDs
        cur.execute("SELECT COUNT(*) FROM csd_devices")
        result['total_csds'] = cur.fetchone()[0]
        logging.info(f"Total CSDs: {result['total_csds']}")

        # Total vehicles
        cur.execute("SELECT COUNT(*) FROM vehicles")
        result['total_vehicles'] = cur.fetchone()[0]
        logging.info(f"Total Vehicles: {result['total_vehicles']}")

        # Total drivers
        cur.execute("SELECT COUNT(*) FROM drivers")
        result['total_drivers'] = cur.fetchone()[0]
        logging.info(f"Total Drivers: {result['total_drivers']}")

        # Total carriers
        cur.execute("SELECT COUNT(*) FROM carriers")
        result['total_carriers'] = cur.fetchone()[0]
        logging.info(f"Total Carriers: {result['total_carriers']}")

        # Total containers
        cur.execute("SELECT COUNT(*) FROM containers")
        result['total_containers'] = cur.fetchone()[0]
        logging.info(f"Total Containers: {result['total_containers']}")

        # Total Routes
        cur.execute("SELECT COUNT(*) FROM routes")
        total_routes = cur.fetchone()[0]
        result['total_routes'] = total_routes
        logging.info(f"Total Routes: {result['total_routes']}")

        # Total assigned PMDs/CSDs
        cur.execute("SELECT COUNT(*) FROM pmd_csd_assignments")
        result['total_assigned_pmds_csds'] = cur.fetchone()[0]
        logging.info(f"Total assigned PMD/CSD pairs: {result['total_assigned_pmds_csds']}")

        # Unassigned PMDs
        cur.execute("SELECT id FROM pmd_devices")
        all_pmd_ids = set([row[0] for row in cur.fetchall()])
        cur.execute("SELECT DISTINCT pmd_id FROM pmd_csd_assignments WHERE pmd_id IS NOT NULL")
        assigned_pmd_ids = set([row[0] for row in cur.fetchall()])
        unassigned_pmd_ids = all_pmd_ids - assigned_pmd_ids
        result['total_unassigned_pmds'] = len(unassigned_pmd_ids)
        logging.info(f"Total unassigned PMDs: {result['total_unassigned_pmds']}")

        # Unassigned CSDs
        cur.execute("SELECT id FROM csd_devices")
        all_csd_ids = set([row[0] for row in cur.fetchall()])
        cur.execute("SELECT DISTINCT csd_id FROM pmd_csd_assignments WHERE csd_id IS NOT NULL")
        assigned_csd_ids = set([row[0] for row in cur.fetchall()])
        unassigned_csd_ids = all_csd_ids - assigned_csd_ids
        result['total_unassigned_csds'] = len(unassigned_csd_ids)
        logging.info(f"Total unassigned CSDs: {result['total_unassigned_csds']}")

        # Assigned vehicles
        cur.execute("SELECT DISTINCT vehicle_id FROM pmd_devices WHERE vehicle_id IS NOT NULL")
        assigned_vehicle_ids = set([row[0] for row in cur.fetchall()])
        result['total_assigned_vehicles'] = len(assigned_vehicle_ids)
        logging.info(f"Total assigned vehicles: {result['total_assigned_vehicles']}")

        # Unassigned vehicles
        cur.execute("SELECT id FROM vehicles")
        all_vehicle_ids = set([row[0] for row in cur.fetchall()])
        unassigned_vehicle_ids = all_vehicle_ids - assigned_vehicle_ids
        result['total_unassigned_vehicles'] = len(unassigned_vehicle_ids)
        logging.info(f"Total unassigned vehicles: {result['total_unassigned_vehicles']}")

        # Assigned containers
        cur.execute("SELECT DISTINCT container_id FROM csd_devices WHERE container_id IS NOT NULL")
        assigned_container_ids = set([row[0] for row in cur.fetchall()])
        result['total_assigned_containers'] = len(assigned_container_ids)
        logging.info(f"Total assigned containers: {result['total_assigned_containers']}")

        # Unassigned containers
        cur.execute("SELECT id FROM containers")
        all_container_ids = set([row[0] for row in cur.fetchall()])
        unassigned_container_ids = all_container_ids - assigned_container_ids
        result['total_unassigned_containers'] = len(unassigned_container_ids)
        logging.info(f"Total unassigned containers: {result['total_unassigned_containers']}")

        cur.close()
        conn.close()

        print("\n--- Dashboard Summary ---")
        for k, v in result.items():
            print(f"{k}: {v}")

        return jsonify(result)

    except Exception as e:
        logging.error(f"Error occurred: {e}")
        return jsonify({"error": str(e)}), 500

# -------------------------------------------------------
# Entity Details API with Pagination (Assigned/Unassigned)
# -------------------------------------------------------

# ---- Pagination Helper ----
def paginate_query(sql, params, limit, offset):
    paginated_sql = sql + " LIMIT %s OFFSET %s"
    return paginated_sql, params + [limit, offset]

@app.route('/api/entity-details-any', methods=['GET'])
def entity_details():
    params = request.args
    limit = int(params.get('limit', 50))
    offset = int(params.get('offset', 0))
    result = {}
    conn = None
    cur = None
    try:
        conn = get_db()
        cur = conn.cursor()

        def paginate_query(sql, sql_params):
            sql = sql + " LIMIT %s OFFSET %s"
            sql_params = sql_params + [limit, offset]
            return sql, sql_params

        any_param_matched = False

        # PMDs
        if 'total_pmds' in params:
            any_param_matched = True
            cur.execute("SELECT COUNT(*) FROM pmd_devices")
            count = cur.fetchone()[0]
            sql, sql_params = paginate_query(
                "SELECT id, vts_id, imei FROM pmd_devices ORDER BY created_at DESC", []
            )
            cur.execute(sql, sql_params)
            rows = cur.fetchall()
            result['total_pmds'] = {
                "count": count,
                "list": [{"id": r[0], "vts_id": r[1], "imei": r[2]} for r in rows]
            }

        # CSDs
        if 'total_csds' in params:
            any_param_matched = True
            cur.execute("SELECT COUNT(*) FROM csd_devices")
            count = cur.fetchone()[0]
            sql, sql_params = paginate_query(
                "SELECT id, vts_id, imei FROM csd_devices ORDER BY created_at DESC", []
            )
            cur.execute(sql, sql_params)
            rows = cur.fetchall()
            result['total_csds'] = {
                "count": count,
                "list": [{"id": r[0], "vts_id": r[1], "imei": r[2]} for r in rows]
            }

        # Vehicles
        if 'vehicles' in params:
            any_param_matched = True
            cur.execute("SELECT COUNT(*) FROM vehicles")
            count = cur.fetchone()[0]
            sql, sql_params = paginate_query(
                "SELECT id, registration_number FROM vehicles ORDER BY created_at DESC", []
            )
            cur.execute(sql, sql_params)
            rows = cur.fetchall()
            result['vehicles'] = {
                "count": count,
                "list": [{"id": r[0], "registration_number": r[1]} for r in rows]
            }

        # Drivers
        if 'drivers' in params:
            any_param_matched = True
            cur.execute("SELECT COUNT(*) FROM drivers")
            count = cur.fetchone()[0]
            sql, sql_params = paginate_query(
                "SELECT id, name, cnic_number FROM drivers ORDER BY created_at DESC", []
            )
            cur.execute(sql, sql_params)
            rows = cur.fetchall()
            result['drivers'] = {
                "count": count,
                "list": [{"id": r[0], "name": r[1], "cnic_number": r[2]} for r in rows]
            }

        # Carriers
        if 'carriers' in params:
            any_param_matched = True
            cur.execute("SELECT COUNT(*) FROM carriers")
            count = cur.fetchone()[0]
            sql, sql_params = paginate_query(
                "SELECT id, code, name FROM carriers ORDER BY created_at DESC", []
            )
            cur.execute(sql, sql_params)
            rows = cur.fetchall()
            result['carriers'] = {
                "count": count,
                "list": [{"id": r[0], "code": r[1], "name": r[2]} for r in rows]
            }

        # Containers
        if 'containers' in params:
            any_param_matched = True
            cur.execute("SELECT COUNT(*) FROM containers")
            count = cur.fetchone()[0]
            sql, sql_params = paginate_query(
                "SELECT id, plate_number, type, capacity_tons FROM containers ORDER BY created_at DESC", []
            )
            cur.execute(sql, sql_params)
            rows = cur.fetchall()
            result['containers'] = {
                "count": count,
                "list": [{"id": r[0], "plate_number": r[1], "type": r[2], "capacity_tons": r[3]} for r in rows]
            }

        # Routes
        if 'routes' in params:
            any_param_matched = True
            cur.execute("SELECT COUNT(*) FROM routes")
            count = cur.fetchone()[0]
            sql, sql_params = paginate_query(
                "SELECT id, name FROM routes ORDER BY id DESC", []
            )
            cur.execute(sql, sql_params)
            rows = cur.fetchall()
            result['routes'] = {
                "count": count,
                "list": [{"id": r[0], "name": r[1]} for r in rows]
            }

        # Assigned PMDs/CSDs
        if 'assigned_pmds_csds' in params:
            any_param_matched = True
            cur.execute("SELECT COUNT(*) FROM pmd_csd_assignments")
            count = cur.fetchone()[0]
            sql, sql_params = paginate_query(
                "SELECT id, pmd_id, csd_id FROM pmd_csd_assignments ORDER BY id DESC", []
            )
            cur.execute(sql, sql_params)
            rows = cur.fetchall()
            result['assigned_pmds_csds'] = {
                "count": count,
                "list": [{"id": r[0], "pmd_id": r[1], "csd_id": r[2]} for r in rows]
            }

        # Unassigned PMDs
        if 'unassigned_pmds' in params:
            any_param_matched = True
            cur.execute("SELECT id FROM pmd_devices")
            all_pmds = set(row[0] for row in cur.fetchall())
            cur.execute("SELECT DISTINCT pmd_id FROM pmd_csd_assignments WHERE pmd_id IS NOT NULL")
            assigned_pmds = set(row[0] for row in cur.fetchall())
            unassigned_pmds = list(all_pmds - assigned_pmds)
            count = len(unassigned_pmds)
            if count > 0:
                sql, sql_params = paginate_query(
                    "SELECT id, vts_id, imei FROM pmd_devices WHERE id IN %s ORDER BY created_at DESC", [tuple(unassigned_pmds)]
                )
                cur.execute(sql, sql_params)
                rows = cur.fetchall()
            else:
                rows = []
            result['unassigned_pmds'] = {
                "count": count,
                "list": [{"id": r[0], "vts_id": r[1], "imei": r[2]} for r in rows]
            }

        # Unassigned CSDs
        if 'unassigned_csds' in params:
            any_param_matched = True
            cur.execute("SELECT id FROM csd_devices")
            all_csds = set(row[0] for row in cur.fetchall())
            cur.execute("SELECT DISTINCT csd_id FROM pmd_csd_assignments WHERE csd_id IS NOT NULL")
            assigned_csds = set(row[0] for row in cur.fetchall())
            unassigned_csds = list(all_csds - assigned_csds)
            count = len(unassigned_csds)
            if count > 0:
                sql, sql_params = paginate_query(
                    "SELECT id, vts_id, imei FROM csd_devices WHERE id IN %s ORDER BY created_at DESC", [tuple(unassigned_csds)]
                )
                cur.execute(sql, sql_params)
                rows = cur.fetchall()
            else:
                rows = []
            result['unassigned_csds'] = {
                "count": count,
                "list": [{"id": r[0], "vts_id": r[1], "imei": r[2]} for r in rows]
            }

        # Assigned vehicles
        if 'assigned_vehicles' in params:
            any_param_matched = True
            cur.execute("SELECT DISTINCT vehicle_id FROM pmd_devices WHERE vehicle_id IS NOT NULL")
            assigned_vehicle_ids = list(row[0] for row in cur.fetchall())
            count = len(assigned_vehicle_ids)
            if count > 0:
                sql, sql_params = paginate_query(
                    "SELECT id, registration_number FROM vehicles WHERE id IN %s ORDER BY created_at DESC", [tuple(assigned_vehicle_ids)]
                )
                cur.execute(sql, sql_params)
                rows = cur.fetchall()
            else:
                rows = []
            result['assigned_vehicles'] = {
                "count": count,
                "list": [{"id": r[0], "registration_number": r[1]} for r in rows]
            }

        # Unassigned vehicles
        if 'unassigned_vehicles' in params:
            any_param_matched = True
            cur.execute("SELECT id FROM vehicles")
            all_vehicle_ids = set(row[0] for row in cur.fetchall())
            cur.execute("SELECT DISTINCT vehicle_id FROM pmd_devices WHERE vehicle_id IS NOT NULL")
            assigned_vehicle_ids = set(row[0] for row in cur.fetchall())
            unassigned_vehicle_ids = list(all_vehicle_ids - assigned_vehicle_ids)
            count = len(unassigned_vehicle_ids)
            if count > 0:
                sql, sql_params = paginate_query(
                    "SELECT id, registration_number FROM vehicles WHERE id IN %s ORDER BY created_at DESC", [tuple(unassigned_vehicle_ids)]
                )
                cur.execute(sql, sql_params)
                rows = cur.fetchall()
            else:
                rows = []
            result['unassigned_vehicles'] = {
                "count": count,
                "list": [{"id": r[0], "registration_number": r[1]} for r in rows]
            }

        # Assigned containers
        if 'assigned_containers' in params:
            any_param_matched = True
            cur.execute("SELECT DISTINCT container_id FROM csd_devices WHERE container_id IS NOT NULL")
            assigned_container_ids = list(row[0] for row in cur.fetchall())
            count = len(assigned_container_ids)
            if count > 0:
                sql, sql_params = paginate_query(
                    "SELECT id, plate_number, type, capacity_tons FROM containers WHERE id IN %s ORDER BY created_at DESC", [tuple(assigned_container_ids)]
                )
                cur.execute(sql, sql_params)
                rows = cur.fetchall()
            else:
                rows = []
            result['assigned_containers'] = {
                "count": count,
                "list": [{"id": r[0], "plate_number": r[1], "type": r[2], "capacity_tons": r[3]} for r in rows]
            }

        # Unassigned containers
        if 'unassigned_containers' in params:
            any_param_matched = True
            cur.execute("SELECT id FROM containers")
            all_container_ids = set(row[0] for row in cur.fetchall())
            cur.execute("SELECT DISTINCT container_id FROM csd_devices WHERE container_id IS NOT NULL")
            assigned_container_ids = set(row[0] for row in cur.fetchall())
            unassigned_container_ids = list(all_container_ids - assigned_container_ids)
            count = len(unassigned_container_ids)
            if count > 0:
                sql, sql_params = paginate_query(
                    "SELECT id, plate_number, type, capacity_tons FROM containers WHERE id IN %s ORDER BY created_at DESC", [tuple(unassigned_container_ids)]
                )
                cur.execute(sql, sql_params)
                rows = cur.fetchall()
            else:
                rows = []
            result['unassigned_containers'] = {
                "count": count,
                "list": [{"id": r[0], "plate_number": r[1], "type": r[2], "capacity_tons": r[3]} for r in rows]
            }

        # Always close the cursor and connection
        cur.close()
        conn.close()

        # Return result, or 400 if no valid params
        if any_param_matched:
            return jsonify(result)
        else:
            return jsonify({
                "error": "No valid parameters provided. Please use at least one of the documented query parameters.",
                "valid_params": [
                    "total_pmds", "total_csds", "vehicles", "drivers", "carriers", "containers",
                    "routes", "assigned_pmds_csds", "unassigned_pmds", "unassigned_csds",
                    "assigned_vehicles", "unassigned_vehicles", "assigned_containers", "unassigned_containers"
                ]
            }), 400

    except Exception as e:
        if cur: cur.close()
        if conn: conn.close()
        import logging
        logging.error(f"Error occurred: {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/assignment-summary", methods=["POST"])
def assignment_summary():
    data = request.json
    group_id = data.get("group_id")
    lat = data.get("lat")
    lon = data.get("lon")
    distance_meters = data.get("distance_meters")

    # Debug print to show what the function received
    print(f"[assignment_summary] Received: group_id={group_id}, lat={lat}, lon={lon}, distance_meters={distance_meters}, raw_data={data}")

    if not all([group_id, lat, lon, distance_meters is not None]):
        return jsonify({"error": "Missing required fields: group_id, lat, lon, distance_meters"}), 400

    api_data = get_assignment_and_region_summary(group_id, lat, lon, distance_meters)
    if "error" in api_data:
        return jsonify({"error": api_data["error"]}), 502

    try:
        summary = ask_groq(api_data, PROMPT_TEMPLATE)
    except Exception as e:
        return jsonify({"error": str(e)}), 502

    return jsonify({
        "llm_report": summary,
        "input_data": api_data
    })

# New AI Dashboard Summary endpoint with dynamic handling of fields and error handling
@app.route("/api/ai-dashboard-summary", methods=["POST"])
def ai_dashboard_summary():
    data = request.json

    # Define the core fields (fields that will be used for generating the summary)
    core_fields = [
        "total_assigned_containers", "total_assigned_pmds_csds", "total_assigned_vehicles",
        "total_carriers", "total_containers", "total_csds", "total_drivers", "total_pmds",
        "total_routes", "total_unassigned_containers", "total_unassigned_csds",
        "total_unassigned_pmds", "total_unassigned_vehicles", "total_vehicles"
    ]
    
    # Identify missing fields
    missing_fields = [field for field in core_fields if field not in data]
    if missing_fields:
        print(f"Missing fields: {missing_fields}")
    
    # Log the extra fields if provided (for debugging purposes)
    extra_fields = [field for field in data if field not in core_fields]
    if extra_fields:
        print(f"Extra fields provided: {extra_fields}")

    # Debug print to show what the function received
    print(f"[ai_dashboard_summary] Received data: {data}")

    # Create a custom prompt for the Groq model (adjusted to handle missing fields)
    dashboard_prompt = (
        "You are an experienced logistics data analyst. Given the following dashboard summary data, "
        "please generate a comprehensive, professional report summarizing the key statistics and operations "
        "for the logistics fleet, covering overall fleet health, vehicle assignments, unassigned assets, and other operational insights:\n"
        "- **Assigned Containers:** The number of containers currently assigned to trips.\n"
        "- **Assigned PMDs/CSDs:** The total number of PMD (Prime Mover Devices) and CSD (Container Security Devices) pairings.\n"
        "- **Assigned Vehicles:** Total number of vehicles assigned to trips.\n"
        "- **Carriers:** Total number of carriers operating in the fleet.\n"
        "- **Containers:** Total number of containers in the fleet.\n"
        "- **CSDs:** Total number of CSDs available.\n"
        "- **Drivers:** Total number of active drivers.\n"
        "- **PMDs:** Total number of active PMDs.\n"
        "- **Routes:** Total number of routes available for assignments.\n"
        "- **Unassigned Containers:** Total number of containers not assigned to any trip.\n"
        "- **Unassigned PMDs/CSDs:** Total number of unassigned PMDs and CSDs.\n"
        "- **Unassigned Vehicles:** The total number of vehicles that are currently unassigned.\n"
        "- **Total Vehicles:** Total number of vehicles in the fleet.\n\n"
        "Here is the structured data provided for your analysis:\n"
        f"{json.dumps(data, indent=2)}\n\n"
        "Please provide a concise summary of the fleet operations, highlighting key insights such as the balance between assigned and unassigned assets, fleet efficiency, and any relevant trends."
    )

    try:
        # Pass the dashboard summary data to Groq
        summary = ask_groq(data, dashboard_prompt)
    except Exception as e:
        return jsonify({
            "error": "Error with Groq model request",
            "message": str(e)
        }), 502

    # Return the generated summary and the input data for reference
    return jsonify({
        "status": "success",
        "message": "Report generated successfully. Some fields may be missing.",
        "missing_fields": missing_fields if missing_fields else "None",
        "llm_report": summary,
        "input_data": data
    })

# ---------------------------------------------
# Device Inventory Search and Suggestions
# ---------------------------------------------

# @app.route('/api/device/search', methods=['POST'])
# def search_device():
#     """
#     Search device_inventory by device_type + imei,
#     returning device_id, vtsid and last_update.
#     """
#     payload = request.get_json(force=True)
#     device_type = payload.get('device_type')
#     imei = payload.get('imei')

#     if not device_type or not imei:
#         abort(400, 'Missing required fields: device_type and imei')

#     conn = get_db()
#     with conn.cursor(cursor_factory=RealDictCursor) as cur:
#         cur.execute("""
#             SELECT device_id,
#                    updated_at
#               FROM device_inventory
#              WHERE device_type = %s
#                AND imei        = %s
#             """, (device_type, imei))
#         device = cur.fetchone()
#     conn.close()

#     if not device:
#         abort(404, 'Device not found')

#     # Convert timestamp to ISO string for JSON serialization
#     last_update = device['updated_at']
#     if isinstance(last_update, datetime):
#         last_update = last_update.isoformat()

#     return jsonify({
#         'device_id':  device['device_id'],
#         'last_update': last_update
#     })

# @app.route('/api/device/suggestions', methods=['GET'])
# def suggest_imei():
#     device_type = request.args.get('device_type')
#     q           = request.args.get('query', '')

#     if not device_type:
#         abort(400, 'device_type is required')

#     conn = get_db()
#     with conn.cursor(cursor_factory=RealDictCursor) as cur:
#         cur.execute(
#             """
#             SELECT imei
#               FROM device_inventory
#              WHERE device_type = %s
#                AND imei LIKE %s
#              ORDER BY imei
#              LIMIT 10
#             """,
#             (device_type, f"{q}%")
#         )
#         rows = cur.fetchall()
#     conn.close()

#     return jsonify([r['imei'] for r in rows])

# ------------------------------
# Generic CRUD helpers with improved error handling
# ------------------------------

# def crud_list(table, order_by='id'):
def crud_list(table, order_by='created_at DESC'):
    page, per_page, offset = get_pagination_args()
    conn = get_db()
    try:
        # Regular handling for tables
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            total = cur.fetchone()[0]
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f"SELECT * FROM {table} ORDER BY {order_by} LIMIT %s OFFSET %s", (per_page, offset))
            rows = cur.fetchall()
    finally:
        conn.close()
    total_pages = math.ceil(total / per_page) if per_page else 0
    return jsonify({'total': total, 'page': page, 'per_page': per_page, 'total_pages': total_pages, 'data': rows})

# Special handler for pmd_csd_assignments with joins
def pmd_csd_assignments_list():
    page, per_page, offset = get_pagination_args()
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM pmd_csd_assignments")
            total = cur.fetchone()[0]
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    pca.*,
                    pca.eseal_id,
                    pca.csd_img_url,
                    pca.pmd_img_url,
                    pca.eseal_img_url,
                    pmd.imei as pmd_imei,
                    pmd.sim1_number as pmd_sim1_number,
                    pmd.operator1 as pmd_operator1,
                    pmd.sim2_number as pmd_sim2_number,
                    pmd.operator2 as pmd_operator2,
                    pmd.tracker_model as pmd_tracker_model,
                    pmd.network as pmd_network,
                    pmd.firmware_version as pmd_firmware_version,
                    pmd.purchase_date as pmd_purchase_date,
                    pmd.next_invoice_date as pmd_next_invoice_date,
                    pmd.status as pmd_status,
                    pmd.device_id as pmd_device_id,
                    pmd.vts_id as pmd_vts_id,
                    pmd.last_updated as pmd_last_updated,
                    pmd.vehicle_id as pmd_vehicle_id,
                    csd.imei as csd_imei,
                    csd.sim1_number as csd_sim1_number,
                    csd.operator1 as csd_operator1,
                    csd.sim2_number as csd_sim2_number,
                    csd.operator2 as csd_operator2,
                    csd.tracker_model as csd_tracker_model,
                    csd.network as csd_network,
                    csd.last_updated as csd_last_updated,
                    csd.status as csd_status,
                    csd.container_id as csd_container_id,
                    csd.device_id as csd_device_id,
                    csd.vts_id as csd_vts_id,
                    csd.firmware_version as csd_firmware_version,
                    csd.purchase_date as csd_purchase_date,
                    csd.next_invoice_date as csd_next_invoice_date
                FROM pmd_csd_assignments pca
                LEFT JOIN pmd_devices pmd ON pca.pmd_id = pmd.id
                LEFT JOIN csd_devices csd ON pca.csd_id = csd.id
                ORDER BY pca.created_at DESC
                LIMIT %s OFFSET %s
            """, (per_page, offset))
            rows = cur.fetchall()
    finally:
        conn.close()
    total_pages = math.ceil(total / per_page) if per_page else 0
    return jsonify({'total': total, 'page': page, 'per_page': per_page, 'total_pages': total_pages, 'data': rows})

def crud_get(table, record_id):
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f"SELECT * FROM {table} WHERE id = %s", (record_id,))
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        abort(404, f"{table} record not found")
    return jsonify(row)

def crud_create(table, fields):
    data = request.json or {}
    cols, vals = [], []
    for f in fields:
        if f in data:
            cols.append(f)
            vals.append(data[f])
    if not cols:
        abort(400, "No valid fields provided")
    
    cols_sql = ", ".join(cols)
    params = ", ".join(["%s"] * len(vals))
    sql = f"INSERT INTO {table} ({cols_sql}) VALUES ({params}) RETURNING *"
    conn = get_db()
    try:
        print("SQL:", sql)
        print("VALS:", vals)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                new = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                if isinstance(e, UniqueViolation):
                    detail = f"{table.capitalize()} already exists"
                    if 'name' in data:
                        detail = f"{table.capitalize()} with name '{data['name']}' already exists"
                    abort(409, detail)
                abort(400, str(e))
            except Exception as ex:
                conn.rollback()
                abort(500, f"Database error: {ex}")
    finally:
        conn.close()
    return jsonify(new), 201

# Special handler for pmd_csd_assignments create with duplicate checks
def pmd_csd_assignments_create():
    data = request.form or {}
    # fields allowed in the INSERT
    fields = [
        'pmd_id','csd_id','eseal_id',
        'route_id','departure_time','expected_arrival',
        'assigned_at','detached_at',
    ]
    cols = [f for f in fields if f in data]
    vals = [data[f] for f in cols]
    if not cols:
        abort(400, "No valid fields provided")

    conn = get_db()
    try:
        # ensure weâ€™re in a real transaction
        conn.autocommit = False
        with conn.cursor() as cur:
            # 1) INSERT the assignment
            insert_sql = sql.SQL("""
                INSERT INTO pmd_csd_assignments ({fields})
                VALUES ({placeholders})
                RETURNING id
            """).format(
                fields=sql.SQL(', ').join(map(sql.Identifier, cols)),
                placeholders=sql.SQL(', ').join(sql.Placeholder() * len(vals))
            )
            cur.execute(insert_sql, vals)
            new_id = cur.fetchone()[0]

            # 2) For each optional image, save & update the assignment row.
            for field, sub in [("pmdImage","pmd"), ("csdImage","csd"), ("esealImage","eseal")]:
                url = save_optional(field, sub, new_id)
                if not url:
                    continue

                # update the assignmentâ€™s img_url column
                img_col = sql.Identifier(f"{field.replace('Image','')}_img_url")
                cur.execute(
                    sql.SQL("UPDATE pmd_csd_assignments SET {} = %s WHERE id = %s")
                        .format(img_col),
                    [url, new_id]
                )

                # if this was the esealImage, also CLOSE the e-seal
                if sub == "eseal":
                    eseal_id = data.get("eseal_id")
                    if eseal_id:
                        cur.execute(
                            """
                            UPDATE eseal_devices
                            SET status_seal = %s
                            WHERE id = %s
                            """,
                            ['Closed', eseal_id]
                        )

        # if we get here, everything succeeded
        conn.commit()
    except Exception as e:
        conn.rollback()
        abort(500, f"Database error: {e}")
    finally:
        conn.close()

    return jsonify({"id": new_id}), 201

# Special handler for pmd_vehicle_assignments create with duplicate checks
def pmd_vehicle_assignments_create():
    data = request.json or {}
    fields = ['pmd_id', 'vehicle_id', 'installed_at':
    data = request.json or {}
    fields = ['pmd_id', 'vehicle_id', 'installed_at', 'removed_at']
    cols, vals = [], []
    for f in fields:
        if f in data:
            cols.append(f)
            vals.append(data[f])
    if not cols:
        abort(400, "No valid fields provided")
    
    # Custom duplicate check for pmd_vehicle_assignments
    pmd_id = data.get('pmd_id')
    vehicle_id = data.get('vehicle_id')
    if pmd_id is not None or vehicle_id is not None:
        conn = get_db()
        try:
            with conn.cursor() as cur:
                # Check if pmd_id already exists (PMD already assigned to another vehicle)
                if pmd_id is not None:
                    cur.execute("SELECT 1 FROM pmd_vehicle_assignments WHERE pmd_id = %s AND removed_at IS NULL", (pmd_id,))
                    if cur.fetchone():
                        abort(409, f"PMD device {pmd_id} is already assigned to another vehicle")
                # Check if vehicle_id already exists (Vehicle already has a PMD assigned)
                if vehicle_id is not None:
                    cur.execute("SELECT 1 FROM pmd_vehicle_assignments WHERE vehicle_id = %s AND removed_at IS NULL", (vehicle_id,))
                    if cur.fetchone():
                        abort(409, f"Vehicle {vehicle_id} already has a PMD device assigned")
        finally:
            conn.close()
    
    cols_sql = ", ".join(cols)
    params = ", ".join(["%s"] * len(vals))
    sql = f"INSERT INTO pmd_vehicle_assignments ({cols_sql}) VALUES ({params}) RETURNING *"
    conn = get_db()
    try:
        print("SQL:", sql)
        print("VALS:", vals)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                new = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                if isinstance(e, UniqueViolation):
                    detail = "PMD-Vehicle assignment already exists"
                    abort(409, detail)
                abort(400, str(e))
            except Exception as ex:
                conn.rollback()
                abort(500, f"Database error: {ex}")
    finally:
        conn.close()
    return jsonify(new), 201

# Special handler for vehicles create with carrier boundary check
def vehicles_create():
    data = request.json or {}
    fields = ['registration_number', 'make', 'model', 'year', 'color', 'chassis_number', 'engine_number', 'carrier_id']
    cols, vals = [], []
    
    # Define which fields are integers (to handle empty strings)
    integer_fields = ['year', 'carrier_id']
    
    # Collect the data for the fields, handling empty strings properly
    for f in fields:
        if f in data:
            value = data[f]
            # Skip empty strings for integer fields to avoid database errors
            if f in integer_fields and (value == '' or value is None):
                continue
            # Skip empty strings for other fields too (optional)
            if isinstance(value, str) and value.strip() == '':
                continue
            cols.append(f)
            vals.append(value)
    
    if not cols:
        abort(400, "No valid fields provided")
    
    registration_number = data.get('registration_number')
    carrier_id = data.get('carrier_id')
    
    # Custom check for vehicle registration within the same carrier
    if registration_number and carrier_id:
        conn = get_db()
        try:
            with conn.cursor() as cur:
                # Check if vehicle with the same registration number already exists for a different carrier
                cur.execute("""
                    SELECT 1 FROM vehicles 
                    WHERE registration_number = %s AND carrier_id != %s
                """, (registration_number, carrier_id))
                
                # If a vehicle is already assigned to a different carrier, reject the creation
                if cur.fetchone():
                    abort(409, f"Vehicle with registration number '{registration_number}' is already assigned to another carrier")
                
                # Optionally, check if the same vehicle registration already exists for the same carrier
                cur.execute("""
                    SELECT 1 FROM vehicles 
                    WHERE registration_number = %s AND carrier_id = %s
                """, (registration_number, carrier_id))
                
                # If vehicle exists for the same carrier, abort creation
                if cur.fetchone():
                    abort(409, f"Vehicle with registration number '{registration_number}' already exists for this carrier")
        finally:
            conn.close()

    # SQL insertion for creating the new vehicle
    cols_sql = ", ".join(cols)
    params = ", ".join(["%s"] * len(vals))
    sql = f"INSERT INTO vehicles ({cols_sql}) VALUES ({params}) RETURNING *"
    
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                new_vehicle = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                if isinstance(e, UniqueViolation):
                    detail = "Vehicle with this registration number already exists"
                    abort(409, detail)
                abort(400, str(e))
            except Exception as ex:
                conn.rollback()
                abort(500, f"Database error: {ex}")
    finally:
        conn.close()
    
    return jsonify(new_vehicle), 201

# Special handler for containers create with carrier boundary check
def containers_create():
    data = request.json or {}
    fields = ['plate_number', 'type', 'capacity_tons', 'carrier_id']
    cols, vals = [], []
    
    # Collect the data for the fields
    for f in fields:
        if f in data:
            cols.append(f)
            vals.append(data[f])
    
    if not cols:
        abort(400, "No valid fields provided")
    
    plate_number = data.get('plate_number')
    carrier_id = data.get('carrier_id')
    
    # Custom check for container plate_number within the same carrier
    if plate_number and carrier_id:
        conn = get_db()
        try:
            with conn.cursor() as cur:
                # Check if container with the same plate_number already exists for this carrier
                cur.execute("""
                    SELECT 1 FROM containers 
                    WHERE plate_number = %s AND carrier_id = %s
                """, (plate_number, carrier_id))
                
                # If container already exists for this carrier, reject creation
                if cur.fetchone():
                    abort(409, f"Container with plate number '{plate_number}' already exists for this carrier")
        finally:
            conn.close()

    # SQL insertion for creating the new container
    cols_sql = ", ".join(cols)
    params = ", ".join(["%s"] * len(vals))
    sql = f"INSERT INTO containers ({cols_sql}) VALUES ({params}) RETURNING *"
    
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                new_container = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                if isinstance(e, UniqueViolation):
                    detail = "Container with this plate number already exists"
                    abort(409, detail)
                abort(400, str(e))
            except Exception as ex:
                conn.rollback()
                abort(500, f"Database error: {ex}")
    finally:
        conn.close()
    
    return jsonify(new_container), 201

# Special handler for vehicle_driver_assignments create with duplicate checks
def vehicle_driver_assignments_create():
    data = request.json or {}
    fields = ['vehicle_id','driver_id','start_time','end_time']
    cols, vals = [], []
    for f in fields:
        if f in data:
            cols.append(f)
            vals.append(data[f])
    if not cols:
        abort(400, "No valid fields provided")
    
    # Custom duplicate check for vehicle_driver_assignments
    vehicle_id = data.get('vehicle_id')
    driver_id = data.get('driver_id')
    if vehicle_id is not None or driver_id is not None:
        conn = get_db()
        try:
            with conn.cursor() as cur:
                # Check if vehicle already has an active driver assignment
                if vehicle_id is not None:
                    cur.execute("SELECT 1 FROM vehicle_driver_assignments WHERE vehicle_id = %s AND end_time IS NULL", (vehicle_id,))
                    if cur.fetchone():
                        abort(409, f"Vehicle {vehicle_id} already has an active driver assignment")
                # Check if driver already has an active vehicle assignment
                if driver_id is not None:
                    cur.execute("SELECT 1 FROM vehicle_driver_assignments WHERE driver_id = %s AND end_time IS NULL", (driver_id,))
                    if cur.fetchone():
                        abort(409, f"Driver {driver_id} already has an active vehicle assignment")
        finally:
            conn.close()
    
    cols_sql = ", ".join(cols)
    params = ", ".join(["%s"] * len(vals))
    sql = f"INSERT INTO vehicle_driver_assignments ({cols_sql}) VALUES ({params}) RETURNING *"
    conn = get_db()
    try:
        print("SQL:", sql)
        print("VALS:", vals)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                new = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                if isinstance(e, UniqueViolation):
                    detail = "Vehicle-Driver assignment already exists"
                    abort(409, detail)
                abort(400, str(e))
            except Exception as ex:
                conn.rollback()
                abort(500, f"Database error: {ex}")
    finally:
        conn.close()
    return jsonify(new), 201

def crud_update(table, record_id, fields):
    data = request.json or {}
    sets, vals = [], []
    for f in fields:
        if f in data:
            sets.append(f"{f} = %s")
            vals.append(data[f])
    if not sets:
        abort(400, "No valid fields provided")
    vals.append(record_id)
    sql = f"UPDATE {table} SET {', '.join(sets)}, updated_at = now() WHERE id = %s RETURNING *"
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(sql, vals)
                updated = cur.fetchone()
                conn.commit()
            except IntegrityError as e:
                conn.rollback()
                if isinstance(e, UniqueViolation):
                    abort(409, f"{table} unique constraint violated on update")
                abort(400, str(e))
    finally:
        conn.close()
    if not updated:
        abort(404, f"{table} record not found")
    return jsonify(updated)

# --- Friendly names for foreign key constraint errors ---
FK_FRIENDLY_NAMES = {
    'vehicles': "vehicle(s)",
    'drivers': "driver(s)",
    'containers': "container(s)",
    'pmd_devices': "PMD device(s)",
    'csd_devices': "CSD device(s)",
    'eseal_devices': "eSeal device(s)",
    'pmd_vehicle_assignments': "PMD-vehicle assignment(s)",
    'pmd_csd_assignments': "PMD-CSD assignment(s)",
    'media': "media file(s)",
    'routes': "route(s)",
    'route_stops': "route stop(s)",
    'trips': "trip(s)",
    'trip_halts': "trip halt(s)",
    # Add more as needed
}

def crud_delete(table, record_id):
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            try:
                cur.execute(f"DELETE FROM {table} WHERE id = %s RETURNING *", (record_id,))
                deleted = cur.fetchone()
                conn.commit()
            except ForeignKeyViolation as fk_err:
                conn.rollback()
                # Extract all "on table" matches and use the last one (which is the child/conflicting table)
                import re
                tables = re.findall(r'on table "(\w+)"', str(fk_err))
                ref_table = tables[-1] if tables else None
                friendly = FK_FRIENDLY_NAMES.get(ref_table, f"related record(s) in '{ref_table}'" if ref_table else "another record")
                abort(409, (
                    f"Unable to delete: This record is linked to existing {friendly}. "
                    "Please remove or update all related items before deleting."
                ))
            except Exception as ex:
                conn.rollback()
                abort(500, "Sorry, an unexpected problem occurred. Please try again or contact support.")
    finally:
        conn.close()
    if not deleted:
        abort(404, f"{table.capitalize()} not found.")
    return jsonify(deleted)

# ------------------------------
# Table schemas for CRUD (unchanged)
# ------------------------------
schemas = {
    'roles': ['name'],
    'users': ['username','email','password_hash','role_id'],
    'carriers': ['code','name','contact_person','phone','email','address','city','region'],
    'vehicles': ['registration_number','make','model','year','color','chassis_number','engine_number','carrier_id'],
    'drivers': ['name','cnic_number','license_number','phone','address','date_of_birth','joining_date','emergency_contact','blood_group','carrier_id'],
    'vehicle_driver_assignments': ['vehicle_id','driver_id','start_time','end_time'],
    'containers': ['plate_number','type','capacity_tons','carrier_id'],
    # 'pmd_devices': ['imei_1','sim1_number','operator1','phone1','imei_2','sim2_number','operator2','phone2','model','network','firmware_version','purchase_date','next_invoice_date','status'],
    'pmd_devices': ['imei','sim1_number','operator1','sim2_number','operator2','tracker_model','network','purchase_date','next_invoice_date','device_id','vts_id','last_updated','vehicle_id','configuration_date', 'ready_to_install'],
    # 'csd_devices': ['imei_1','sim1_number','operator1','phone1','imei_2','sim2_number','operator2','phone2','model','network','last_updated','connectivity','status','container_id'],
    'csd_devices': ['imei','sim1_number','operator1','sim2_number','operator2','tracker_model','network','last_updated','container_id','device_id','vts_id','purchase_date','next_invoice_date','configuration_date', 'ready_to_install'],
    'eseal_devices': ['qr_number', 'seal_number'],
    'pmd_vehicle_assignments': ['pmd_id','vehicle_id','installed_at','removed_at'],
    'pmd_csd_assignments': ['pmd_id','csd_id','assigned_at','detached_at','eseal_id','route_id','departure_time','expected_arrival','eseal_img_url','csd_img_url','pmd_img_url'],
    'media': ['entity_type','entity_id','url','is_primary'],
    'routes': ['name', 'origin', 'destination', 'route_type','origin_lat','origin_long','destination_lat','destination_long'],
    'route_stops': ['route_id','stop_order','location_name','is_city'],
    # 'trips': ['pmd_id','csd_id','route_id','departure_time','expected_arrival','status'],
    'trips': ['paired_assignment', 'route_id', 'departure_time', 'expected_arrival', 'status', 'note'],
    'trip_halts': ['trip_id','route_stop_id','scheduled_halt_duration','actual_halt_duration']
}

# Register CRUD routes dynamically (unchanged)
for table, fields in schemas.items():
    bp = table.replace('_', '-')
    if table == 'pmd_csd_assignments':
        # Special handling for pmd_csd_assignments
        app.add_url_rule("/api/pmd-csd-assignments", "pmd_csd_assignments_list", pmd_csd_assignments_list, methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create", pmd_csd_assignments_create, methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
    elif table == 'pmd_vehicle_assignments':
        # Special handling for pmd_vehicle_assignments
        app.add_url_rule(f"/api/{bp}", f"{table}_list",
                        lambda table=table: crud_list(table, order_by='created_at DESC'), methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create", pmd_vehicle_assignments_create, methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
    elif table == 'vehicles':
        # Special handling for vehicles (carrier boundary check)
        app.add_url_rule(f"/api/{bp}", f"{table}_list",
                        lambda table=table: crud_list(table, order_by='created_at DESC'), methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create", vehicles_create, methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
    elif table == 'drivers':
        # Special handling for drivers (carrier boundary check)
        app.add_url_rule(f"/api/{bp}", f"{table}_list",
                        lambda table=table: crud_list(table, order_by='created_at DESC'), methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create", drivers_create, methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
    elif table == 'containers':
        # Special handling for containers (carrier boundary check)
        app.add_url_rule(f"/api/{bp}", f"{table}_list",
                        lambda table=table: crud_list(table, order_by='created_at DESC'), methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create", containers_create, methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
    elif table == 'csd_devices':
        # Special handling for CSD devices (date field handling)
        app.add_url_rule(f"/api/{bp}", f"{table}_list",
                        lambda table=table: crud_list(table, order_by='created_at DESC'), methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create", csd_devices_create, methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
    elif table == 'pmd_devices':
        # Special handling for PMD devices (date field handling)
        app.add_url_rule(f"/api/{bp}", f"{table}_list",
                        lambda table=table: crud_list(table, order_by='created_at DESC'), methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create", pmd_devices_create, methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
    elif table == 'vehicle_driver_assignments':
        # Special handling for vehicle_driver_assignments
        # app.add_url_rule(f"/api/{bp}", f"{table}_list",
        #                 lambda table=table: crud_list(table, order_by='created_at DESC'), methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_list", vehicle_driver_assignments_list_full, methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create", vehicle_driver_assignments_create, methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
    else:
        # Regular handling for other tables
        app.add_url_rule(f"/api/{bp}", f"{table}_list",
                        lambda table=table: crud_list(table, order_by='created_at DESC'), methods=['GET'])
        app.add_url_rule(f"/api/{bp}", f"{table}_create",
                         lambda table=table, fields=fields: crud_create(table, fields),
                         methods=['POST'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_get",
                         lambda record_id, table=table: crud_get(table, record_id),
                         methods=['GET'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_update",
                         lambda record_id, table=table, fields=fields: crud_update(table, record_id, fields),
                         methods=['PUT'])
        app.add_url_rule(f"/api/{bp}/<record_id>", f"{table}_delete",
                         lambda record_id, table=table: crud_delete(table, record_id),
                         methods=['DELETE'])
# -----------------------------
# OTHER THEN CRUD FUNCTIONS
# -----------------------------
app.add_url_rule("/api/pmd-csd-assignments-list-full", "pmd_csd_assignments_list_full", pmd_csd_assignments_list_full, methods=["GET"])
app.add_url_rule("/api/pmd-csd-assignments-list-full/<group_id>", "pmd_csd_assignment_group_detail", pmd_csd_assignment_group_detail, methods=["GET"])
app.add_url_rule('/api/dashboard-summary', 'api_dashboard_summary', api_dashboard_summary, methods=['GET'])
app.add_url_rule("/api/assignment-summary", "assignment_summary", assignment_summary, methods=["POST"])
app.add_url_rule("/api/ai-dashboard-summary", "ai_dashboard_summary", ai_dashboard_summary, methods=["POST"])
app.add_url_rule('/api/entity-details-any', 'entity_details_any', entity_details, methods=['GET'])

# # ------------------------------
# Custom error handlers (JSON only)
# ------------------------------
@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(500)
def handle_error(error):
    response = {
        "error": {
            "code": error.code,
            "name": error.name,
            "message": error.description
        }
    }
    return jsonify(response), error.code



    from datetime import datetime


# â€¦  UPDATED CODE  â€¦

@app.route('/api/device/search', methods=['POST'])
def search_device():
    """
    Search device_inventory by device_type + imei,
    returning device_id, vtsid and last_update.
    """
    payload = request.get_json(force=True)
    device_type = payload.get('device_type')
    imei = payload.get('imei')

    if not device_type or not imei:
        abort(400, 'Missing required fields: device_type and imei')

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT 
            di.device_id,
            di.updated_at,
            tmd.tracker_name
        FROM device_inventory di
        JOIN tracker_model_details tmd ON di.tracker_model = tmd.id
        WHERE di.device_type = %s
          AND di.imei= %s
            """, (device_type, imei))
        device = cur.fetchone()
    conn.close()

    if not device:
        abort(404, 'Device not found')

    # Convert timestamp to ISO string for JSON serialization
    last_update = device['updated_at']
    if isinstance(last_update, datetime):
        last_update = last_update.isoformat()

    return jsonify({
    'device_id': device['device_id'],
    'tracker_model': device['tracker_name'],
    'last_update': last_update
    })


@app.route('/api/device/suggestions', methods=['GET'])
def suggest_imei():
    device_type = request.args.get('device_type')
    q           = request.args.get('query', '')

    if not device_type:
        abort(400, 'device_type is required')

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT imei
              FROM device_inventory
             WHERE device_type = %s
               AND imei LIKE %s
             ORDER BY imei
             LIMIT 10
            """,
            (device_type, f"{q}%")
        )
        rows = cur.fetchall()
    conn.close()

    return jsonify([r['imei'] for r in rows])


@app.route('/api/vehicle/search', methods=['GET'])
def search_vehicle():
    q = request.args.get('query', '')

    if not q:
        abort(400, 'query is required')

    # Debug: Print what we're searching for
    print(f"[search_vehicle] Searching for: '{q}'")

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        # First, let's see what registration numbers exist
        cur.execute("SELECT registration_number FROM vehicles ORDER BY registration_number")
        all_vehicles = cur.fetchall()
        print(f"[search_vehicle] All vehicles in DB: {[v['registration_number'] for v in all_vehicles]}")
        
        # Now search with case-insensitive pattern, including vehicle ID
        cur.execute(
            """
            SELECT id, registration_number
              FROM vehicles
             WHERE registration_number ILIKE %s
             ORDER BY registration_number
             LIMIT 10
            """,
            (f"%{q}%",)  # match anywhere in the string
        )
        rows = cur.fetchall()
        print(f"[search_vehicle] Found matches: {[{'id': r['id'], 'registration_number': r['registration_number']} for r in rows]}")
    conn.close()

    # Return both vehicle ID and registration number
    return jsonify([{'id': r['id'], 'registration_number': r['registration_number']} for r in rows])



@app.route('/api/pmd-devices/list-with-status-search', methods=['GET'])
def pmd_devices_with_status_search():   # <-- use a different name
    # Get pagination parameters
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 20))
    offset = (page - 1) * per_page
    
    conn = get_db()
    
    try:
        # Get total count using regular cursor
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM pmd_devices")
            total = cur.fetchone()[0]
            
        # Get paginated results using RealDictCursor
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT p.*, v.registration_number as vehicle_registration
                FROM pmd_devices p
                LEFT JOIN vehicles v ON p.vehicle_id = v.id
                ORDER BY p.created_at DESC, p.id DESC 
                LIMIT %s OFFSET %s
            """, [per_page, offset])
            rows = cur.fetchall()
            
            # Add assignment status for each row
            for row in rows:
                trip = get_current_trip_for_entity('pmd', row['id'])
                row['is_assigned'] = bool(trip)
                row['current_trip'] = trip
    finally:
        conn.close()
    
    # Calculate pagination info
    import math
    total_pages = math.ceil(total / per_page) if per_page else 0
    
    return jsonify({
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'data': rows
    })



@app.route('/api/pmd-devices/search', methods=['GET'])
def pmd_devices_search_by_imei():
    """
    Search PMD devices by IMEI or vehicle registration with pagination support.
    Query params:
      - q: Search query for IMEI or vehicle registration (supports partial matches)
      - page: page number (default: 1)
      - per_page: items per page (default: 20)
    """
    # Get search and pagination parameters
    search_query = request.args.get('q', '').strip()
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 20))
    offset = (page - 1) * per_page
    
    # If no search query provided, return empty results
    if not search_query:
        return jsonify({
            'total': 0,
            'page': page,
            'per_page': per_page,
            'total_pages': 0,
            'data': [],
            'search_query': search_query,
            'has_more': False
        })
    
    conn = get_db()
    
    try:
        # Single search parameter for both IMEI and vehicle registration
        search_param = f"%{search_query}%"
        
        # Search in both IMEI and vehicle registration with OR condition
        where_clause = "WHERE (p.imei ILIKE %s OR v.registration_number ILIKE %s)"
        search_params = [search_param, search_param]
        
        # Get total count for search results
        with conn.cursor() as cur:
            count_sql = f"""
                SELECT COUNT(*) 
                FROM pmd_devices p 
                LEFT JOIN vehicles v ON p.vehicle_id = v.id 
                {where_clause}
            """
            cur.execute(count_sql, search_params)
            total = cur.fetchone()[0]
            
        # Get paginated search results
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            search_sql = f"""
                SELECT p.*, v.registration_number as vehicle_registration
                FROM pmd_devices p
                LEFT JOIN vehicles v ON p.vehicle_id = v.id
                {where_clause}
                ORDER BY p.created_at DESC, p.id DESC 
                LIMIT %s OFFSET %s
            """
            cur.execute(search_sql, search_params + [per_page, offset])
            rows = cur.fetchall()
            
            # Add assignment status for each row
            for row in rows:
                trip = get_current_trip_for_entity('pmd', row['id'])
                row['is_assigned'] = bool(trip)
                row['current_trip'] = trip
                
    finally:
        conn.close()
    
    # Calculate pagination info
    import math
    total_pages = math.ceil(total / per_page) if per_page and total > 0 else 0
    has_more = page < total_pages
    
    return jsonify({
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'data': rows,
        'search_query': search_query,
        'has_more': has_more,
        'showing': f"{min((page - 1) * per_page + 1, total)}-{min(page * per_page, total)} of {total} results" if total > 0 else "No results found"
    })
@app.route('/api/csd-devices/search', methods=['GET'])
def csd_devices_search_by_imei():
    """
    Search CSD devices by IMEI with pagination support.
    Query params:
      - imei: IMEI number to search for (supports partial matches)
      - page: page number (default: 1)
      - per_page: items per page (default: 20)
    """
    # Get search and pagination parameters
    imei_query = request.args.get('imei', '').strip()
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 20))
    offset = (page - 1) * per_page
    
    # If no IMEI query provided, return empty results
    if not imei_query:
        return jsonify({
            'total': 0,
            'page': page,
            'per_page': per_page,
            'total_pages': 0,
            'data': [],
            'search_query': imei_query,
            'has_more': False
        })
    
    conn = get_db()
    
    try:
        # Build search condition for IMEI
        search_condition = "WHERE c.imei ILIKE %s"
        search_param = f"%{imei_query}%"
        
        # Get total count for search results
        with conn.cursor() as cur:
            count_sql = f"SELECT COUNT(*) FROM csd_devices c {search_condition}"
            cur.execute(count_sql, [search_param])
            total = cur.fetchone()[0]
            
        # Get paginated search results
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            search_sql = f"""
                SELECT c.*, cont.plate_number as container_plate_number
                FROM csd_devices c
                LEFT JOIN containers cont ON c.container_id = cont.id
                {search_condition}
                ORDER BY c.created_at DESC, c.id DESC 
                LIMIT %s OFFSET %s
            """
            cur.execute(search_sql, [search_param, per_page, offset])
            rows = cur.fetchall()
            
            # Add assignment status for each row
            for row in rows:
                trip = get_current_trip_for_entity('csd', row['id'])
                row['is_assigned'] = bool(trip)
                row['current_trip'] = trip
                
    finally:
        conn.close()
    
    # Calculate pagination info
    import math
    total_pages = math.ceil(total / per_page) if per_page and total > 0 else 0
    has_more = page < total_pages
    
    return jsonify({
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'data': rows,
        'search_query': imei_query,
        'has_more': has_more,
        'showing': f"{min((page - 1) * per_page + 1, total)}-{min(page * per_page, total)} of {total} results" if total > 0 else "No results found"
    })


@app.route("/api/create_trip", methods=["POST"])
def create_trip():  # ------------- main entry point -----------------
    form = request.form or {}
    files = request.files or {}

    # NEW: normalize + validate incoming fields
    trip_type = (form.get("trip_type") or "").strip().upper() or None
    gd_no     = (form.get("gd_no") or form.get("gd_number") or form.get("gd") or "").strip() or None
    print(form)

    required = ("pmd_id", "csd_id", "eseal_id",
                "route_id", "departure_time", "expected_arrival")
    missing  = [f for f in required if not form.get(f)]
    if missing:
        abort(400, f"Missing fields: {', '.join(missing)}")

    # ------------ start a DB transaction -------------
    conn = get_db()
    conn.autocommit = False
    assignment_id = trip_id = None           # will be returned if all good
    saved_files   = []                        # track files for rollback cleanup

    try:
        with conn.cursor() as cur:

            # 1) INSERT into pmd_csd_assignments ------------------------
            assignment_cols = [
                'pmd_id','csd_id','eseal_id',
                'route_id','departure_time','expected_arrival',
                'assigned_at','detached_at'
            ]
            cols_present = [c for c in assignment_cols if form.get(c)]
            vals_present = [form[c]         for c in cols_present]

            insert_assignment = sql.SQL("""
                INSERT INTO pmd_csd_assignments ({fields})
                VALUES ({placeholders})
                RETURNING id
            """).format(
                fields       = sql.SQL(', ').join(map(sql.Identifier, cols_present)),
                placeholders = sql.SQL(', ').join(sql.Placeholder() * len(vals_present))
            )
            cur.execute(insert_assignment, vals_present)
            assignment_id = cur.fetchone()[0]

            # 1a) optional images --------------------------------------
            for field, sub in [("pmdImage","pmd"),
                               ("csdImage","csd"),
                               ("esealImage","eseal")]:
                if field not in files:                 # nothing uploaded
                    continue
                url = save_optional(field, sub, assignment_id)
                saved_files.append(url)                # keep for cleanup

                img_col = sql.Identifier(f"{sub}_img_url")
                cur.execute(
                    sql.SQL("UPDATE pmd_csd_assignments SET {} = %s WHERE id = %s")
                       .format(img_col),
                    [url, assignment_id]
                )

                # Special case â†’ closing the e-seal
                if sub == "eseal" and form.get("eseal_id"):
                    cur.execute(
                        "UPDATE eseal_devices SET status_seal = %s WHERE id = %s",
                        ["Closed", form["eseal_id"]]
                    )

            # 2) INSERT into trips -------------------------------------
            trip_cols = ['paired_assignment','route_id','departure_time',
                         'expected_arrival','status','note']
            trip_vals = [assignment_id,
                         form['route_id'],
                         form['departure_time'],
                         form['expected_arrival'],
                         form.get('status', 'planned'),
                         form.get('note', '')]

            insert_trip = sql.SQL("""
                INSERT INTO trips ({fields})
                VALUES ({placeholders})
                RETURNING id
            """).format(
                fields       = sql.SQL(', ').join(map(sql.Identifier, trip_cols)),
                placeholders = sql.SQL(', ').join(sql.Placeholder() * len(trip_vals))
            )
            cur.execute(insert_trip, trip_vals)
            trip_id = cur.fetchone()[0]



            # 3) ASSIGN DRIVER TO VEHICLE --------------------------------
               # 2b) Derive the vehicle_id from our PMD record
            cur.execute(
                "SELECT vehicle_id FROM pmd_devices WHERE id = %s",
                (form['pmd_id'],)
            )
            row = cur.fetchone()
            if not row or not row[0]:
                # no link â†’ either 404 or skip assignment entirely
                abort(404, f"No vehicle linked to PMD {form['pmd_id']}")
            vehicle_id = row[0]

            driver_id  = form.get("driver_id")
            # Only proceed if BOTH IDs are provided
            if vehicle_id and driver_id:
                # a) Vehicle must not already have an active driver
                cur.execute(
                    "SELECT 1 FROM vehicle_driver_assignments WHERE vehicle_id = %s AND end_time IS NULL",
                    (vehicle_id,)
                )
                if cur.fetchone():
                    abort(409, f"Vehicle {vehicle_id} already has an active driver assignment")

                # b) Driver must not already be assigned elsewhere
                cur.execute(
                    "SELECT 1 FROM vehicle_driver_assignments WHERE driver_id = %s AND end_time IS NULL",
                    (driver_id,)
                )
                if cur.fetchone():
                    abort(409, f"Driver {driver_id} already has an active vehicle assignment")

                # Perform the new assignment
                cur.execute(
                    """
                    INSERT INTO vehicle_driver_assignments
                        (vehicle_id, driver_id, start_time, end_time)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    [vehicle_id, driver_id, form['departure_time'], form.get('end_time')]
                )
                vda_id = cur.fetchone()[0]
            elif vehicle_id or driver_id:
                # One was provided without the other â†’ bad request
                abort(400, "Both vehicle_id and driver_id must be provided to assign a driver")

            # 3) INSERT trip halts  ------------------------------------
            halts_raw = form.get("halts", "[]")
            try:
                halts = json.loads(halts_raw) or []
            except ValueError:
                raise ValueError("`halts` must be valid JSON")

            halt_sql = """
                INSERT INTO trip_halts
                      (trip_id, route_stop_id, scheduled_halt_duration, actual_halt_duration)
                VALUES (%s,      %s,           %s,                       %s)
            """
            for h in halts:
                cur.execute(
                    halt_sql,
                    [trip_id,
                     h["route_stop_id"],
                     h["scheduled_halt_duration"],
                     h.get("actual_halt_duration", "00:00:00")]
                )

                # (a) Fetch back any DB-generated timestamps or URLs if you need them)
            cur.execute("""
                SELECT assigned_at, detached_at,
                       pmd_img_url, csd_img_url, eseal_img_url
                  FROM pmd_csd_assignments
                 WHERE id = %s
            """, (assignment_id,))
            assigned_at, detached_at, pmd_img, csd_img, eseal_img = cur.fetchone()

            # (b) Build your log columns + values
            log_cols = [
                'assignment_id','pmd_id','csd_id','eseal_id',
                'route_id','departure_time','expected_arrival',
                'assigned_at','detached_at',
                'pmd_img_url','csd_img_url','eseal_img_url',
                'trip_id','status','note',
                'vehicle_id','driver_id','vda_id','driver_start','driver_end'
            ]
            log_vals = [
                assignment_id,
                form['pmd_id'], form['csd_id'], form['eseal_id'],
                form['route_id'], form['departure_time'], form['expected_arrival'],
                assigned_at, detached_at,
                pmd_img, csd_img, eseal_img,
                trip_id,
                form.get('status','planned'),
                form.get('note',''),
                vehicle_id if 'vehicle_id' in locals() else None,
                form.get('driver_id'),
                vda_id,
                form.get('departure_time'),
                form.get('end_time')
            ]

            insert_log = sql.SQL("""
                INSERT INTO trip_logs ({fields})
                VALUES ({placeholders})
            """).format(
                fields       = sql.SQL(', ').join(map(sql.Identifier, log_cols)),
                placeholders = sql.SQL(', ').join(sql.Placeholder() * len(log_vals))
            )
            cur.execute(insert_log, log_vals)

            # 4) Insert into add_trip_col for later tracking
            # Get container_id and carrier_id from the relevant tables
            cur.execute("""
                SELECT c.id AS container_id, v.carrier_id
                FROM csd_devices csd
                LEFT JOIN containers c ON csd.container_id = c.id
                LEFT JOIN vehicles v ON v.id = %s
                WHERE csd.id = %s
            """, (vehicle_id, form['csd_id']))
            link_row = cur.fetchone()
            
            if link_row and link_row[0] and link_row[1]:
                container_id = link_row[0]
                carrier_id   = link_row[1]
            
                cols = ["container_id", "carrier_id", "trip_log_id"]
                vals = [container_id,   carrier_id,   trip_id]
            
                if trip_type is not None:
                    cols.append("trip_type")
                    vals.append(trip_type)
            
                if gd_no is not None:
                    cols.append("gd_no")
                    vals.append(gd_no)
            
                insert_add_trip = sql.SQL("""
                    INSERT INTO add_trip_col ({fields})
                    VALUES ({placeholders})
                """).format(
                    fields=sql.SQL(", ").join(map(sql.Identifier, cols)),
                    placeholders=sql.SQL(", ").join(sql.Placeholder() * len(vals))
                )
                cur.execute(insert_add_trip, vals)
            else:
                app.logger.warning("Skipping add_trip_col insert â€” missing container_id or carrier_id")

    
        # ---- all good, make it permanent ----------------------------
        conn.commit()
        return jsonify({"assignment_id": assignment_id, "trip_id": trip_id}), 201

    except Exception as exc:
        conn.rollback()

        # delete files that were already saved (best-effort)
        for path in saved_files:
            try: os.remove(path)
            except Exception: pass

        app.logger.error("Trip creation failed: %s\n%s", exc, traceback.format_exc())
        abort(500, f"Database error: {exc}")

    finally:
        conn.close()


#..... Driver New API Pagination  ..... #
@app.route('/api/drivers/page', methods=['GET'])
def drivers_paginated():
    # Get page and size from query params (default: page=1, size=20)
    page = int(request.args.get('page', 1))
    size = int(request.args.get('size', 10))
    offset = (page - 1) * size

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM drivers where id NOT IN (select driver_id from vehicle_driver_assignments where end_time IS NULL) ORDER BY id LIMIT %s OFFSET %s", (size, offset))
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/drivers/search', methods=['GET'])
def search_drivers():
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify([])

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        # Search by name or phone (case-insensitive)
        cur.execute("""
            SELECT * FROM drivers
            WHERE id NOT IN (select driver_id from vehicle_driver_assignments where end_time IS NULL) and LOWER(name) LIKE %s OR phone LIKE %s
            ORDER BY id LIMIT 10
        """, (f'%{q.lower()}%', f'%{q}%'))
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

#..... PMD New API Pagination  ..... #
@app.route('/api/pmd/page', methods=['GET'])
def pmd_paginated():
    page = int(request.args.get('page', 1))
    size = int(request.args.get('size', 20))
    offset = (page - 1) * size

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT id, imei, device_id FROM public.pmd_devices where id NOT IN (SELECT pmd_id FROM public.trip_logs where status IN ('planned', 'started', 'approved')) ORDER BY id ASC LIMIT %s OFFSET %s",
            (size, offset)
        )
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/pmd/search', methods=['GET'])
def search_pmd():
    q = request.args.get('q', '').strip().lower()
    if not q:
        return jsonify([])

    like = f"%{q}%"
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT id, imei, device_id
            FROM public.pmd_devices
            WHERE id NOT IN (SELECT pmd_id FROM public.trip_logs where status IN ('planned', 'started', 'approved')) and LOWER(imei) LIKE %s OR LOWER(device_id) LIKE %s
            ORDER BY id ASC
            LIMIT 10
        """, (like, like))
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)


@app.route('/api/csd/page', methods=['GET'])
def csd_paginated():
    page = int(request.args.get('page', 1))
    size = int(request.args.get('size', 20))
    offset = (page - 1) * size

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT id, imei, device_id FROM public.csd_devices where id NOT IN (SELECT csd_id FROM public.trip_logs where status IN ('planned', 'started', 'approved')) ORDER BY id ASC LIMIT %s OFFSET %s",
            (size, offset)
        )
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/csd/search', methods=['GET'])
def search_csd():
    q = request.args.get('q', '').strip().lower()
    if not q:
        return jsonify([])

    like = f"%{q}%"
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT id, imei, device_id
            FROM public.csd_devices
            WHERE id NOT IN (SELECT csd_id FROM public.trip_logs where status IN ('planned', 'started', 'approved')) and LOWER(imei) LIKE %s OR LOWER(device_id) LIKE %s
            ORDER BY id ASC LIMIT 10
        """, (like, like))
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)


@app.route('/api/eseal/page', methods=['GET'])
def eseal_paginated():
    page = int(request.args.get('page', 1))
    size = int(request.args.get('size', 20))
    offset = (page - 1) * size

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT id, imei, seal_number,qr_number FROM public.eseal_devices where id NOT IN (SELECT eseal_id FROM public.trip_logs where status IN ('planned', 'started', 'approved')) ORDER BY id ASC LIMIT %s OFFSET %s",
            (size, offset)
        )
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)

@app.route('/api/eseal/search', methods=['GET'])
def search_eseals():
    q = request.args.get('q', '').strip().lower()
    if not q:
        return jsonify([])

    like = f"%{q}%"
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT id, imei, seal_number
            FROM public.eseal_devices
            WHERE id NOT IN (SELECT eseal_id FROM public.trip_logs where status IN ('planned', 'started', 'approved')) and LOWER(seal_number) LIKE %s
               OR LOWER(imei) LIKE %s
            ORDER BY id ASC
            LIMIT 10
        """, (like, like))
        rows = cur.fetchall()
    conn.close()
    return jsonify(rows)


# @app.route('/api/trip_logs', methods=['GET'])
# def list_trip_logs():
#     """
#     Returns trip logs with pagination.
#     Query params:
#       - page:      which page (1-based)
#       - per_page:  how many per page
#     """
#     page     = int(request.args.get("page", 1))
#     per_page = int(request.args.get("per_page", 9))
#     offset   = (page - 1) * per_page

#     base_sql = """
#         FROM public.trip_logs tl
#         JOIN public.vehicles v  ON v.id = tl.vehicle_id
#         JOIN public.routes   r  ON r.id = tl.route_id
#     """

#     count_sql = f"SELECT COUNT(*) AS total {base_sql};"
#     data_sql  = f"""
#       SELECT
#         tl.id,
#         v.registration_number AS veh_reg_no,
#         v.make                AS veh_make,
#         v.model               AS veh_model,
#         r.origin              AS route_origin,
#         r.destination         AS route_destination,
#         tl.status
#       {base_sql}
#       ORDER BY tl.id ASC
#       LIMIT %s OFFSET %s;
#     """

#     conn = get_db()
#     try:
#         with conn.cursor(cursor_factory=RealDictCursor) as cur:
#             # total count
#             cur.execute(count_sql)
#             total = cur.fetchone()["total"]

#             # paged data
#             cur.execute(data_sql, (per_page, offset))
#             rows = cur.fetchall()
#     finally:
#         conn.close()

#     return jsonify({
#         "data": rows,
#         "total": total,
#         "page": page,
#         "per_page": per_page
#     })


@app.route('/api/trip_logs', methods=['GET'])
def list_trip_logs():
    """
    Returns trip logs with pagination and optional status filter.
    Query params:
      - page:       which page (1-based)
      - per_page:   how many per page
      - status:     single or multiple (e.g., planned OR planned,approved OR ?status=planned&status=approved)
    """
    page     = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 9))
    offset   = (page - 1) * per_page

    # ---- NEW: parse & validate statuses (case-insensitive) ----
    VALID = {"cancelled", "completed", "planned", "approved", "started"}

    raw_statuses = request.args.getlist("status")  # handles ?status=a&status=b
    if len(raw_statuses) == 1 and ("," in raw_statuses[0]):
        raw_statuses = [s for s in raw_statuses[0].split(",")]

    statuses = [s.strip().lower() for s in raw_statuses if s.strip()]
    statuses = [s for s in statuses if s in VALID]  # keep only valid ones

    # Build SQL
    base_sql = """
        FROM public.trip_logs tl
        JOIN public.vehicles v  ON v.id = tl.vehicle_id
        JOIN public.routes   r  ON r.id = tl.route_id
        LEFT JOIN public.pmd_csd_assignments pca ON tl.assignment_id = pca.id
        LEFT JOIN public.csd_devices csd        ON pca.csd_id = csd.id
        LEFT JOIN public.containers c           ON csd.container_id = c.id
        LEFT JOIN public.eseal_devices ed ON ed.id=tl.eseal_id
    """

    where_clauses = []
    params_count  = []
    params_data   = []

    if statuses:
        # IN (%s, %s, ...)
        placeholders = ", ".join(["%s"] * len(statuses))
        where_clauses.append(f"tl.status IN ({placeholders})")
        params_count.extend(statuses)
        params_data.extend(statuses)

    where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    count_sql = f"SELECT COUNT(*) AS total {base_sql}{where_sql};"
    data_sql  = f"""
      SELECT
        tl.id,
        v.registration_number AS veh_reg_no,
        v.make                AS veh_make,
        v.model               AS veh_model,
        r.origin              AS route_origin,
        r.destination         AS route_destination,
        c.plate_number        AS container_no,
        RIGHT(ed.qr_number, 6)           AS eseal_no,
        tl.status
      {base_sql}
      {where_sql}
      ORDER BY tl.id ASC
      LIMIT %s OFFSET %s;
    """

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # total count
            cur.execute(count_sql, tuple(params_count))
            total = cur.fetchone()["total"]

            # paged data
            cur.execute(data_sql, tuple(params_data + [per_page, offset]))
            rows = cur.fetchall()
    finally:
        conn.close()

    return jsonify({
        "data": rows,
        "total": total,
        "page": page,
        "per_page": per_page
    })



@app.route('/api/trip_logs/<uuid:trip_id>/details', methods=['GET'])
def trip_details(trip_id):
    register_uuid()
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # PMD
            cur.execute("""
                SELECT p.imei,p.device_id,p.vts_id,p.status FROM public.pmd_devices p
                JOIN public.trip_logs tl ON p.id = tl.pmd_id
                WHERE tl.id = %s
            """, (trip_id,))
            pmd = cur.fetchall()

            # CSD
            cur.execute("""
                SELECT c.imei,c.device_id,c.vts_id,c.status FROM public.csd_devices c
                JOIN public.trip_logs tl ON c.id = tl.csd_id
                WHERE tl.id = %s
            """, (trip_id,))
            csd = cur.fetchall()

            # E-Seal
            cur.execute("""
                SELECT e.imei,e.seal_number,e.status_seal,e.status	 FROM public.eseal_devices e
                JOIN public.trip_logs tl ON e.id = tl.eseal_id
                WHERE tl.id = %s
            """, (trip_id,))
            eseal = cur.fetchall()

            # Route
            cur.execute("""
                SELECT r.id,r.origin,r.destination FROM public.routes r
                JOIN public.trip_logs tl ON r.id = tl.route_id
                WHERE tl.id = %s
            """, (trip_id,))
            route = cur.fetchone()

            # Halts
            cur.execute("""
            SELECT
  rs.location_name,
  th.scheduled_halt_duration,
  th.actual_halt_duration
FROM public.trip_halts AS th
JOIN public.route_stops AS rs
  ON rs.id = th.route_stop_id
	where th.trip_id= %s
ORDER BY th.scheduled_halt_duration DESC;
            """, (trip_id,))
            halts = cur.fetchall()

            # Route stops
            cur.execute("""
                SELECT location_name FROM public.route_stops
                WHERE route_id = %s
                ORDER BY stop_order
            """, (route['id'],))
            stops = cur.fetchall()

        return jsonify({
            'pmd_info': pmd,
            'csd_info': csd,
            'eseal_info': eseal,
            'route_info': route,
            'halts': halts,
            'route_stops': stops
        })
    finally:
        conn.close()

@app.route('/api/trip_logs/<uuid:trip_id>/start', methods=['POST'])
def start_trip(trip_id):
    register_uuid()

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE public.trip_logs
                SET status = 'started'
                WHERE id = %s
            """, (trip_id,))
            conn.commit()
        return jsonify({'success': True}), 200
    finally:
        conn.close()

@app.route('/api/trip_logs/<uuid:trip_id>/approve', methods=['POST'])
def approve_trip(trip_id):
    """
    Marks the given trip as approved.
    """
    register_uuid()  # if you need to track this request
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE public.trip_logs
                SET status = 'approved'
                WHERE id = %s
                """,
                (trip_id,),
            )
            conn.commit()
        return jsonify({"success": True}), 200
    except Exception as e:
        conn.rollback()
        abort(500, f"Failed to approve trip: {e}")
    finally:
        conn.close()

@app.route('/api/trip_logs/<uuid:trip_id>/cancel', methods=['POST'])
def cancel_trip(trip_id):
    """
    Marks the given trip as approved.
    """
    register_uuid()  # if you need to track this request
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE public.trip_logs
                SET status = 'cancelled'
                WHERE id = %s
                """,
                (trip_id,),
            )
            conn.commit()
        return jsonify({"success": True}), 200
    except Exception as e:
        conn.rollback()
        abort(500, f"Failed to approve trip: {e}")
    finally:
        conn.close()


@app.route('/api/routes/<route_id>/coords', methods=['GET'])
def get_route_coords(route_id):
    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT origin_lat, origin_long,
                   destination_lat, destination_long
              FROM routes
             WHERE id = %s
        """, (route_id,))
        row = cur.fetchone()
    conn.close()

    if not row:
        abort(404, 'Route not found')
    return jsonify({
        'origin_lat':        row['origin_lat'],
        'origin_long':       row['origin_long'],
        'destination_lat':   row['destination_lat'],
        'destination_long':  row['destination_long'],
    })



# @app.route('/api/routes/<route_id>/coords', methods=['PUT'])
# def update_route_coords(route_id):
#     data = request.get_json(force=True) or {}
#     # build dynamic SET clause
#     fields = []
#     vals = []
#     for f in ('origin_lat','origin_long','destination_lat','destination_long'):
#         if f in data:
#             fields.append(f"{f} = %s")
#             vals.append(data[f])
#     if not fields:
#         abort(400, 'No coordinates provided')

#     vals.append(route_id)
#     sql = f"""
#       UPDATE routes
#          SET {', '.join(fields)},
#              updated_at = now()
#        WHERE id = %s
#        RETURNING id, origin_lat, origin_long, destination_lat, destination_long
#     """
#     conn = get_db()
#     with conn.cursor(cursor_factory=RealDictCursor) as cur:
#         cur.execute(sql, vals)
#         updated = cur.fetchone()
#         conn.commit()
#     conn.close()

#     if not updated:
#         abort(404, 'Route not found')
#     return jsonify(updated), 200

#     data = request.get_json() or {}
#     route_id  = data.get('route_id')
#     seq       = data.get('seq')
#     latitude  = data.get('latitude')
#     longitude = data.get('longitude')
#     status    = data.get('status', 'ok')

#     # basic validation
#     if not all([route_id, seq is not None, latitude is not None, longitude is not None]):
#         abort(400, "Missing required fields: route_id, seq, latitude, longitude")

#     insert_sql = """
#         INSERT INTO route_waypoints
#             (route_id, seq, latitude, longitude, status)
#         VALUES (%s, %s, %s, %s, %s)
#         RETURNING id, route_id, seq, latitude, longitude, status
#     """
#     conn = get_db()
#     try:
#         with conn.cursor(cursor_factory=RealDictCursor) as cur:
#             cur.execute(insert_sql, (route_id, seq, latitude, longitude, status))
#             new_wp = cur.fetchone()
#             conn.commit()
#     except IntegrityError as e:
#         conn.rollback()
#         abort(400, str(e))
#     finally:
#         conn.close()

#     return jsonify(new_wp), 201

@app.route('/api/routes/<route_id>/coords', methods=['PUT'])
def update_route_coords(route_id):
    data = request.get_json(force=True) or {}

    # 1) Collect any origin/dest fields
    fields = []
    vals   = []
    for f in ('origin_lat','origin_long','destination_lat','destination_long'):
        if f in data:
            fields.append(f"{f} = %s")
            vals.append(data[f])

    # 2) Pull out waypoint arrays
    waypoints        = data.get('waypoints')                 # main way
    alt_waypoints    = data.get('alternative_waypoints')     # alternative way

    if not fields and waypoints is None and alt_waypoints is None:
        abort(400, 'No coordinates or waypoints provided')

    # final WHERE bind
    vals.append(route_id)

    # build SQL for coords update
    update_sql = f"""
      UPDATE routes
         SET {', '.join(fields) if fields else 'updated_at = now()'},
             updated_at = now()
       WHERE id = %s
       RETURNING id, origin_lat, origin_long, destination_lat, destination_long
    """

    # insert a single waypoint (now includes halt_min)
    insert_wp_sql = """
        INSERT INTO route_waypoints
            (route_id, seq, latitude, longitude, status, routestatus, halt_min)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id, route_id, seq, latitude, longitude, status, routestatus, halt_min
    """

    def _parse_halt_min(val):
        """
        Accepts None, number-like strings, ints.
        Clamps to 0..600. Returns None when unusable.
        """
        if val is None:
            return None
        try:
            n = int(val)
            if n < 0: n = 0
            if n > 600: n = 600
            return n
        except (ValueError, TypeError):
            return None

    def insert_wp_list(cur, route_id: str, wps: list, routestatus: str):
        inserted = []
        for idx, wp in enumerate(wps, start=1):
            lat    = wp.get('lat')
            lng    = wp.get('lng')
            status = wp.get('status', 'ok')

            # Accept both "haltMin" (frontend) and "halt_min" (API/DB)
            halt_min_raw = wp.get('halt_min', wp.get('haltMin'))
            halt_min     = _parse_halt_min(halt_min_raw)

            if lat is None or lng is None:
                abort(400, f"Waypoint #{idx} missing lat or lng")

            cur.execute(
                insert_wp_sql,
                (route_id, idx, lat, lng, status, routestatus, halt_min)
            )
            inserted.append(cur.fetchone())
        return inserted

    conn = get_db()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                updated_route = None

                # 3) Update origin/destination if provided
                if fields:
                    cur.execute(update_sql, vals)
                    updated_route = cur.fetchone()
                    if not updated_route:
                        abort(404, 'Route not found')

                # NOTE: If you want to REPLACE existing waypoints instead of appending,
                # uncomment these two lines:
                # cur.execute("DELETE FROM route_waypoints WHERE route_id = %s", (route_id,))

                # 4) Insert main waypoints
                inserted_wps = []
                if waypoints:
                    inserted_wps = insert_wp_list(cur, route_id, waypoints, 'main')

                # 5) Insert alternative waypoints (route status = 'alt')
                inserted_alt_wps = []
                if alt_waypoints:
                    inserted_alt_wps = insert_wp_list(cur, route_id, alt_waypoints, 'alt')

    except IntegrityError as e:
        conn.rollback()
        abort(400, str(e))
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    # 6) Build response payload
    resp = {}
    if updated_route:
        resp['route'] = updated_route
    if waypoints:
        resp['waypoints'] = inserted_wps
    if alt_waypoints:
        resp['alternative_waypoints'] = inserted_alt_wps

    return jsonify(resp), 200

    data = request.get_json(force=True) or {}

    # 1) Collect any origin/dest fields
    fields = []
    vals   = []
    for f in ('origin_lat','origin_long','destination_lat','destination_long'):
        if f in data:
            fields.append(f"{f} = %s")
            vals.append(data[f])

    # 2) Pull out waypoint arrays
    waypoints        = data.get('waypoints')                 # main way
    alt_waypoints    = data.get('alternative_waypoints')     # alternative way  â† NEW

    if not fields and waypoints is None and alt_waypoints is None:
        abort(400, 'No coordinates or waypoints provided')

    # final WHERE bind
    vals.append(route_id)

    # build SQL for coords update
    update_sql = f"""
      UPDATE routes
         SET {', '.join(fields) if fields else 'updated_at = now()'},
             updated_at = now()
       WHERE id = %s
       RETURNING id, origin_lat, origin_long, destination_lat, destination_long
    """

    # insert a single waypoint (supports route_status)
    insert_wp_sql = """
        INSERT INTO route_waypoints
            (route_id, seq, latitude, longitude, status, routestatus)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id, route_id, seq, latitude, longitude, status, routestatus
    """

    def insert_wp_list(cur, route_id: str, wps: list, routestatus: str):
        inserted = []
        for idx, wp in enumerate(wps, start=1):
            lat    = wp.get('lat')
            lng    = wp.get('lng')
            status = wp.get('status', 'ok')
            if lat is None or lng is None:
                abort(400, f"Waypoint #{idx} missing lat or lng")
            cur.execute(
                insert_wp_sql,
                (route_id, idx, lat, lng, status, routestatus)
            )
            inserted.append(cur.fetchone())
        return inserted

    conn = get_db()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                updated_route = None

                # 3) Update origin/destination if provided
                if fields:
                    cur.execute(update_sql, vals)
                    updated_route = cur.fetchone()
                    if not updated_route:
                        abort(404, 'Route not found')

                # NOTE: If you want to REPLACE existing waypoints instead of appending,
                # uncomment these two lines:
                # cur.execute("DELETE FROM route_waypoints WHERE route_id = %s", (route_id,))

                # 4) Insert main waypoints
                inserted_wps = []
                if waypoints:
                    inserted_wps = insert_wp_list(cur, route_id, waypoints, 'main')

                # 5) Insert alternative waypoints with route_status='alt'  â† NEW
                inserted_alt_wps = []
                if alt_waypoints:
                    inserted_alt_wps = insert_wp_list(cur, route_id, alt_waypoints, 'alt')

    except IntegrityError as e:
        conn.rollback()
        abort(400, str(e))
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    # 6) Build response payload
    resp = {}
    if updated_route:
        resp['route'] = updated_route
    if waypoints:
        resp['waypoints'] = inserted_wps
    if alt_waypoints:
        resp['alternative_waypoints'] = inserted_alt_wps   # â† NEW

    return jsonify(resp), 200


@app.get("/api/carriers/search")
def list_or_search_carriers():
    """
    GET /api/carriers
    Query params:
      q          (optional) search text
      page       (optional, default 1)
      per_page   (optional, default 10, max 50)

    Behavior:
      - If q is empty/missing: return the first page (10 by default), newest first.
      - If q is present: return up to 10 â€œbestâ€ matches ordered by:
            exact name > name startswith > name contains > code contains > shorter name > name ASC
    """
    q = (request.args.get("q") or "").strip()

    # pagination
    try:
        page = max(int(request.args.get("page", 1)), 1)
    except Exception:
        page = 1
    try:
        per_page = int(request.args.get("per_page", 10))
        per_page = max(1, min(per_page, 50))
    except Exception:
        per_page = 10

    offset = (page - 1) * per_page

    # columns to return
    fields = """
        id, code, name, contact_person, phone, email, city, region, created_at
    """

    params = []
    count_params = []

    if not q:
        # -------- No search: just list newest first --------
        sql = f"""
            SELECT {fields}
            FROM carriers
            ORDER BY created_at DESC NULLS LAST, id DESC
            LIMIT %s OFFSET %s
        """
        params = [per_page, offset]

        count_sql = "SELECT COUNT(*)::int AS total FROM carriers"
        count_params = []
    else:
        # -------- Search mode (portable â€“ no extensions needed) --------
        # Prioritize:
        #   1) exact name
        #   2) name starts with q
        #   3) name contains q
        #   4) code contains q
        #   5) shorter names
        #   6) alphabetical by name
        like_any = f"%{q}%"
        like_starts = f"{q}%"

        where_clause = """
            (lower(name) LIKE lower(%s)) OR
            (lower(name) LIKE lower(%s)) OR
            (lower(code) LIKE lower(%s)) OR
            (lower(code) LIKE lower(%s))
        """
        # We pass both patterns twice (for name+code)
        where_params = [like_any, like_starts, like_any, like_starts]

        sql = f"""
            SELECT {fields}
            FROM carriers
            WHERE {where_clause}
            ORDER BY
                (lower(name) = lower(%s)) DESC,          -- exact name
                (lower(name) LIKE lower(%s)) DESC,        -- name startswith
                (position(lower(%s) in lower(name)) > 0) DESC,  -- name contains
                (position(lower(%s) in lower(code)) > 0) DESC,  -- code contains
                length(name) ASC,                         -- shorter names
                name ASC
            LIMIT %s OFFSET %s
        """
        params = [*where_params, q, like_starts, q, q, per_page, offset]

        count_sql = f"SELECT COUNT(*)::int AS total FROM carriers WHERE {where_clause}"
        count_params = where_params

    conn = get_db()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

        cur.execute(count_sql, count_params)
        total = cur.fetchone()["total"]

    return jsonify({
        "ok": True,
        "data": rows,
        "page": page,
        "per_page": per_page,
        "total": total,
        "total_pages": math.ceil(total / per_page) if per_page else 1
    })


@app.route('/api/trips/pmd-devices/vehicle', methods=['GET'])
def get_vehicle_by_pmd_imei():
    """
    Return the attached vehicle registration number for a given PMD IMEI.
    Query Params:
      - imei: PMD device IMEI
    Example:
      /api/pmd-devices/vehicle?imei=861919081403775
    """
    imei = request.args.get('imei', '').strip()
    if not imei:
        return jsonify({"error": "IMEI is required"}), 400

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT v.registration_number
                FROM pmd_devices p
                LEFT JOIN vehicles v ON v.id = p.vehicle_id
                WHERE p.imei = %s
                LIMIT 1;
            """, (imei,))
            row = cur.fetchone()

        if not row or not row.get('registration_number'):
            return jsonify({
                "imei": imei,
                "vehicle_registration": None,
                "message": "No vehicle attached or IMEI not found"
            }), 404

        return jsonify({
            "imei": imei,
            "vehicle_registration": row['registration_number']
        }), 200

    except Exception as e:
        print("Error in get_vehicle_by_pmd_imei:", str(e))
        return jsonify({"error": str(e)}), 500

    finally:
        conn.close()

@app.route('/api/trips/csd-devices/container', methods=['GET'])
def get_csd_container_info():
    """
    Return container number and bonded carrier name for a given CSD IMEI.
    Query Params:
      - imei: CSD device IMEI
    Example:
      /api/csd-devices/container?imei=868659064789003
    """
    imei = request.args.get('imei', '').strip()
    if not imei:
        return jsonify({"error": "IMEI is required"}), 400

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    c.plate_number AS container_no,
                    cr.name AS bonded_carrier
                FROM csd_devices cd
                LEFT JOIN containers c ON c.id = cd.container_id
                LEFT JOIN carriers cr ON cr.id = c.carrier_id
                WHERE cd.imei = %s
                LIMIT 1;
            """, (imei,))
            row = cur.fetchone()

        if not row:
            return jsonify({
                "imei": imei,
                "container_no": None,
                "bonded_carrier": None,
                "message": "No container or carrier found for this IMEI"
            }), 404

        return jsonify({
            "imei": imei,
            "container_no": row.get("container_no"),
            "bonded_carrier": row.get("bonded_carrier")
        }), 200

    except Exception as e:
        print("Error in get_csd_container_info:", str(e))
        return jsonify({"error": str(e)}), 500

    finally:
        conn.close()



@app.route("/api/vts-id/<device_id>", methods=["GET"])
def get_vts_id(device_id):
    try:
        conn = get_db()
        cur = conn.cursor()
        query = """
            SELECT vts_id
            FROM pmd_devices
            WHERE device_id = %s
            UNION ALL
            SELECT vts_id
            FROM csd_devices
            WHERE device_id = %s;
        """
        cur.execute(query, (device_id, device_id))
        rows = cur.fetchall()
        cur.close()
        conn.close()
        return jsonify({"device_id": device_id, "vts_ids": [r[0] for r in rows]})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/listcontainers', methods=['GET'])
def get_containers():
    """
    Get containers with pagination and search by plate_number
    Query parameters:
    - page: page number (default: 1)
    - per_page: items per page (default: 10)
    - search: search term for plate_number (optional)
    """
    try:
        # Get pagination parameters
        page = int(request.args.get('page', 1))
        per_page = int(request.args.get('per_page', 10))
        search_term = request.args.get('search', '').strip()
        
        # Validate parameters
        if page < 1 or per_page < 1:
            abort(400, 'Page and per_page must be positive integers')
        
        offset = (page - 1) * per_page
        
        conn = get_db()
        
        # Build query with optional search
        base_query = """
            SELECT c.*, 
                   cr.name as carrier_name,
                   cr.code as carrier_code
            FROM containers c
            LEFT JOIN carriers cr ON c.carrier_id = cr.id
        """
        count_query = "SELECT COUNT(*) FROM containers c"
        
        # Use separate parameter lists for count and data queries
        where_conditions = []
        search_params = []
        
        # Add search condition if provided
        if search_term:
            where_conditions.append("c.plate_number ILIKE %s")
            search_params.append(f"{search_term}%")
        
        # Add WHERE clause if conditions exist
        where_clause = ""
        if where_conditions:
            where_clause = " WHERE " + " AND ".join(where_conditions)
            base_query += where_clause
            count_query += where_clause
        
        # Add ordering and pagination to base query
        base_query += " ORDER BY c.created_at DESC LIMIT %s OFFSET %s"
        
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Get total count - use only search parameters
            cur.execute(count_query, search_params)
            total = cur.fetchone()['count']
            
            # Get paginated data - combine search params with pagination params
            data_params = search_params + [per_page, offset]
            cur.execute(base_query, data_params)
            containers = cur.fetchall()
        
        conn.close()
        
        # Calculate pagination info
        total_pages = math.ceil(total / per_page) if total > 0 and per_page > 0 else 0
        
        return jsonify({
            'data': containers,
            'total': total,
            'page': page,
            'per_page': per_page,
            'total_pages': total_pages,
            'has_next': page < total_pages,
            'has_prev': page > 1,
            'search_term': search_term  # Include for debugging
        })
        
    except ValueError:
        abort(400, 'Invalid page or per_page parameter')
    except Exception as e:
        print(f"Error in get_containers: {str(e)}")
        abort(500, 'Internal server error')


@app.route('/api/updatecontainercarrier/<uuid:container_id>', methods=['PUT'])
def update_container_carrier(container_id):
    """
    Update the carrier_id of a specific container.
    Request JSON body:
    {
        "carrier_id": <new_carrier_id>
    }
    """
    conn = None
    try:
        data = request.get_json()
        carrier_id = data.get("carrier_id")

        if not carrier_id:
            abort(400, "Missing 'carrier_id' in request body")

        conn = get_db()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Check if container exists
            cur.execute("SELECT id FROM containers WHERE id = %s", (str(container_id),))
            container = cur.fetchone()
            if not container:
                abort(404, f'Container with id {container_id} not found')

            # Verify the carrier exists
            cur.execute("SELECT id FROM carriers WHERE id = %s", (str(carrier_id),))
            carrier = cur.fetchone()
            if not carrier:
                abort(404, f'Carrier with id {carrier_id} not found')

            # Perform the update
            cur.execute("""
                UPDATE containers
                SET carrier_id = %s
                WHERE id = %s
                RETURNING id, carrier_id, updated_at
            """, (str(carrier_id), str(container_id)))
            
            updated_container = cur.fetchone()
            conn.commit()

        return jsonify({
            'message': 'Carrier updated successfully',
            'container': updated_container
        }), 200

    except ValueError as ve:
        abort(400, f'Invalid input data: {str(ve)}')
    except psycopg2.Error as db_error:
        if conn:
            conn.rollback()
        print(f"Database error in update_container_carrier: {str(db_error)}")
        abort(500, 'Database operation failed')
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"Unexpected error in update_container_carrier: {str(e)}")
        abort(500, 'Internal server error')
    finally:
        if conn:
            conn.close()

@app.route('/api/getlatestpacket', methods=['GET'])
def get_latest_packet():
    """
    Get the latest packet for a device
    Query parameters:
    - device_id: device identifier (required)
    - type: 'csd' or 'pmd' (default: 'csd')
    """
    try:
        device_id = request.args.get('device_id', '').strip()
        packet_type = request.args.get('type', 'csd').strip().lower()

        if not device_id:
            abort(400, 'device_id is required')

        if packet_type not in ['csd', 'pmd']:
            abort(400, "type must be 'csd' or 'pmd'")

        conn = get_db()
        table_name = 'csd_packets' if packet_type == 'csd' else 'tracker2'
        
        query = f"""
            SELECT * FROM {table_name}
            WHERE LOWER(device_id) = LOWER(%s)
            ORDER BY id DESC
            LIMIT 1
        """

        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, (device_id,))
            record = cur.fetchone()
        
        conn.close()

        if not record:
            return jsonify({
                'data': None,
                'message': f"No {packet_type} record found for device {device_id}"
            }), 404

        return jsonify({
            'data': record,
            'device_id': device_id,
            'type': packet_type
        })

    except Exception as e:
        print(f"Error in get_latest_packet: {str(e)}")
        abort(500, 'Internal server error')


# Import and register PMD routes
from routes.pmd_devices_reports import register_pmd_routes
register_pmd_routes(app, get_db)

# Import and register dashboard routes
from routes.dashboard_routes import register_dashboard_routes
register_dashboard_routes(app, get_db)


from routes.news_routes import register_news_routes
register_news_routes(app, get_db)

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5001, debug=True)


# app = Flask(