#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PYTHON_ARGCOMPLETE_OK
#
# BSD 3-Clause License
# Copyright (c) 2022-2024, Thomas Breitbach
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
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

# To use Ultrasonic sensor, which is connected via UART add the following lines to /boot/config.txt
# enable_uart=1
# dtoverlay=miniuart-bt

# start and landing statistics are stored in stratux-radar.stat
# This file has json coded statistics for every flight, one line per flight, see this example
# {"start_time": "2023-01-15 12:57:21.873912+00:00", "start_altitude": 879.8726, "takeoff_distance": 0.0, "landing_time": "2023-01-15 12:57:22.106499+00:00", "landing_altitude": 879.8606, "landing_distance": 0.0}
# {"start_time": "2023-01-15 12:57:28.223856+00:00","start_altitude": 880.92865,"takeoff_distance": 0.0,"landing_time": "2023-01-15 12:57:28.444494+00:00","landing_altitude": 880.77216,"landing_distance": 0.0 }

import time
from datetime import datetime, timezone, timedelta
import asyncio
import json
import math
import serial
import simulation
import radarbluez
from button_input import get_button_event, is_middle, is_left_long, is_right_short, is_right_long
import radarbuttons
import radarmodes
import binascii
from typing import Any
from globals import rlog, Globals, Modes
import os      # for deleting statistics file

FEET_TO_MM = 304.8
MM_TO_FEET = 1 / FEET_TO_MM     # one foot in mm

# constants
MEASUREMENTS_PER_SECOND = 10     # number of distance ranging meaurements per second
# A22 usonic sensor allows approx. 10 per second
# TFMini-Plus sensor allows 100 per second
UART_WAIT_TIME = 100   # wait time if no data is coming from the sensor
UART_BREAK_TIME = 1000   # time to break waiting

# GPS-Measurement of start-distance
DISTANCE_START_DETECTED = 30 * 10  # in mm where measurement assumes that plane is in the air
DISTANCE_LANDING_DETECTED = 15 * 10  # in mm where measurement assumes to be landed
OBSTACLE_HEIGHT = 50  # in feet, height value to calculate as obstacle clearance, 15 meters
STOP_SPEED = 5  # in kts, speed when before runup or after landing a stop is assumed

# start distance with groundsensor
STATS_PER_SECOND = 5  # how many statistics are written per second
STATS_FOR_SITUATION_CHANGE = 3  # no of values in a row before a situation is changed (landing/flying)
STATS_TOTAL_TIME = 120  # time in seconds how long statistic window is
INVALID_GDISTANCE = -9999   # indicates no valid grounddistance
INVALID_GPS_DISTANCE = -9999 # indicates no valid gps-distance

MIN_GPS_V_ACCURACY = 150   # minimum horizontal accuracy of gps, if not met, no speech warnings are spoken

GEAR_DOWN_WARNING = '<pitch level="110"> Gear down! </pitch>'    # warning to be spoken, when gear_
GEAR_NOT_DOWN_GO_AROUND = '<pitch level="130"> Go around! Gear not down! </pitch>'


# globals
ground_distance_active = False    # True if started with option -gd and sensor is found and activated
                                  # or started with -gd and -sim for simulation mode
indicate_distance = False  # True if indication for sound ground indication is active (option -gb)
countdown_screen = False  # True if countdown screen is to be shown (option -cd)
gear_indication = False  # True if gear indication is active (option -gi) and GPIO could be activated
distance_sensor: Any = None
zero_distance: float = 0.0  # distance of sensor when aircraft is on ground
fallback_zero_distance_mm: float | None = None  # fallback distance in mm provided via -fb <cm>
fixed_zero_distance_mm: float | None = None  # fixed distance in mm provided via -fd <cm>
value_debug_level = 0  # set during init
simulation_mode = False  # set during init
# statistics for calculating values
statistics = []  # values for calculating everything
stats_max_values = STATS_PER_SECOND * STATS_TOTAL_TIME
stats_next_store = 0
global_situation = {}
fly_status = 0  # status for evaluating statistics 0 = run up  1 = start_detected 2 = 15 m detected
# 3 = landing detected  4 = stop detected
runup_situation = {}  # situation values, for accelleration on runway started
start_situation = {}  # situation values when wheels leave the ground
obstacle_up_clear = {}  # situation values when obstacle clearance was reached when taking off
obstacle_down_clear = {}  # situation values when obstacle clearance was last reacheds when landing
landing_situation = {}  # situation when wheels touch the ground
stop_situation = {}  # siuation values when the aircraft is stopped on the runway

