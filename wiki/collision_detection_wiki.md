# Collision Detection (TCAS) in Stratux Radar Display

## Overview

The Stratux Radar Display implements a simplified TCAS (Traffic Collision Avoidance System) that detects potential collisions using the `calc_tcas_state` function. It analyzes relative positions and velocities to classify threat levels.

It is switched on with the option `-acd` (`--advanced_collision_detection`). Without it, the simple detection is used: each aircraft within half of the radar range and the altitude limit is a TA.

## How It Works

### 1. Input Data
- **Traffic**: GPS position, altitude, course, speed, vertical speed
- **Own Aircraft**: GPS position, altitude, course, speed, climb rate (measured or calculated from the altitude)

### 2. Coordinate Transformation
GPS coordinates are converted to Cartesian coordinates using a reference point between both aircraft. Velocities are transformed to x,y components for vector calculations.

### 3. Tau Calculation (Time to CPA)
The system calculates time to Closest Point of Approach (CPA):

**Horizontal:**
- Relative position and velocity vectors
- Time to CPA: `tau = -dot_product / velocity_magnitude²`
- Distance at CPA calculated from relative motion

**Vertical:**
- Relative altitude and vertical speed
- Time to vertical convergence: `tau = -altitude_diff / vertical_speed_diff`

### 4. Threat Classification

Multi-level thresholds determine threat levels:

| Priority | Time to CPA | Distance at CPA | or distance now | Altitude difference | or same altitude within |
|----------|-------------|-----------------|-----------------|---------------------|-------------------------|
| **RA (1)** Resolution Advisory | ≤ 20 s | ≤ 0.1 NM | ≤ 0.1 NM | ≤ 300 ft | 24 s |
| **TA (2)** Traffic Advisory | ≤ 30 s | ≤ 0.3 NM | ≤ 0.1 NM | ≤ 500 ft | 36 s |
| **Potential collision (3)** | ≤ 180 s | ≤ 1.5 NM | ≤ 0.3 NM | ≤ 2000 ft | 216 s |
| **No collision (4)** | - | - | - | - | - |
| **Unclear (0)** incomplete data | - | - | - | - | - |

### 5. Decision Logic
Both horizontal AND vertical conditions must be met for each threat level, and the highest level is used. The time until both aircraft have the same altitude contains a safety factor of 1.2.

### 6. Mode-S Aircraft
Mode-S aircraft have no position. Two Kalman filters calculate the closing speed from the estimated distance and the vertical speed from the altitude. Implausible distances (jumps) are ignored.

- Time to CPA: `tau_h = distance / closing speed`. The distance at the CPA is unknown, so it is not checked.
- The times and altitude differences are the same as in the table above.
- RA if the aircraft is within 0.1 NM and 300 ft, even if it does not come closer.
- No collision if it is more than 5000 ft (`MODE_S_OUTLIER_ALT_THRESHOLD`) or 10 NM (`MODE_S_OUTLIER_DIST_THRESHOLD`) away, the estimation is not reliable then.

### 7. Incomplete Data
- **No valid speed for 29 seconds** (e.g. older transponders that only send position and altitude): the closest approach cannot be calculated. The simple detection is used: TA if the aircraft is within half of the radar range and the altitude limit, but at most 1000 ft (`FALLBACK_ALT_LIMIT`), otherwise no collision. For shorter gaps, the last valid speed, track and vertical speed are used.
- **Altitude unknown or older than 29 seconds**: unclear, no warning. Stratux sends altitude 0 until an altitude is received, so an aircraft at exactly 0 ft pressure altitude is also unclear.
- **Mode-S aircraft with unknown distance** (estimated distance 0): unclear, no warning.
- **Own GPS not active or own ground speed 0**: aircraft with a position are unclear, no warning.

### 8. Visualization
The colors depend on the display:

| Priority | Color displays (OLED 1.5", ST7789) | Epaper displays |
|----------|------------------------------------|-----------------|
| **RA (1)** | Red, enlarged symbol | Filled, largest symbol |
| **TA (2)** | Yellow | Filled |
| **Potential collision (3)** | Black (light mode) or white (dark mode) | Not filled, thicker outline |
| **No collision (4)** | Light green | Not filled, thin outline |
| **Unclear (0)** | White (light mode) or gray (dark mode) | Not filled, medium outline |

Mode-S aircraft are displayed as circles. The line of the circle is thickest for RA and thinner for TA.

### 9. Sound
- **RA**: "Alarm: traffic ...", spoken up to 3 times, every 10 seconds, with priority over other messages
- **TA**: "traffic ...", spoken up to 3 times, every 30 seconds
- **Clear of conflict**: spoken when the last RA or TA is over. It is not spoken if the state only became unclear, e.g. because data was lost.
- Potential collisions are not spoken.

## Integration

The `tcas_to_prio` function converts text states to numeric priorities for visual representation. This provides basic collision avoidance suitable for general aviation.

## Limitations

- Assumes straight-line motion (no maneuver prediction)
- Dependent on GPS accuracy
- Simplified flight path model
- Not a replacement for professional TCAS
