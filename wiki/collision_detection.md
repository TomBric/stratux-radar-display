# Collision Detection (TCAS) in Stratux Radar Display

## Overview

The collision detection in Stratux Radar Display implements a simplified TCAS (Traffic Collision Avoidance System) that detects potential collisions between the own aircraft and other air traffic. The main function `calc_tcas_state` analyzes flight paths and classifies the threat situation into different priority levels. Mode-S aircraft without position are classified by `calc_modes_tcas_state`.

It is switched on with the option `-acd` (`--advanced_collision_detection`). Without it, the simple detection is used: each aircraft within half of the radar range and the altitude limit is a TA.

## How It Works

### 1. Data Preparation

The function receives two data structures:

**Traffic Data:**
- `Lat`, `Lng`: GPS position of traffic
- `Alt`: Altitude in feet
- `Track`: Course in degrees
- `Speed`: Speed in knots
- `Vvel`: Vertical speed in feet/minute

**Situation Data (Own Aircraft):**
- `latitude`, `longitude`: Own GPS position
- `own_altitude`: Own altitude in feet
- `course`: Own course
- `gps_speed`: Own speed
- `climb_rate`: Own climb rate. It is measured by the baro sensor of Stratux or by an OGN tracker, otherwise calculated from the altitude with a Kalman filter

### 2. Coordinate Transformation

GPS coordinates are transformed into a Cartesian coordinate system:

```python
# Reference point in the middle between both aircraft
lat_ref = (own["lat"] + intr["lat"]) / 2.0
lon_ref = (own["lon"] + intr["lon"]) / 2.0

# Convert to nautical miles (NM)
x, y = latlon_to_xy_nm(lat, lon, lat_ref, lon_ref)
vx, vy = track_gs_to_vxy(track_deg, gs_kt)
```

### 3. Tau Calculation (Time to Closest Approach)

The core function `tcas_tau` calculates the time to closest approach (CPA):

**Horizontal Tau Calculation:**
- Relative position: `rx = xB - xA`, `ry = yB - yA`
- Relative velocity: `vx = vBx - vAx`, `vy = vBy - vAy`
- Time to CPA: `tau_h = -dot / v2` (where `dot = rx*vx + ry*vy`)
- Distance at CPA: Calculation of minimum distance

**Vertical Tau Calculation:**
- Relative altitude: `z_rel = intr["alt_ft"] - own["alt_ft"]`
- Relative vertical speed: `v_rel_z = intr["vs_fpm"] - own["vs_fpm"]`
- Time to vertical convergence: `tau_v = -z_rel / v_rel_z`

### 4. Thresholds and Classification

The system uses multi-level thresholds for threat evaluation:

#### Potential Collision Thresholds:
- **COLLISION_THRESHOLD**: 180 seconds (3 minutes)
- **COLLISION_DIST_THRESHOLD**: 1.5 NM
- **COLLISION_DIST_CURRENT_THRESHOLD**: 0.3 NM
- **COLLISION_ALT_THRESHOLD**: 2000 feet

#### TA (Traffic Advisory) Thresholds:
- **TA_THRESHOLD**: 30 seconds
- **TA_DIST_THRESHOLD**: 0.3 NM
- **TA_DIST_CURRENT_THRESHOLD**: 0.1 NM
- **TA_ALT_THRESHOLD**: 500 feet

#### RA (Resolution Advisory) Thresholds:
- **RA_THRESHOLD**: 20 seconds
- **RA_DIST_THRESHOLD**: 0.1 NM
- **RA_DIST_CURRENT_THRESHOLD**: 0.1 NM
- **RA_ALT_THRESHOLD**: 300 feet

The `..._DIST_CURRENT_THRESHOLD` values are compared with the current distance, independent of the flight paths. The code also contains `..._ALT_CURRENT_THRESHOLD` values (200, 100 and 50 feet). They have no effect, because they are smaller than the altitude thresholds above.

### 5. Decision Logic

The function `assess_threat` evaluates horizontal and vertical threats separately and combines them (simplified):

```python
# Horizontal threat assessment
h_ra = ((0 < tau_h <= RA_THRESHOLD and d_cpa <= RA_DIST_THRESHOLD)
        or gps_distance_nm <= RA_DIST_CURRENT_THRESHOLD)
h_ta = ((0 < tau_h <= TA_THRESHOLD and d_cpa <= TA_DIST_THRESHOLD)
        or gps_distance_nm <= TA_DIST_CURRENT_THRESHOLD)
h_coll = ((0 < tau_h <= COLLISION_THRESHOLD and d_cpa <= COLLISION_DIST_THRESHOLD)
          or gps_distance_nm <= COLLISION_DIST_CURRENT_THRESHOLD)

# Vertical threat assessment
v_ra = abs(h_diff) <= RA_ALT_THRESHOLD or (0 < tau_v <= RA_THRESHOLD * FACTOR_MARGIN)
v_ta = abs(h_diff) <= TA_ALT_THRESHOLD or (0 < tau_v <= TA_THRESHOLD * FACTOR_MARGIN)
v_coll = abs(h_diff) <= COLLISION_ALT_THRESHOLD or (0 < tau_v <= COLLISION_THRESHOLD * FACTOR_MARGIN)
```