stats_before_airborne = 0
stats_before_landing = 0
stats_before_stop = 0
stats_before_obstacle_clear = 0
saved_statistics = ""    # filename for statistics, set in init

gps_warnings = (1000, 500)    # speech warnings in feet, when calculated with gps
gps_upper = [False] * len(gps_warnings)  # is true, if height + hysteresis was met
sensor_warnings = (50, 40, 30, 20, 15, 10, 5, 4, 3, 2, 1)   # speech warnings in feet, when calculated with groundsensor
sensor_upper = [False] * len(sensor_warnings) # is true, if height + hysteresis was met

gear_gps_warnings = (1000, 500, 400, 300, 200, 100)  # speech warnings if gear is not down, calculated with gps
gear_gps_upper = [False] * len(gear_gps_warnings)  # is true, if height + hysteresis was met
gear_sensor_warnings= (10, 5)   # speech warnings if gear is not down based on sensor
gear_sensor_upper = [False] * len(gear_sensor_warnings)  # is true, if height + hysteresis was met

hysteresis = 1.3    # hysteresis 10% for speech warnings,
# this means a ground warning is only repeated if more than 10% more of height was reached in between

INVALID_DEST_ELEVATION = 9999.0
MIN_ELEVATION = -999.0
dest_elevation = INVALID_DEST_ELEVATION
# elevation for destination airport for height warnings, set to maximum if not set

# sound variable for prepared pygame sounds
gps_warnings_sounds = []
sensor_warnings_sounds = []
gear_not_down_warning_sound = None
go_around_warning_sound = None

# variables for countdown switchback
TRIGGER_COUNTDOWN_SWITCHBACK = 0.5   # seconds with invalid readings (above sensor range) to switch back from countdown
countdown_switch_delta = timedelta(seconds=TRIGGER_COUNTDOWN_SWITCHBACK)
trigger_timestamp: datetime | None = None
switch_back_from_distance = Modes.NO_CHANGE


def set_dest_elevation(dest_increment):
    global dest_elevation
    if dest_elevation == INVALID_DEST_ELEVATION:
        if global_situation['gps_active']:
            dest_elevation = math.ceil (global_situation['gps_altitude'] / 10) * 10   # round up to 10
        else:
            dest_elevation = dest_increment   # start with the first values, 100 or 10
    else:
        dest_elevation = dest_elevation + dest_increment
        if dest_elevation >= INVALID_DEST_ELEVATION or dest_elevation <= MIN_ELEVATION:
            # set to invalid if too high or too low
            dest_elevation = INVALID_DEST_ELEVATION
    rlog.debug('Grounddistance: Destination Altitude set to {0:5.0f}'.format(dest_elevation))


class LidarSensor:   # Implementation for TFMini-Plus Lidar or TF02 Pro Lidar Sensor
    lidar_bytes = 9
    distance_max = 20000    # in mm = 20 meters
                            # TFMini Plus, sensor is able to detect till 12 meters but reliable only to 4 m in bad conditions
                            # TF02 Pro Lidar, sensor is able to detect till 40 meters but reliable only to 12 m in bad conditions
    distance_min = 100     # in mm, 10 cm min
    ser = None
    distance = 0
    strength = 0
    celsius = 0

    def init(self):
        # Check /dev/ttyAMA5 first, then /dev/ttyAMA0
        devices = ["/dev/ttyAMA5", "/dev/ttyAMA0"]
        
        for device in devices:
            try:
                # if we can open it, use this device
                self.ser = serial.Serial(device, 115200)     # Lidar module has 115200 baud
                self.ser.flushInput()
                if not self.ser.isOpen():
                    return False
                rlog.debug(f"LidarSensor: Using {device} for communication")
                return True
            except (OSError, serial.SerialException):
                # device not available, try next one
                continue
        
        rlog.debug(f"LidarSensor: No available AMA interface found (tried {', '.join(devices)})")
        return False

    def last_distance(self):
        return self.distance

    def calc_distance(self):
        if  self.ser.inWaiting() < self.lidar_bytes:
            if not simulation_mode:
                rlog.debug("Error, no data received from Lidar sensor")
            return
        result = self.ser.read(self.ser.inWaiting())
        rlog.log(value_debug_level, f"Lidar sensor - Bytes received: {len(result)} : {binascii.hexlify(result)} ")
        if len(result) >= self.lidar_bytes:
            index = len(result) - self.lidar_bytes
            while True:   # find last 0x59 0x59
                 if result[index] == 0x59 and result[index + 1] == 0x59:
                     break
                 else:
                     if index > 0:
                         index = index - 1
                     else:
                         rlog.debug("Lidar-Sensor: Frame Header not found")
                         return
            # here we found two 0x59, now check checksum
            checksum = 0x00
            for i in range(self.lidar_bytes - 1):
                checksum += result[index + i]
            if (checksum & 0xFF) == result[index + 8]:  # checksum check
                # now calculate distance and strength
                self.distance = 10 * (result[index + 2] + result[index + 3] * 256)   # raw distance in mm
                # real distance is this value minus the blind spot of the sensor, which is 10 cm for TFMini-Plus and TF02 Pro Lidar
                self.distance = self.distance - self.distance_min   #   to get the real distance, subtract the blind spot of the sensor
                if self.distance > self.distance_max or self.distance < 0:
                    self.distance = 0
                self.strength = result[index + 4] + result[index + 3] * 256
                self.celsius = result[index + 6] + result[index + 7] * 256
                #  Convert temp code to degrees Celsius.
                self.celsius =  self.celsius / 8 - 256
                rlog.log(value_debug_level, f"Lidar-Sensor: Distance {self.distance} Strength {self.strength} Celsius {self.celsius}")
            else:
                 rlog.debug("Lidar-Sensor: Invalid checksum")
        else:
              rlog.debug(f"Lidar-Sensor: Error less bytes read than expected ({len(result)} of {self.lidar_bytes})")

    def close(self):
        if self.ser is not None:
            self.ser.close()
            rlog.debug("Lidar-Sensor: Serial port closed")


