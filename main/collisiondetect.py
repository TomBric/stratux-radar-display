#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PYTHON_ARGCOMPLETE_OK
#
# BSD 3-Clause License
# Copyright (c) 2026, Thomas Breitbach
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
# 1. Redistributions of source code must retain the above copyright notice,
#    this list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright notice,
#   this list of conditions and the following disclaimer in the documentation
#   and/or other materials provided with the distribution.
#
# 3. Neither the name of the copyright holder nor the names of its
#    contributors may be used to endorse or promote products derived from
#    this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE

import math
from globals import rlog, AIRCRAFT_DEBUG
import time


# Threshold to calculate potential collision, warning level low, INFO
COLLISION_THRESHOLD = 180 # in seconds
COLLISION_DIST_THRESHOLD = 1.5
COLLISION_ALT_THRESHOLD = 2000   # aircraft more alt diff than this will not be taken into consideration
COLLISION_DIST_CURRENT_THRESHOLD = 0.3  # 0.3 nm  (500 meters) as threshold for minimum separation on current position without projection
COLLISION_ALT_CURRENT_THRESHOLD = 200  # 200 ft as threshold for minimum separation on current position without projection
# TA thresholds, warning level ADVISORY
TA_THRESHOLD = 30  # TA at 30 seconds
TA_DIST_THRESHOLD = 0.3  # 0.3 mile as threshold for minimum separation on current course
TA_ALT_THRESHOLD = 500  # 1000 ft threshold for minimal vertical separation currently
TA_DIST_CURRENT_THRESHOLD = 0.1  # 0.1 nm (180 meters) as threshold for minimum separation on current position without projection
TA_ALT_CURRENT_THRESHOLD = 100  # 100 ft as threshold for minimum separation on current position without projection
# RA_THRESHOLDS, warning level ALARM
RA_THRESHOLD = 20  # RA at 20 seconds
RA_ALT_THRESHOLD = 300 # 300 ft threshold for minimal vertical currently
RA_DIST_THRESHOLD = 0.1 # 0.1 nm (180 meters)as threshold for minimum  separation on current course
RA_DIST_CURRENT_THRESHOLD = 0.1 # 0.1 nm (180 meters) as threshold for minimum separation on current position without projection
RA_ALT_CURRENT_THRESHOLD = 50  # 100 ft as threshold for minimum separation on current position without projection
# security factors margin
FACTOR_MARGIN = 1.2
MODE_S_OUTLIER_ALT_THRESHOLD = 5000  # ft alt difference to be considered an outlier, mode-s tau is not reliable
MODE_S_OUTLIER_DIST_THRESHOLD = 10.0 # nm distance to be considered an outlier, mode-s tau is not reliable

# helper functions to transform info into cartesian coordinates
def latlon_to_xy_nm(lat_deg, lon_deg, lat_ref_deg, lon_ref_deg):   # calc lat/lon into cartesian coordinates
    dlat = math.radians(lat_deg - lat_ref_deg)
    dlon = math.radians(lon_deg - lon_ref_deg)
    lat_ref_rad = math.radians(lat_ref_deg)
    nm_per_rad = 60.0 * 180.0 / math.pi # 1 rad lat ~ 60 * 180/pi NM
    y = float(dlat * nm_per_rad)
    x = float(dlon * nm_per_rad * math.cos(lat_ref_rad))
    return x, y


def track_gs_to_vxy(track_deg, gs_kt):   # calc cartesian movements based on track and speed
    tr = math.radians(track_deg)
    vx = gs_kt * math.sin(tr)
    vy = gs_kt * math.cos(tr)
    return vx, vy


def vertical_tau(alt_ft_own, vs_fpm_own, alt_ft_intr, vs_fpm_intr):
    # Calculate vertical tau (time to vertical intercept) between own and intruder.
    # Returns tau_vert_sec (float, inf if not converging).
    z_rel = alt_ft_intr - alt_ft_own
    v_rel_z = vs_fpm_intr - vs_fpm_own

    tau_vert_sec = float('inf')
    if abs(v_rel_z) > 1e-3:
        # dot_z < 0 means they are converging vertically
        # dot_z = z_rel * v_rel_z. If opposite signs, they converge.
        if (z_rel > 0 > v_rel_z) or (z_rel < 0 < v_rel_z):
            tau_v_min = - z_rel / v_rel_z
            if tau_v_min > 0.0:
                tau_vert_sec = tau_v_min * 60.0
    return tau_vert_sec