### 6. Priority Assignment

Both the horizontal AND the vertical condition of a level must be met. The highest level is assigned:

| Priority | Time to CPA | Distance at CPA | or distance now | Altitude difference | or same altitude within |
|----------|-------------|-----------------|-----------------|---------------------|-------------------------|
| **RA (1)** Resolution Advisory | ≤ 20 s | ≤ 0.1 NM | ≤ 0.1 NM | ≤ 300 ft | 24 s |
| **TA (2)** Traffic Advisory | ≤ 30 s | ≤ 0.3 NM | ≤ 0.1 NM | ≤ 500 ft | 36 s |
| **Potential collision (3)** | ≤ 180 s | ≤ 1.5 NM | ≤ 0.3 NM | ≤ 2000 ft | 216 s |
| **No collision (4)** | - | - | - | - | - |
| **Unclear (0)** incomplete data | - | - | - | - | - |

### 7. Mode-S Aircraft

Mode-S aircraft have no position. Two Kalman filters calculate the closing speed from the estimated distance and the vertical speed from the altitude. Implausible distances (jumps) are ignored.

- Time to CPA: `tau_h = distance / closing speed`. The distance at the CPA is unknown, so it is not checked.
- The times and altitude differences are the same as in the table above.
- RA if the aircraft is within 0.1 NM and 300 ft, even if it does not come closer.
- No collision if it is more than 5000 ft (`MODE_S_OUTLIER_ALT_THRESHOLD`) or 10 NM (`MODE_S_OUTLIER_DIST_THRESHOLD`) away, the estimation is not reliable then.

### 8. Incomplete Data

- **No valid speed for 29 seconds** (e.g. older transponders that only send position and altitude): the closest approach cannot be calculated. The simple detection is used: TA if the aircraft is within half of the radar range and the altitude limit, but at most 1000 ft (`FALLBACK_ALT_LIMIT`), otherwise no collision. For shorter gaps, the last valid speed, track and vertical speed are used.
- **Altitude unknown or older than 29 seconds**: unclear, no warning. Stratux sends altitude 0 until an altitude is received, so an aircraft at exactly 0 ft pressure altitude is also unclear.
- **Mode-S aircraft with unknown distance** (estimated distance 0): unclear, no warning.
- **Own GPS not active or own ground speed 0**: aircraft with a position are unclear, no warning.

## Visualization

The colors depend on the display:

| Priority | Color displays (OLED 1.5", ST7789) | Epaper displays |
|----------|------------------------------------|-----------------|
| **RA (1)** | Red, enlarged symbol | Filled, largest symbol |
| **TA (2)** | Yellow | Filled |
| **Potential collision (3)** | Black (light mode) or white (dark mode) | Not filled, thicker outline |
| **No collision (4)** | Light green | Not filled, thin outline |
| **Unclear (0)** | White (light mode) or gray (dark mode) | Not filled, medium outline |

Mode-S aircraft are displayed as circles. The line of the circle is thickest for RA and thinner for TA.

## Sound

- **RA**: "Alarm: traffic ...", spoken up to 3 times, every 10 seconds, with priority over other messages
- **TA**: "traffic ...", spoken up to 3 times, every 30 seconds
- **Clear of conflict**: spoken when the last RA or TA is over. It is not spoken if the state only became unclear, e.g. because data was lost.
- Potential collisions are not spoken.

## Safety Factors

The system uses safety factors (`FACTOR_MARGIN = 1.2`) for vertical tau calculation to ensure conservative estimates and provide buffer for measurement inaccuracies.

## Limitations

1. **Simplified Flight Path Model**: Assumes straight-line motion
2. **No Maneuver Consideration**: Course or altitude changes are not predicted
3. **GPS Accuracy**: Accuracy depends on GPS data quality
4. **Mode-S Distance**: It is only estimated from the signal strength
5. **Real-time Requirements**: Calculations must be efficient for regular updates

## Integration

The `tcas_to_prio` function converts textual states to numeric priorities used for color coding and visual representation in the radar display.

This system provides basic collision avoidance functionality suitable for general aviation but does not replace professional TCAS implementations.