def reset_values():
    global runup_situation
    global start_situation
    global obstacle_up_clear
    global obstacle_down_clear
    global landing_situation
    global stop_situation
    global zero_distance
    global fly_status

    runup_situation = {}
    start_situation = {}
    obstacle_up_clear = {}
    obstacle_down_clear = {}
    landing_situation = {}
    stop_situation = {}
    fly_status = 0

    if ground_distance_active:
        if fixed_zero_distance_mm is not None:
            zero_distance = fixed_zero_distance_mm
            rlog.debug('Ground Zero Distance remains fixed at: {0:5.2f} cm'.format(zero_distance / 10))
        elif simulation_mode:
            zero_distance = 0.0
            rlog.debug('Simulation Mode: Ground Zero Distance reset to: {0:5.2f} cm'.format(zero_distance / 10))
        else:
            sensor = distance_sensor
            if sensor is None:
                rlog.debug('Grounddistance: Sensor not initialized, cannot reset zero distance')
                return
            new_zero_distance = sensor.last_distance()   # take last value, don't wait (no async function)
            if new_zero_distance > 0:
                zero_distance = float(new_zero_distance)
                rlog.debug('Ground Zero Distance reset to: {0:5.2f} cm'.format(zero_distance / 10))
            elif fallback_zero_distance_mm is not None:
                zero_distance = fallback_zero_distance_mm
                rlog.debug('Ground Zero Distance reset fallback from -fb: {0:5.2f} cm'.format(zero_distance / 10))
            else:
                rlog.debug('Error resetting gound zero distance')


def init(activate, stat_file, debug_level, distance_indication, countdown, gear_ind, situation, sim_mode,
         fallback_distance_cm: float | None = None, fixed_distance_cm: float | None = None):
    global ground_distance_active
    global indicate_distance
    global countdown_screen
    global distance_sensor
    global value_debug_level
    global global_situation
    global zero_distance
    global simulation_mode
    global saved_statistics
    global gear_indication
    global fallback_zero_distance_mm
    global fixed_zero_distance_mm

    # ground_distance_active: sensor is activated with -gd and is running
    # simulation_mode: simulation mode is activated with -sim
    # ground_distance_active + simulation_mode: ground_distance activated by -gd, but values are simulated
    # indicate_distance:  sound output (either in simulation mode or real)
    # countdown_screen:  countdown screen automatically activated (either in simulation mode or real)

    simulation_mode = sim_mode
    value_debug_level = debug_level
    saved_statistics = stat_file
    global_situation = situation  # to be able to read and store situation info
    if fallback_distance_cm is not None and fallback_distance_cm >= 0.0:
        fallback_zero_distance_mm = float(fallback_distance_cm) * 10.0
    else:
        fallback_zero_distance_mm = None
    fixed_zero_distance_mm = float(fixed_distance_cm) * 10.0 if fixed_distance_cm is not None else None
    if fixed_zero_distance_mm is not None:
        zero_distance = fixed_zero_distance_mm

    if gear_ind:
        gear_indication = radarbuttons.init_gear_indicator()
        # set to false if gpio could not be initialized
    if countdown:
        countdown_screen = True
        rlog.debug("Ground Distance Measurement: countdown screen activated")
    if distance_indication:
        indicate_distance = True
        rlog.debug("Ground Distance Measurement: indication distance activated")
        prepare_sounds()
    if simulation_mode:
        rlog.debug("Ground Distance Measurement - Simulation Mode, no sensor activated")
        ground_distance_active = True
        return True
    if not activate:
        rlog.debug("Ground Distance Measurement - not activated.")
        ground_distance_active = False
        return False
    try:
        distance_sensor = LidarSensor()
        if not distance_sensor.init():
            rlog.debug("Ground Distance Measurement - Error init sensor, serial not found")
            ground_distance_active = False
            return False
    except Exception as e:
        ground_distance_active = False
        rlog.debug("Ground Distance Measurement - Sensor not found: " + str(e))
        return False
    ground_distance_active = True
    rlog.debug("Ground Distance Measurement - Ground sensor active.")
    return True