def tcas_tau(own, intr): # own / intr: dict mit lat, lon, alt_ft, gs_kt, track_deg, vs_fpm
    # find a reference point in the middle
    lat_ref = float((own["lat"] + intr["lat"]) / 2.0)
    lon_ref = float((own["lon"] + intr["lon"]) / 2.0)
    rlog.log(AIRCRAFT_DEBUG, f"Reference position: lat = {float(lat_ref):.3f} lon = {float(lon_ref):.3f}")
    # calc cartesian coordinates, x means movement North/South, y means movement West/East
    xA, yA = latlon_to_xy_nm(own["lat"], own["lon"], lat_ref, lon_ref)
    xB, yB = latlon_to_xy_nm(intr["lat"], intr["lon"], lat_ref, lon_ref)
    rlog.log(AIRCRAFT_DEBUG, f"Cartesian positions: own ({xA:.1f}/{yA:.1f}), traffic ({xB:.1f}/{yB:.1f})")
    # movement vectors horizontally
    vAx, vAy = track_gs_to_vxy(own["track_deg"], own["gs_kt"])
    vBx, vBy = track_gs_to_vxy(intr["track_deg"], intr["gs_kt"])
    rlog.log(AIRCRAFT_DEBUG, f"Horizontal movement vectors: own ({float(vAx):.1f}/{float(vAy):.1f}), traffic ({float(vBx):.1f}/{float(vBy):.1f})")
    # relative horizontal
    rx = xB - xA
    ry = yB - yA
    vx = vBx - vAx
    vy = vBy - vAy
    rlog.log(AIRCRAFT_DEBUG, f"Distance horizontal: ({float(rx):.1f}/{float(ry):.1f}), Velocity ({float(vx):.1f}/{float(vy):.1f})")
    v2 = vx*vx + vy*vy

    # horizontal tau and proximity
    tau_hor_sec = float('inf')
    d_cpa_nm = float('inf')
    if v2 > 1e-6:   # do not divide by zero
        dot = rx*vx + ry*vy    # dot < 0 means both targets come closer together
        tau_h = -dot / v2  # in Stunden
        if tau_h > 0.0:
            tau_hor_sec = tau_h * 3600.0
            # Distance at CPA
            r_cpa_x = rx + vx * tau_h
            r_cpa_y = ry + vy * tau_h
            d_cpa_nm = math.hypot(r_cpa_x, r_cpa_y)
    # vertical tau
    tau_vert_sec = vertical_tau(own["alt_ft"], own["vs_fpm"], intr["alt_ft"], intr["vs_fpm"])
    return tau_hor_sec, d_cpa_nm, tau_vert_sec


def assess_threat(tau_h, d_cpa, tau_v, h_diff, gps_distance_nm):
    # threat classification for aircraft with position and velocity
    # Horizontal threats
    h_ra = (0 < tau_h <= RA_THRESHOLD and d_cpa <= RA_DIST_THRESHOLD) or (gps_distance_nm <= RA_DIST_CURRENT_THRESHOLD)
    h_ta = (0 < tau_h <= TA_THRESHOLD and d_cpa <= TA_DIST_THRESHOLD) or (gps_distance_nm <= TA_DIST_CURRENT_THRESHOLD)
    h_coll = (0 < tau_h <= COLLISION_THRESHOLD and d_cpa <= COLLISION_DIST_THRESHOLD) or (gps_distance_nm <= COLLISION_DIST_CURRENT_THRESHOLD)

    # Vertical threats
    v_ra = ((abs(h_diff) <= RA_ALT_THRESHOLD or (0 < tau_v <= RA_THRESHOLD * FACTOR_MARGIN))
            or (h_diff <= RA_ALT_CURRENT_THRESHOLD))
    v_ta = ((abs(h_diff) <= TA_ALT_THRESHOLD or (0 < tau_v <= TA_THRESHOLD * FACTOR_MARGIN))
            or (h_diff <= TA_ALT_CURRENT_THRESHOLD))
    v_coll = ((abs(h_diff) <= COLLISION_ALT_THRESHOLD or (0 < tau_v <= COLLISION_THRESHOLD * FACTOR_MARGIN))
              or (h_diff <= COLLISION_ALT_CURRENT_THRESHOLD))

    # RA if aircraft is within RA thresholds regardless of tau values
    if h_ra and v_ra:
        return 'RA'
    if h_ta and v_ta:
        return 'TA'
    if h_coll and v_coll:
        return 'potential_collision'
    return 'no_collision'