def _to_serializable(obj: Any) -> Any:    # necessary to store datetime in json
    if isinstance(obj, datetime):
        return {"__type__": "datetime", "value": obj.isoformat()}
    if isinstance(obj, dict):
        return {k: _to_serializable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_serializable(v) for v in obj]
    return obj


def _from_serializable(obj: Any) -> Any: # necessary to load datetime in json
    if isinstance(obj, dict):
        if obj.get("__type__") == "datetime" and "value" in obj:
            return datetime.fromisoformat(obj["value"])
        # regular dict
        return {k: _from_serializable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_from_serializable(v) for v in obj]
    return obj


def delete_stats():
    try:
        if os.path.exists(saved_statistics):
            os.remove(saved_statistics)
            _fsync_directory(saved_statistics)  # make deletion persistent before power may be cut
            rlog.debug("Grounddistance: Statistics deleted")
        else:
            rlog.debug(f"Grounddistance: Statistics file {saved_statistics} does not exist")
    except FileNotFoundError:
        rlog.debug(f"Grounddistance: Statistics file {saved_statistics} not found")
    except (OSError, IOError) as e:
        rlog.debug(f"Grounddistance: Error {e} deleting {saved_statistics}")


def _fsync_directory(path):
    # make a newly created directory entry persistent (needed after file creation on ext4)
    try:
        dir_fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
    except OSError:
        return      # not supported (e.g. Windows), nothing to do
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def write_stats():
    # The system is usually switched off by cutting power, not by a shutdown. So every record is
    # written as one complete line and forced to the sd card with fsync. If the last write was
    # interrupted by a power cut (incomplete line or zero-filled tail), a newline is inserted first,
    # so that the new record starts on its own line and read_stats() can skip the damaged one.
    try:
        ser = _to_serializable(calculate_output_values())
        outstr = json.dumps(ser)
        rlog.debug("Grounddistance: Writing statistics " + outstr)
        data = (outstr + '\n').encode('utf-8')
        new_file = not os.path.exists(saved_statistics)
        with open(saved_statistics, 'ab+') as out:
            if out.tell() > 0:
                out.seek(-1, os.SEEK_END)
                if out.read(1) != b'\n':
                    data = b'\n' + data     # terminate damaged last line
            out.write(data)   # in append mode, writes always go to the end of the file
            out.flush()
            os.fsync(out.fileno())  # ensure data is on the sd card before power may be cut
        if new_file:
            _fsync_directory(saved_statistics)
        rlog.debug(f"Grounddistance: Statistics successfully written to {saved_statistics}")
    except (OSError, IOError, ValueError) as e:
        rlog.debug("Grounddistance: Error " + str(e) + " writing " + saved_statistics)
    except Exception as e:
        # Catch any other unexpected exceptions to prevent silent failures
        rlog.debug(f"Grounddistance: Unexpected error writing statistics: {type(e).__name__}: {str(e)}")


def read_stats(stats_file=None):   # returns a list of all written stats
    if stats_file is None:
        stats_file = saved_statistics
        if stats_file is None:
            return []    # groundsensor not initialized, return empty
    try:
        # errors='replace': bytes damaged by a power cut must not raise UnicodeDecodeError
        with open(stats_file, 'rt', encoding='utf-8', errors='replace') as f:
            # Read and parse each line as a separate JSON object.
            # A line damaged by a power cut is skipped, all other records are kept.
            stats = []
            skipped = 0
            for line_number, line in enumerate(f, 1):
                line = line.strip().strip('\x00')   # power cut can leave zero-filled blocks
                if not line:  # Skip empty lines
                    continue
                try:
                    indict = _from_serializable(json.loads(line))
                except (ValueError, TypeError) as e:   # JSONDecodeError is a ValueError, as is a bad datetime
                    skipped += 1
                    rlog.debug(f"Grounddistance: Skipping damaged statistics line {line_number} "
                               f"in {stats_file}: {str(e)}")
                    continue
                if not isinstance(indict, dict):
                    skipped += 1
                    rlog.debug(f"Grounddistance: Skipping invalid statistics line {line_number} in {stats_file}")
                    continue
                rlog.debug("Grounddistance: Read statistics " + indict.__str__())
                stats.append(indict)
            rlog.debug(f"Grounddistance: Read {len(stats)} statistics records, skipped {skipped} damaged lines")
            return stats
    except FileNotFoundError:
        rlog.debug(f"Grounddistance: Statistics file {stats_file} not found")
        return []
    except (OSError, IOError) as e:
        rlog.debug(f"Grounddistance: Error reading {stats_file}: {str(e)}")
        return []


def prepare_sounds():
    global gps_warnings_sounds
    global sensor_warnings_sounds
    global gear_not_down_warning_sound
    global go_around_warning_sound

    gps_warnings_sounds = radarbluez.prepare_sounds_tuple(gps_warnings)
    sensor_warnings_sounds = radarbluez.prepare_sounds_tuple(sensor_warnings)
    gear_not_down_warning_sound = radarbluez.prepare_sounds_string(GEAR_DOWN_WARNING)
    go_around_warning_sound = radarbluez.prepare_sounds_string(GEAR_NOT_DOWN_GO_AROUND)


def calc_distance_speaker(stat):
    if stat['gps_active'] and stat['gps_v_accuracy'] < MIN_GPS_V_ACCURACY:
        gps_distance = stat['gps_altitude'] - dest_elevation   # both are in ft
    else:
        gps_distance = INVALID_GPS_DISTANCE
    if stat['g_distance_valid']:
        ground_distance = stat['g_distance'] * MM_TO_FEET    # g_distance is in mm, here we need ft
    else:
        ground_distance = 0.0
    if (indicate_distance or countdown_screen) and fly_status == 1:
        for (i, height) in enumerate(gps_warnings):
            if gps_distance != INVALID_GPS_DISTANCE:
                if gps_distance <= height and gps_upper[i]:
                    # distance is reached and was before higher than hysteresis
                    if indicate_distance and len(gps_warnings_sounds) > i:
                        radarbluez.speak_sound(gps_warnings_sounds[i], str(height))
                    gps_upper[i] = False
                if gps_distance >= height * hysteresis:
                    gps_upper[i] = True
        for (i, height) in enumerate(sensor_warnings):
            if stat['g_distance_valid']:
                if ground_distance <= height and sensor_upper[i]:
                    # distance is reached and was before higher than hysteresis
                    if indicate_distance and len(sensor_warnings_sounds) > i:
                        radarbluez.speak_sound(sensor_warnings_sounds[i], str(height))
                    sensor_upper[i] = False
                    if countdown_screen:
                        start_countdown_screen()
                if ground_distance >= height * hysteresis:
                    sensor_upper[i] = True
    if gear_indication and fly_status == 1:
        for (i, height) in enumerate(gear_gps_warnings):
            if gps_distance != INVALID_GPS_DISTANCE:
                if gps_distance <= height and gear_gps_upper[i]:
                    if stat['gear_down'] is False and gear_not_down_warning_sound is not None:
                        radarbluez.speak_sound(gear_not_down_warning_sound, GEAR_DOWN_WARNING)
                    gear_gps_upper[i] = False
                if gps_distance >= height * hysteresis:
                    gear_gps_upper[i] = True
        for (i, height) in enumerate(gear_sensor_warnings):
            if stat['g_distance_valid']:
                if ground_distance <= height and gear_sensor_upper[i]:
                    # distance is reached and was before higher than hysteresis
                    if stat['gear_down'] is False and go_around_warning_sound is not None:
                        radarbluez.speak_sound(go_around_warning_sound, GEAR_NOT_DOWN_GO_AROUND)
                    gear_sensor_upper[i] = False
                if ground_distance >= height * hysteresis:
                    gear_sensor_upper[i] = True


def is_airborne():
    global stats_before_airborne

    if global_situation['g_distance_valid'] and global_situation['g_distance'] >= DISTANCE_START_DETECTED:
        stats_before_airborne += 1
        if stats_before_airborne >= STATS_FOR_SITUATION_CHANGE:
            stats_before_airborne = 0
            return True
    else:
        stats_before_airborne = 0
    return False


def has_landed():
    global stats_before_landing

    if global_situation['g_distance_valid'] and global_situation['g_distance'] <= DISTANCE_LANDING_DETECTED:
        stats_before_landing += 1
        if stats_before_landing >= STATS_FOR_SITUATION_CHANGE:
            stats_before_landing = 0
            return True
    else:
        stats_before_landing = 0
    return False