def assess_threat_modes(tau_h, tau_v, h_diff, dist):
    # threat classification for aircraft with modes signal only (distance estimated and vertical velocity)
    # Horizontal threats
    if abs(h_diff) > MODE_S_OUTLIER_ALT_THRESHOLD or dist > MODE_S_OUTLIER_DIST_THRESHOLD:
        rlog.log(AIRCRAFT_DEBUG, f"Mode-S: Outside outlier thresholds = {float(h_diff):.1f} ft dist = {float(dist):.1f} nm")
        return 'no_collision'

    h_ra = (0 < tau_h <= RA_THRESHOLD)
    h_ta = (0 < tau_h <= TA_THRESHOLD)
    h_coll = (0 < tau_h <= COLLISION_THRESHOLD)
    # Classify very close aircraft as RA even if tau doesn't indicate closing
    h_ra_proximity = (dist <= RA_DIST_THRESHOLD)

    # Vertical threats
    v_ra = (abs(h_diff) <= RA_ALT_THRESHOLD or (0 < tau_v <= RA_THRESHOLD * FACTOR_MARGIN))
    v_ta = (abs(h_diff) <= TA_ALT_THRESHOLD or (0 < tau_v <= TA_THRESHOLD * FACTOR_MARGIN))
    v_coll = (abs(h_diff) <= COLLISION_ALT_THRESHOLD or (0 < tau_v <= COLLISION_THRESHOLD * FACTOR_MARGIN))
    # Classify very close aircraft as RA even if tau doesn't indicate closing
    v_ra_proximity = (abs(h_diff) <= RA_ALT_THRESHOLD)

    # RA if aircraft is within RA thresholds regardless of tau values
    if h_ra_proximity and v_ra_proximity:
        return 'RA'
    if h_ra and v_ra:
        return 'RA'
    if h_ta and v_ta:
        return 'TA'
    if h_coll and v_coll:
        return 'potential_collision'
    return 'no_collision'


def calc_tcas_state(traffic, situation, gps_distance):
    # Returns a collision classification for the traffic
    # returns a string either: 'unclear', 'RA', 'TA', 'potential_collision', 'no_collision'

    # first check if all data is available otherwise return unclear
    if not situation['gps_active'] or situation['gps_speed'] <= 0:
        rlog.log(AIRCRAFT_DEBUG, "No own gps signal: aircraft classified as 'unclear'")
        return 'unclear'
    missing = [key for key in ['own_altitude', 'vertical_speed'] if key not in situation]
    if missing:
        rlog.log(AIRCRAFT_DEBUG, f"Missing situation information {missing}: aircraft classified as 'unclear'")
        return 'unclear'
    missing = [key for key in ['Alt', 'Lat', 'Lng', 'Track', 'Speed', 'Vvel'] if key not in traffic]
    if missing:
        rlog.log(AIRCRAFT_DEBUG, f"Missing aircraft information {missing}: aircraft classified as 'unclear'")
        rlog.log(AIRCRAFT_DEBUG, f"Traffic was: {traffic}")
        return 'unclear'

    # Extract traffic and own data and bring them into unified dict
    own = {
        'lat': situation['latitude'],
        'lon': situation['longitude'],
        'alt_ft': situation['own_altitude'],
        'track_deg': situation['course'],
        'gs_kt': situation['gps_speed'],
        'vs_fpm': own_climb_rate(situation)
    }
    traffic = {
        'lat': traffic['Lat'],
        'lon': traffic['Lng'],
        'alt_ft': traffic['Alt'],
        'track_deg': traffic['Track'],
        'gs_kt': traffic['Speed'],
        'vs_fpm': traffic['Vvel']
    }
    h_diff_ft = abs(own['alt_ft'] - traffic['alt_ft'])
    tau_hor_sec, d_cpa_nm, tau_vert_sec = tcas_tau(own, traffic)

    rlog.log(AIRCRAFT_DEBUG, f"tau_h {float(tau_hor_sec):.1f}s, d_cpa {float(d_cpa_nm):.2f}nm, "
                             f"tau_v {float(tau_vert_sec):.1f}s, h_diff {float(h_diff_ft):.0f}ft gps_distance {float(gps_distance):.2f}nm")

    return assess_threat(tau_hor_sec, d_cpa_nm, tau_vert_sec, h_diff_ft, gps_distance)