def has_stopped():
    global stats_before_stop

    if global_situation['gps_speed'] <= STOP_SPEED:
        stats_before_stop += 1
        if stats_before_stop >= STATS_FOR_SITUATION_CHANGE:
            stats_before_stop = 0
            return True
    else:
        stats_before_stop = 0
    return False


def start_countdown_screen():    # starts to show distance countdown
    global switch_back_from_distance

    if Globals.mode != Modes.COUNTDOWN_DISTANCE:
        switch_back_from_distance = Globals.mode
        Globals.mode = Modes.COUNTDOWN_DISTANCE
        rlog.debug(f"Automatic switching from {switch_back_from_distance.name} to COUNTDOWN_DISTANCE")


def stop_countdown_screen():   # end countdown screen
    global switch_back_from_distance
    if Globals.mode == Modes.COUNTDOWN_DISTANCE and switch_back_from_distance is not Modes.NO_CHANGE:  # only when no landing was detected before
        Globals.mode = switch_back_from_distance
        Globals.refresh = True
        rlog.debug(f"Back switching from COUNTDOWN_DISTANCE to {switch_back_from_distance.name}")
        switch_back_from_distance = Modes.NO_CHANGE


def check_countdown_screen():   # check whether countdown screen is to be displayed further
    global trigger_timestamp

    if Globals.mode != Modes.COUNTDOWN_DISTANCE:   # switch already performed
        return
    if fly_status != 1:   # not flying anymore
        trigger_timestamp = None
        stop_countdown_screen()
    elif not global_situation['g_distance_valid']:  # distance above measurement range
        now = datetime.now(timezone.utc)
        if trigger_timestamp is None:
            trigger_timestamp = now
        elif now - trigger_timestamp > countdown_switch_delta:
            trigger_timestamp = None
            rlog.debug("Timedelta to switch back reached. ")
            stop_countdown_screen()
    else:   # g_distance_valid, reset trigger_timestamp
        trigger_timestamp = None
    # situation where grounddistance is valid and distance small is handled via flying status detection


def obstacle_is_clear(current_alt, alt_to_clear):
    global stats_before_obstacle_clear

    if current_alt >= alt_to_clear:
        stats_before_obstacle_clear += 1
        if stats_before_obstacle_clear >= STATS_FOR_SITUATION_CHANGE:
            stats_before_obstacle_clear = 0
            return True
    else:
        stats_before_obstacle_clear = 0
    return False


def radians_rel(angle):
    if angle > 180:
        angle = angle - 360
    if angle <= -180:
        angle = angle + 360
    return angle * math.pi / 180


def calc_gps_distance_meters(fr, to):
    radius_earth = 6371008.8
    avglat = radians_rel((fr['latitude'] + to['latitude']) / 2)
    distlat = radians_rel(to['latitude'] - fr['latitude']) * radius_earth
    distlng = (radians_rel(to['longitude'] - fr['longitude']) * radius_earth) * abs(math.cos(avglat))
    distance = math.sqrt((distlat * distlat) + (distlng * distlng))
    return distance


def takeoff_alt():
    if start_situation and start_situation['baro_valid']:
        return start_situation['own_altitude']
    else:
        return None


def calculate_output_values():  # return output lines
    output = {}
    if start_situation:
        output['start_time'] = start_situation['Time']
        if start_situation['baro_valid']:
            output['start_altitude'] = start_situation['own_altitude']
        if runup_situation and runup_situation['gps_active'] and start_situation['gps_active']:
            output['takeoff_distance'] = calc_gps_distance_meters(start_situation, runup_situation)
        if runup_situation and obstacle_up_clear and\
                obstacle_up_clear['gps_active'] and runup_situation['gps_active']:
            output['obstacle_distance_start'] = calc_gps_distance_meters(obstacle_up_clear, runup_situation)
    if landing_situation:
        output['landing_time'] = landing_situation['Time']
        if landing_situation['baro_valid']:
            output['landing_altitude'] = landing_situation['own_altitude']
        if stop_situation and landing_situation['gps_active'] and stop_situation['gps_active']:
            output['landing_distance'] = calc_gps_distance_meters(stop_situation, landing_situation)
        if stop_situation and obstacle_down_clear and \
                obstacle_down_clear['gps_active'] and stop_situation['gps_active']:
            output['obstacle_distance_landing'] = calc_gps_distance_meters(stop_situation, obstacle_down_clear)
    return output


def evaluate_statistics(latest_stat):   # called via store_statistics by ground reader
    global fly_status
    global runup_situation
    global start_situation
    global obstacle_up_clear
    global landing_situation
    global obstacle_down_clear
    global stop_situation

    if fly_status == 0:  # run up
        if is_airborne():
            fly_status = 1  # start detected
            start_situation = latest_stat  # store this value
            obstacle_down_clear = {}  # in case a second start is done, clear all values
            obstacle_up_clear = {}
            landing_situation = {}
            stop_situation = {}
            rlog.debug("Grounddistance: Start detected " +
                       json.dumps(start_situation, indent=4, sort_keys=True, default=str))
            for stat in reversed(statistics):  # ... find begin of start where gps_speed <= STOP_SPEED
                if stat['gps_active'] and stat['gps_speed'] <= STOP_SPEED:
                    runup_situation = stat
                    break
    elif fly_status == 1:  # start was detected
        if not obstacle_up_clear:  # do not search for if already set
            if latest_stat['baro_valid'] and start_situation['baro_valid'] and \
                    obstacle_is_clear(latest_stat['own_altitude'], start_situation['own_altitude'] + OBSTACLE_HEIGHT):
                obstacle_up_clear = latest_stat
                rlog.debug("Grounddistance: Obstacle clearance up detected " +
                           json.dumps(obstacle_up_clear, indent=4, sort_keys=True, default=str))
        if has_landed():
            fly_status = 2
            landing_situation = latest_stat
            rlog.debug("Grounddistance: Landing detected " +
                       json.dumps(landing_situation, indent=4, sort_keys=True, default=str))
            if not obstacle_down_clear:
                for stat in reversed(statistics):
                    if stat['baro_valid'] and landing_situation['baro_valid'] and \
                      obstacle_is_clear(stat['own_altitude'], landing_situation['own_altitude'] + OBSTACLE_HEIGHT):
                        obstacle_down_clear = stat
                        rlog.debug("Grounddistance: Obstacle clearance down found " +
                                   json.dumps(obstacle_down_clear, indent=4, sort_keys=True, default=str))
                        break
    elif fly_status == 2:  # landing detected, waiting for stop to calculate distance
        stop_countdown_screen()
        if has_stopped():
            fly_status = 0
            stop_situation = latest_stat
            rlog.debug("Grounddistance: Stop detected " +
                       json.dumps(stop_situation, indent=4, sort_keys=True, default=str))
            write_stats()
            statistics.clear()  # start fresh with statistics
        elif is_airborne():  # touch and go performed!
            fly_status = 1  # go back to flying mode
            landing_situation = {}  # clear landing situation, only last landing is recorded
            obstacle_down_clear = {}   # clear obstacle down, only last landing is recorded
            rlog.debug("Grounddistance: Re-Start detected without stop, keeping first start " +
                       json.dumps(start_situation, indent=4, sort_keys=True, default=str))
    calc_distance_speaker(latest_stat)
    check_countdown_screen()

def eval_simulation_data(sim_data, sit):
    if 'g_distance' in sim_data and sim_data['g_distance'] > 0:
        sit['g_distance_valid'] = True
        sit['g_distance'] = sim_data['g_distance']
    else:
        sit['g_distance_valid'] = False
        sit['g_distance'] = INVALID_GDISTANCE
    if 'gps_speed' in sim_data:
        sit['gps_speed'] = sim_data['gps_speed']
        sit['gps_active'] = True
    if 'gps_altitude' in sim_data:
        sit['gps_altitude'] = sim_data['gps_altitude']
        sit['gps_active'] = True
        sit['gps_h_accuracy'] = 50  # just any nice value
        sit['gps_v_accuracy'] = 50  # just any nice value
    if 'own_altitude' in sim_data:
        sit['own_altitude'] = sim_data['own_altitude']
        sit['baro_valid'] = True
    if 'gear_down' in sim_data:
        sit['gear_down'] = sim_data['gear_down']
    else:
        sit['gear_down'] = False   # must be set to make sure key is present


def store_statistics(sit):   # called from read_ground_sensor
    global stats_next_store

    if time.perf_counter() > stats_next_store:
        stats_next_store = time.perf_counter() + (1 / STATS_PER_SECOND)
        now = datetime.now(timezone.utc)
        stat_value = {'Time': now, 'baro_valid': sit['baro_valid'], 'own_altitude': sit['own_altitude'],
                      'gps_active': sit['gps_active'], 'longitude': sit['longitude'], 'latitude': sit['latitude'],
                      'gps_speed': sit['gps_speed'], 'gps_altitude': sit['gps_altitude'],
                      'gps_h_accuracy': sit['gps_h_accuracy'], 'gps_v_accuracy': sit['gps_v_accuracy'],
                      'g_distance_valid': sit['g_distance_valid'], 'g_distance': sit['g_distance'],
                      'gear_down': sit['gear_down']}
        statistics.append(stat_value)
        if len(statistics) > stats_max_values:     # sliding window, remove old values
            statistics.pop(0)
        evaluate_statistics(stat_value)