def tcas_to_prio(tcas_state):
    # Mapping dictionary for efficient lookup
    state_to_prio = {
        'RA': 1,
        'TA': 2,
        'potential_collision': 3,
        'no_collision': 4,
        'unclear': 0
    }
    return state_to_prio.get(tcas_state, 0)  # default to 0 for unknown states


# mode-s only targets, distance estimation and tau calculation
# horizontal distance estimation uses a time based kalman filter. Additionally it is "gated" to ignore outliers


class KalmanFilter1D:
    # Kalman filter for one measured value and its rate of change (constant velocity model).
    # These are the usual matrix equations written out for F = [[1, dt], [0, 1]], H = [1, 0] and the covariance matrix
    # P = [[p00, p01], [p01, p11]], so numpy and a filter library are not necessary.
    def __init__(self, value, p, r):
        self.value = value
        self.rate = 0.0     # change of value per second
        self.p00 = p
        self.p01 = 0.0
        self.p11 = p
        self.r = r          # measurement noise (variance)

    def expected(self, dt):    # expected value after dt seconds, does not change the filter
        return self.value + self.rate * dt

    def step(self, measurement, dt, q):    # predict dt seconds with process noise q, then update with the measurement
        dt2 = dt * dt
        # predict
        value = self.expected(dt)
        p11 = self.p11 + q * dt2
        p01 = self.p01 + dt * self.p11 + q * dt2 * dt / 2
        p00 = self.p00 + dt * (2 * self.p01 + dt * self.p11) + q * dt2 * dt2 / 4
        # update
        s = p00 + self.r
        k_value = p00 / s
        k_rate = p01 / s
        residual = measurement - value
        self.value = value + k_value * residual
        self.rate += k_rate * residual
        self.p00 = k_value * self.r
        self.p01 = k_rate * self.r
        self.p11 = p11 - k_rate * p01


FILTER_MAX_GAP = 60.0    # seconds, start again if there was no measurement for a longer time
MIN_ALT_INTERVAL = 0.1   # seconds, altitudes with nearly the same timestamp are the same measurement


def setup_distance_filter(initial_dist):   # all values in nm, high initial noise for quick adaption
    return KalmanFilter1D(initial_dist, p=10.0, r=1.0)


def setup_vertical_filter(initial_alt):    # all values in ft
    return KalmanFilter1D(initial_alt, p=100.0, r=50.0)


def update_vertical_filter(ac):
    # last_alt_timestamp is the time of the altitude measurement. It is calculated from the age in each message, so it
    # differs by some milliseconds, even if there was no new altitude
    alt_time = ac['last_alt_timestamp']
    dt = alt_time - ac.get('last_used_alt_time', alt_time)
    if 'kf_v' not in ac or not -1.0 < dt < FILTER_MAX_GAP:    # first altitude, long gap or system time was changed
        ac['kf_v'] = setup_vertical_filter(ac['alt'])
        ac['last_used_alt_time'] = alt_time
    elif dt >= MIN_ALT_INTERVAL:
        rlog.log(AIRCRAFT_DEBUG, f"Mode-S: dt vertical {dt}")
        ac['kf_v'].step(ac['alt'], dt, q=10.0)
        ac['last_used_alt_time'] = alt_time
    return ac['kf_v'].rate * 60.0    # ft/s -> fpm