FIRST_FRAME_WAIT_STEPS = 50    # wait max. 50 * 20 ms = 1 s for the first lidar frame
FIRST_FRAME_STEP_TIME = 0.02


async def read_ground_sensor():
    global zero_distance

    if ground_distance_active:
        rlog.debug("Ground distance reader active ...")
        sensor = distance_sensor
        if fixed_zero_distance_mm is not None:
            new_zero_distance = fixed_zero_distance_mm
        elif not simulation_mode and sensor is not None:
            for _ in range(FIRST_FRAME_WAIT_STEPS):   # wait for the first sensor frame instead of failing instantly
                if sensor.ser.inWaiting() >= sensor.lidar_bytes:
                    break
                await asyncio.sleep(FIRST_FRAME_STEP_TIME)
            sensor.calc_distance()
            new_zero_distance = sensor.last_distance()  # distance in mm this is zero
        elif simulation_mode:
            new_zero_distance = 1.0     # just take one mm as zero distance for simulation
        else:
            rlog.debug('Grounddistance: Sensor not initialized, cannot determine zero distance')
            new_zero_distance = 0.0
        if fixed_zero_distance_mm is not None or new_zero_distance > 0:
            zero_distance = float(new_zero_distance)  # distance in mm this is zero
            if fixed_zero_distance_mm is not None:
                rlog.debug('Fixed Ground Zero Distance: {0:5.2f} cm'.format(zero_distance / 10))
            else:
                rlog.debug('Ground Zero Distance: {0:5.2f} cm'.format(zero_distance / 10))
        elif fallback_zero_distance_mm is not None:
            zero_distance = fallback_zero_distance_mm
            rlog.debug('Ground Zero Distance fallback from -fb: {0:5.2f} cm'.format(zero_distance / 10))
        else:
            rlog.debug('Ground Zero Distance: Error reading ground distance, not set')
        try:
            next_read = time.perf_counter() + (1 / MEASUREMENTS_PER_SECOND)
            while True:
                now = time.perf_counter()
                await asyncio.sleep(next_read - now)  # wait for next time of measurement
                next_read = next_read + (1 / MEASUREMENTS_PER_SECOND)
                sensor = distance_sensor
                if not simulation_mode and sensor is not None:  # read sensor
                    sensor.calc_distance()
                    distance = sensor.last_distance()  # distance in mm
                    if distance > 0:    # distance==0 is invalid distance
                        global_situation['g_distance_valid'] = True
                        global_situation['g_distance'] = distance - zero_distance
                        rlog.log(value_debug_level,
                                 'Ground Distance: {0:5.2f} cm'.format(global_situation['g_distance'] / 10))
                    else:
                        global_situation['g_distance_valid'] = False
                        global_situation['g_distance'] = INVALID_GDISTANCE   # just to be safe
                        rlog.log(value_debug_level, 'Ground Distance: Sensor value invalid, maybe out of range')
                    if gear_indication:
                        global_situation['gear_down'] = radarbuttons.gear_is_down()
                        rlog.log(value_debug_level,
                                 'Ground Distance: gear-down: {0}'.format(global_situation['gear_down']))
                    else:
                        global_situation['gear_down'] = False   # must be set to make sure key is present
                elif simulation_mode: # simulation mode
                    sim_data = simulation.read_simulation_data()
                    eval_simulation_data(sim_data, global_situation)
                else:
                    rlog.debug('Grounddistance: Sensor not initialized, skipping measurement cycle')

                store_statistics(global_situation)
        except (asyncio.CancelledError, RuntimeError):
            rlog.debug("Ground distance reader terminating ...")
            raise
        finally:
            sensor = distance_sensor
            if sensor is not None:
                sensor.close()
            radarbuttons.release_gear_indicator()  # free GPIO ressource
            rlog.debug("Ground distance reader terminated.")


def user_input():
    event = get_button_event()
    if event is None:
        return Modes.NO_CHANGE, False
    if is_middle(event):
        return radarmodes.next_mode_sequence(Modes.COUNTDOWN_DISTANCE), False
    if is_left_long(event):
        return Modes.SHUTDOWN, False
    if is_right_short(event):
        return Modes.COUNTDOWN_DISTANCE, True
    if is_right_long(event):
        return Modes.REFRESH_COUNTDOWN_DISTANCE, False
    return Modes.COUNTDOWN_DISTANCE, False  # no mode change for any other interaction