def update_distance_filter(ac):
    # The filter needs the time since its own last step. Do not use last_contact_timestamp here: it is already set to the
    # current message by the caller, so the difference to now would only be the age of the message.
    now = time.monotonic()    # not affected by setting the system time from GPS
    measured = ac['gps_distance']
    dt = max(0.001, now - ac.get('kf_time', now))  # do not get dt = 0
    if 'kf' not in ac or dt > FILTER_MAX_GAP:
        ac['kf'] = setup_distance_filter(measured)
        ac['kf_time'] = now
        ac['kf_q'] = 1.0
        ac['outlier_count'] = 0
        return measured, 0.0
    kf = ac['kf']
    rlog.log(AIRCRAFT_DEBUG, f"dt horizontal {dt}")

    # Gating for SDR bursts: is the measurement realistic? Assumption: aircraft max 600kts = 0.16 NM/s
    expected = kf.expected(dt)
    residual = abs(measured - expected)
    max_possible_change = 0.2 * dt + 0.5  # 0.5 NM buffer
    if residual >= max_possible_change:
        rlog.log(AIRCRAFT_DEBUG, f"Residual change to high, ignoring. Residual {residual:.2f}NM max_change {max_possible_change:.2f}NM")
        # value is not realistic, but count it
        ac['outlier_count'] += 1
        if ac['outlier_count'] > 10:   # more than 10 outliers, reset filter
            rlog.log(AIRCRAFT_DEBUG, f"Mode-S: Resetting filter after {ac['outlier_count']} outliers")
            del ac['kf']
            return update_distance_filter(ac)
        # The filter and its time are not changed, so the next step covers the complete time since the last valid value
        return max(0.0, expected), kf.rate

    # value is plausible
    kf.step(measured, dt, ac['kf_q'])
    ac['kf_time'] = now
    ac['outlier_count'] = 0

    # Check for potential sign change in velocity: if the measurement suggests a different direction than the current
    # estimate, increase the process noise of the next step
    innovation = measured - kf.value
    if (kf.rate < -0.1 and innovation > 0.2) or (kf.rate > 0.1 and innovation < -0.2):
        ac['kf_q'] = 5.0  # boost adaptation for sign change
        rlog.log(AIRCRAFT_DEBUG, "Mode-S: Velocity sign change detected, boosting process noise")
    else:
        ac['kf_q'] = 1.0
    rlog.log(AIRCRAFT_DEBUG, f"Mode-S: horizontal kalman filter: dist {kf.value} hor-velocity {kf.rate}")
    return kf.value, kf.rate


def update_traffic_adaptive(ac):
    # used for mode-s only targets, returns distance (nm), velocity (nm/s), vertical velocity (fpm)
    # by using kalman filters for distance and altitude
    dist, velocity = update_distance_filter(ac)
    return dist, velocity, update_vertical_filter(ac)


class ClimbRate:
    # Own climb rate, derived from the altitude. Used if there is no sensor that measures the vertical speed.
    INTERVAL = 1.0    # seconds between the used altitudes, GPS altitudes are not updated faster
    MAX_CHANGE = 200  # ft per second, more is a jump, e.g. another source of the altitude

    def __init__(self):
        self.kf = None
        self.last_time = 0.0

    def reset(self):
        self.kf = None

    def update(self, altitude, now):    # now in seconds, returns climb rate in fpm
        dt = now - self.last_time
        if self.kf is None or dt > FILTER_MAX_GAP or \
                abs(altitude - self.kf.expected(dt)) > self.MAX_CHANGE * max(dt, self.INTERVAL):
            self.kf = KalmanFilter1D(altitude, p=100.0, r=100.0)
            self.last_time = now
        elif dt >= self.INTERVAL:
            self.kf.step(altitude, dt, q=1.0)
            self.last_time = now
        return self.kf.rate * 60.0


def own_climb_rate(situation):   # fpm, 'climb_rate' is also available without a baro sensor
    return situation.get('climb_rate', situation['vertical_speed'])


def calc_modes_tcas_state(ac, situation):
    if 'own_altitude' not in situation or 'alt' not in ac or 'gps_distance' not in ac:
        return 'unclear'
    if ac['alt'] == 0 or ac['gps_distance'] == 0:
        return 'unclear'

    try:
        dist, v_close, v_fpm = update_traffic_adaptive(ac)
        rlog.log(AIRCRAFT_DEBUG, "Mode-S: result of kalman filters: ")
        rlog.log(AIRCRAFT_DEBUG, f"  dist {dist} ")
        rlog.log(AIRCRAFT_DEBUG, f"  h_vel {v_close} ")
        rlog.log(AIRCRAFT_DEBUG, f"  v_fpm {v_fpm}")
    except Exception as e:
        rlog.log(AIRCRAFT_DEBUG, f"Mode-S filter error: {e}")
        return 'unclear'

    tau_h = -dist / v_close if v_close < -1e-6 else float('inf')
    tau_v = vertical_tau(situation['own_altitude'], own_climb_rate(situation), ac['alt'], v_fpm)
    h_diff = ac['hdiff'] * 100.0
    rlog.log(AIRCRAFT_DEBUG, f"MODES: dist {float(dist):.2f}nm, v_close {float(v_close):.2f}nm/s, tau_h {float(tau_h):.1f}s, tau_v {float(tau_v):.1f}s, vspeed {float(v_fpm):.0f}fpm, h_diff {float(h_diff):.0f}ft")
    return assess_threat_modes(tau_h, tau_v, h_diff, dist)
