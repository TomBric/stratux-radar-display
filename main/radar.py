#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PYTHON_ARGCOMPLETE_OK
#
# BSD 3-Clause License
# Copyright (c) 2020, Thomas Breitbach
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

import signal
import argparse
import json
import asyncio
import socket
from asyncio import CancelledError

import math
import time
import threading

import arguments
import radarbluez
import radarbuttons
import radarui
import timerui
import shutdownui
import ahrsui
import statusui
import gmeterui
import compassui
import verticalspeed
import importlib
import subprocess
import stratuxstatus
import flighttime
import cowarner
import distance
import grounddistance
import radarmodes
import simulation
import checklist
import logging
from logging.handlers import RotatingFileHandler
import collisiondetect
import dispatcher
import airsimulation

from datetime import datetime, timezone
from pathlib import Path
import sys
import traceback
import syslog

from globals import rlog, Globals, Modes, global_config, SITUATION_DEBUG, AIRCRAFT_DEBUG, COLLISION_DEBUG

# constants
RADAR_VERSION = "3.1"

RETRY_TIMEOUT = 1
LOST_CONNECTION_TIMEOUT = 0.3
RADAR_CUTOFF = 29  # time after last message received from an aircraft is no longer displayed
POSITION_VALID_DELTA = RADAR_CUTOFF   # time a received position is assumed valid, e.g. if message without position is received
# only after this POSITION_VALID_DELTA time a switch back to mode-s (circle) is done. May e.g. happen when
# flarm is no more received, but only mode-s. Than switch back and display circle
SPEED_VALID_DELTA = RADAR_CUTOFF   # time a received speed is assumed valid, e.g. if message without speed is received
# only after this SPEED_VALID_DELTA Speed, Track and Vertical Speed are no more displayed.
# May e.g. happen when flarm is no more received, but only ADSB without  airborne velocity message
# e.g. older FUNKE transponders do not send airborne velocity messages, so no speed is available, they only send position and altitude


UI_REACTION_TIME = 0.1
MINIMAL_WAIT_TIME = 0.01  # give other coroutines some time to do their jobs
BLUEZ_CHECK_TIME = 3.0
WATCHDOG_TIMER = 3.0  # time after "no connection" is assumed, if no new situation is received
LOOP_LAG_THRESHOLD = 1.0  # event loop blocked longer than this (secs): log it and give the watchdog one grace pass
LOOP_HEARTBEAT_TIME = 0.25  # secs between heartbeats of the event loop, checked by the loop monitor thread
WATCHDOG_MAX_TIMER = 10.0  # "no connection" is assumed after this time even if the event loop keeps lagging
CHECK_CONNECTION_TIMEOUT = 5.0
SPEED_ARROW_TIME = 60  # time in seconds for the line that displays the speed
# timeout used for regular status request, necessary towards stratux to keep the websockets open
MIN_DISPLAY_REFRESH_TIME = 0.1
# minimal time to wait for a display refresh, to give time for situation and traffic
STARTUP_SCREEN_TIME = 4.0  # secs the startup screen is shown, non-blocking (asyncio.sleep in display_and_cutoff)
MAX_TIMER_OFFSET = 10
# max time the local system time and the received GPS-Time may differ. If they differ, system time will be set
OPTICAL_ALIVE_BARS = 10
# number of bars for an optical alive
OPTICAL_ALIVE_TIME = 3
# time in secs after which the optical alive bar moves on
SOURCE_1090 = 1    # source identifier from stratux
SOURCE_FLARM = 4   # source identifier from stratux

CONFIG_FILE = str(Path(arguments.FULL_CONFIG_DIR).joinpath("stratux-radar.conf"))
SAVED_FLIGHTS = str(Path(arguments.FULL_CONFIG_DIR).joinpath("stratux-radar.flights"))
SAVED_STATISTICS = str(Path(arguments.FULL_CONFIG_DIR).joinpath("stratux-radar.stat"))

# Display control object
display_control = None
# Status flags
bluetooth_active = False
extsound_active = False
measure_flighttime = False
co_warner_activated = False
grounddistance_activated = False
grounddistance_fallback_cm: float | None = None
grounddistance_fixed_cm: float | None = None

url_host_base = arguments.DEFAULT_URL_HOST_BASE
no_stratux = False
url_situation_ws = ""
url_radar_ws = ""
url_status_ws = ""
url_settings_set = ""
url_settings_get = ""
url_status_get = ""
url_status_set = ""
url_shutdown = ""
url_reboot = ""
url_gmeter_reset = ""
url_caging = ""
url_calibrate = ""
device = ""
sound_mixer = None
auto_refresh_time = 0   # time in seconds for automatic refresh for epaper
last_auto_refresh = 0   # last timestamp the display was refreshed
all_ac = {}
aircraft_changed = True
Globals.refresh = True
situation = {'was_changed': True, 'last_update': 0.0, 'connected': False, 'gps_active': False, 'course': 0,
             'own_altitude': -99.0, 'latitude': 0.0, 'longitude': 0.0, 'RadarRange': 5, 'RadarLimits': 10000,
             'gps_quality': 0, 'gps_h_accuracy': 20000, 'gps_v_accuracy': 20000, 'gps_speed': -100.0, 'gps_altitude': -99.0,
             'vertical_speed': 0.0, 'baro_valid': False, 'g_distance_valid': False,
             'g_distance': grounddistance.INVALID_GDISTANCE}
vertical_max = 0.0  # max value for vertical speed
vertical_min = 0.0  # min valud for vertical spee

ahrs = {'was_changed': True, 'pitch': 0, 'roll': 0, 'heading': 0, 'slipskid': 0, 'gps_hor_accuracy': 20000,
        'ahrs_sensor': False, 'is_caging': False}
# ahrs information, values are all rounded to integer
gmeter = {'was_changed': True, 'current': 0.0, 'max': 0.0, 'min': 0.0}
# status information as received from stratux
last_bt_checktime = 0.0

max_pixel = 0
zerox = 0
zeroy = 0
last_arcposition = 0
display_refresh_time = 0
basemode = False  # True if display is always in north direction
fullcircle = False  # True if epaper display should display full circle centered
bt_devices = 0
bluetooth = False  # True if bluetooth is enabled by parameter -b
optical_alive = -1
co_indication = False  # True if indication via GPIO Pin 16 is on for co
resol_adv_indication = False  # True if RA traffic is indicated via GPIO5 pulled low (option -ra)
traffic_adv_indication = False  # True if TA traffic is indicated via GPIO6 pulled low (option -ta)
gear_indication = False  # True if indication via GPIO Pin 19 is on for reading gear status (pull down if gear is down)
groundbeep = False  # True if indication of ground distance via audio
countdown = False # True if ground distance with countdown screen is shown
simulation_mode = False  # if true, do simulation mode for grounddistance (for testing purposes)
aircraft_simulation = None   # if a string is provided read simulation data from file and simulate traffic

AUDIO_TIMEOUTS ={0: 0, 1: 10, 2:30, 3:0, 4:0}   # time in seconds to repeat audio of prio x traffic, if zero do not repeat
# E.g. Prio 1 (RA) traffic will be repeated after 10 secondes, Prio 2 (TA) after 30 secs
# prio0=unclear, prio1=RA, prio2=TA, prio3=collision, prio4=no collision
MAX_NUMBER_OF_SPEAKS = 3   # maximum number of times a traffic is spoken
# if it is still present after that in the same or lower prio, it will not be spoken again

def dump_ac(ac):    # debug function, produces one line for aircraft in a readable manner
    ret=""
    ret += f" tail:{ac['tail']}" if 'tail' in ac else ""
    ret += f" gps_distance:{ac['gps_distance']:.1f}" if 'gps_distance' in ac else ""
    ret += f" last_contact_timestamp:{time.strftime('%H:%M:%S', time.gmtime(ac['last_contact_timestamp']))}" if 'last_contact_timestamp' in ac else ""
    ret += f" hdiff:{ac['hdiff']}" if 'hdiff' in ac else ""
    ret += f" nspeed:{ac['nspeed']}" if 'nspeed' in ac else ""
    ret += f" vspeed:{ac['vspeed']}" if 'vspeed' in ac else ""
    ret += f" direction:{ac['direction']}" if 'direction' in ac else ""
    ret += f" x:{ac['x']}" if 'x' in ac else ""
    ret += f" y:{ac['y']}" if 'y' in ac else ""
    ret += f" last_position_timestamp:{time.strftime('%H:%M:%S', time.gmtime(ac['last_position_timestamp']))}" if 'last_position_timestamp' in ac else ""
    ret += f" speed_valid:{ac['speed_valid']}" if 'speed_valid' in ac else ""
    ret += f" last_speed_timestamp:{time.strftime('%H:%M:%S', time.gmtime(ac['last_speed_timestamp']))}" if 'last_speed_timestamp' in ac else ""
    ret += f" last_position_source:{ac['last_position_source']}" if 'last_position_source' in ac else ""
    ret += f" nspeed_length:{ac['nspeed_length']}" if 'nspeed_length' in ac else ""
    ret += f" audio: speak_time {ac['audio']['speak_time']} was_prio {ac['audio']['was_prio']}" if 'audio' in ac else ""
    ret += f" last_speak_time:{time.strftime('%H:%M:%S', time.gmtime(ac['last_speak_time']))}" if 'last_speak_time' in ac else ""
    ret += f" arcposition:{ac['arcposition']}" if 'arcposition' in ac else ""
    ret += f" circradius:{ac['circradius']}" if 'circradius' in ac else ""
    ret += f" prio:{ac['prio']}" if 'prio' in ac else ""
    ret += f" age_last_alt:{ac['age_last_alt']}" if 'age_last_alt' in ac else ""
    ret += f" alt:{ac['alt']}" if 'alt' in ac else ""
    return ret


def dump_all(all_aircraft):    # return string of all aircraft currently monitored, for debugging
    ret = ""
    for icao, ac in all_aircraft.items():
        ret += f"\n  ICAO {icao:X}:"
        ret += dump_ac(ac)
    return ret


def get_tail_display(ac):
    """Get tail display for aircraft if enabled and available."""
    return ac['tail'] if global_config['display_tail'] and 'tail' in ac else None


def draw_all_ac(allac):
    dist_sorted = sorted(allac.items(), key=lambda el: el[1].get('gps_distance', 0), reverse=True)
    for icao, ac in dist_sorted:
        try:
            # first draw mode-s, so that later the more precise adsb position is drawn on top of it
            if 'x' not in ac and 'circradius' in ac:
                tail = get_tail_display(ac)
                if ac['circradius'] <= max_pixel / 2:
                    display_control.modesaircraft(ac['circradius'], ac['hdiff'], ac['arcposition'], ac.get('vspeed', 0),
                                                  tail, ac['prio'])
                    # vspeed may be valid for aircraft without position, if we have no gps position
        except KeyError:
            rlog.debug(f"draw_all_ac: Missing key for mode-s aircraft {icao:X}: {traceback.format_exc()}")
    for icao, ac in dist_sorted:
        try:
            # then draw adsb
            if 'x' in ac and 'y' in ac:
                if 0 < ac['x'] <= max_pixel and ac['y'] <= max_pixel:
                    tail = get_tail_display(ac)
                    display_control.aircraft(ac['x'], ac['y'], ac['hdiff'], tail, ac['prio'], ac.get('speed_valid', False),
                                             ac.get('nspeed', 0), ac.get('direction', 0), ac.get('vspeed', 0), ac.get('nspeed_length',0))
        except KeyError:
            rlog.debug(f"draw_all_ac: Missing key for ADS-B or OGN aircraft {icao:X}: {traceback.format_exc()}")


def draw_display():
    global aircraft_changed
    global optical_alive

    rlog.log(AIRCRAFT_DEBUG, "List of all aircraft > " + dump_all(all_ac))
    new_alive = int((int(time.time()) % (OPTICAL_ALIVE_BARS * OPTICAL_ALIVE_TIME)) / OPTICAL_ALIVE_TIME)
    if situation['was_changed'] or aircraft_changed or Globals.refresh or new_alive != optical_alive:
        # display is only triggered if there was a change
        optical_alive = new_alive
        display_control.clear()
        if situation['gps_active']:
            nspeed_rad = situation['gps_speed'] * SPEED_ARROW_TIME / 3600  # distance in nm in that time
        else:
            nspeed_rad = 0
        gps_speed_length = round(max_pixel / 2 * nspeed_rad / situation['RadarRange'])   # length for own speed arrow
        display_control.situation(situation['connected'], situation['gps_active'], situation['own_altitude'],
                                  situation['course'], situation['RadarRange'], situation['RadarLimits'], bt_devices,
                                  radarui.sound_on, situation['gps_quality'], situation['gps_h_accuracy'], optical_alive,
                                  basemode, extsound_active, cowarner.alarm_level()[0], cowarner.alarm_level()[1],
                                  gps_speed_length)
        draw_all_ac(all_ac)
        display_control.display()
        situation['was_changed'] = False
        aircraft_changed = False
        Globals.refresh = False


def radians_rel(angle):
    if angle > 180:
        angle = angle - 360
    if angle <= -180:
        angle = angle + 360
    return angle * math.pi / 180


def calc_gps_distance(lat, lng):
    radius_earth = 6371008.8
    avglat = radians_rel((situation['latitude'] + lat) / 2)
    distlat = (radians_rel(lat - situation['latitude']) * radius_earth) / 1852
    distlng = ((radians_rel(lng - situation['longitude']) * radius_earth) / 1852) * abs(math.cos(avglat))
    distradius = math.sqrt((distlat * distlat) + (distlng * distlng))
    if distlat < 0:
        angle = math.degrees(math.pi - math.atan(distlng / (-distlat)))
    elif distlat > 0:
        angle = math.degrees(-math.atan(distlng / (-distlat)))
    else:
        angle = 0
    return distradius, angle


def gen_traffic_message(ac):
    res_angle = (ac['gps_angle'] - situation['course']) % 360
    oclock = round(res_angle / 30) % 12
    if oclock == 0:
        oclock = 12
    feet = ac['hdiff'] * 100
    sign = '+'
    if feet < 0:
        sign = '-'
    # Priority-based message templates
    priority_messages = {
        1: f"Alarm: traffic {oclock} o'clock, {sign}{abs(feet)} feet",      # RA
        2: f"traffic {oclock} o'clock, {sign}{abs(feet)} feet",  # TA
        3: None,       # Collision
        4: None,                                                          # No Collision
        0: None          # Unclear
    }
    txt = priority_messages.get(ac['prio'], None)
    if txt and global_config['distance_warnings']:
        txt += f" {ac['gps_distance']} miles "
    return txt


def gen_modes_traffic_message(ac):
    feet = ac['hdiff'] * 100
    sign = '+'
    if feet < 0:
        sign = '-'
    # Priority-based message templates
    priority_messages = {
        1: f"Alarm: traffic {sign}{abs(feet)} feet",  # RA
        2: f"traffic {sign}{abs(feet)} feet",  # TA
        3: None,  # Collision
        4: None,  # No Collision
        0: None  # Unclear
    }
    txt = priority_messages.get(ac['prio'], None)
    return txt


def is_steering_message(traffic):  # checks if traffic is a steering message and returns true if yes
    changed = False
    if 'RadarRange' in traffic and 'RadarLimits' in traffic:
        if situation['RadarRange'] != traffic['RadarRange'] and traffic['RadarRange'] > 0: #prevent division by zero
            situation['RadarRange'] = traffic['RadarRange']
            changed = True
        if situation['RadarLimits'] != traffic['RadarLimits']:
            situation['RadarLimits'] = traffic['RadarLimits']
            changed = True
        if changed:
            # refresh all_ac
            all_ac.clear()
        return True
        # ignore rest of message
    if 'Icao_addr' not in traffic:
        # steering message without aircraft content
        rlog.log(AIRCRAFT_DEBUG, "No Icao_addr in message. Ignoring message.")
        return True
    return False


def audio_output(ac, mode_s=False):
    # audio_info give info about audio output for this aircraft, if it was already spoken.
    # If not present, it will be created once audio is spoken. It contains the following keys:
    # 'speak_time' is the last time it was spoken, 'was_prio' is the priority of the last time it was spoken
    # 'no_of_speaks' is the number of times it was consecutively spoken
    prio = ac.get('prio')
    timeout = AUDIO_TIMEOUTS.get(prio)
    if timeout is None:
        rlog.log(AIRCRAFT_DEBUG, f"Error: Unsupported prio {prio}.")
        return
    audio_info = ac.get('audio')
    should_speak = False
    if not audio_info:   # not yet spoken, speak only collision-related priorities
        should_speak = prio <= 3
    else:  # we have audio info
        if prio <= 2:
            prev_prio = audio_info.get('was_prio', prio)
            no_of_speaks = audio_info.get('no_of_speaks', 0)
            last_speak_time = audio_info.get('speak_time', 0)

            if prev_prio >= prio:
                # if it was spoken before with same or a higher prio, only repeat it to number of speaks, but not more often
                do_repeat = no_of_speaks < MAX_NUMBER_OF_SPEAKS
            else:  # prio is now higher than before, speak it anyhow, but reset number of speaks
                do_repeat = True
                audio_info['no_of_speaks'] = 0

            if prio == 1:  # RA, speak if it was lower before anyhow
                should_speak = prev_prio != 1 or (last_speak_time + timeout <= time.time() and do_repeat)
            elif prio == 2:  # TA
                was_high_prio = prev_prio in [1, 2]   # repeat TA only if it was lower prio before
                should_speak = not was_high_prio or (was_high_prio and last_speak_time + timeout <= time.time() and do_repeat)
        elif prio in [0, 3, 4]:  # no audio for this traffic, reset audio
            ac.pop('audio', None)  # remove audio info, if aircraft comes back, speak it again for traffic with gps


    if should_speak:
        rlog.log(COLLISION_DEBUG, f"Speaking: {ac.get('tail','')} prio: {ac['prio']} hdiff: {ac['hdiff']} gps_angle {ac.get('gps_angle','unknown')} "
                                  f"audio: {ac.get('audio')}")
        if not mode_s:
            message = gen_traffic_message(ac)
        else:
            message = gen_modes_traffic_message(ac)
        if message is None:
            return
        if 'audio' not in ac:
            ac['audio'] = {}
        ac['audio']['speak_time'] = time.time()
        ac['audio']['was_prio'] = ac['prio']
        ac['audio']['no_of_speaks'] = ac['audio'].get('no_of_speaks', 0) + 1
        speak_func = radarbluez.priority_speak if ac['prio'] == 1 else radarbluez.speak
        speak_func(message, 130)


def check_clear_of_traffic():   # check if there is still a RA or TA situation in any aircraft
    for icao, ac in all_ac.items():
        if 'prio' in ac and ac['prio'] in [1, 2]:
            return False
    return True


def update_collision_indication():   # set gpio outputs for RA/TA as long as any aircraft is in this prio
    if not (resol_adv_indication or traffic_adv_indication):
        return
    prios = {ac.get('prio') for ac in all_ac.values()}
    radarbuttons.collision_indication(1 in prios, 2 in prios)


def collision_detection(ac, traffic, mode_s=False):
    # mode-s advanced detection needs the kalman filter libraries: until they are preloaded in the background
    # (during startup, takes some seconds on a pi), mode-s traffic is checked with the simple detection
    if args['advanced_collision_detection'] and (not mode_s or collisiondetect.filters_ready):
        advanced_collision_detection(ac, traffic, mode_s)
    else:
        simple_collision_detection(ac, traffic, mode_s)


def advanced_collision_detection(ac, traffic, mode_s=False):
    # check collisiondetection for adsb and mode s, update priority and audio
    old_prio = 0
    if 'prio' in ac:
        old_prio = ac['prio']
    if mode_s:
        tcas_state = collisiondetect.calc_modes_tcas_state(ac, situation)
    else:
        tcas_state = collisiondetect.calc_tcas_state(traffic, situation, ac['gps_distance'])
    rlog.log(AIRCRAFT_DEBUG, f"TCAS state classified as: {tcas_state}")
    ac['prio'] = collisiondetect.tcas_to_prio(tcas_state)
    audio_output(ac, mode_s)
    if old_prio in [1, 2] and not ac['prio'] in [1, 2]:  # there was a RA or TA on this aircraft, now it's clear
        # check if there is still another RA situation
        if check_clear_of_traffic():
            rlog.log(COLLISION_DEBUG, f"Clear of conflict: {ac.get('tail','unknown')} oldprio {old_prio} newprio {ac['prio']} ")
            ac.pop("audio", None)   # remove audio info, if aircraft comes back, speak it again
            radarbluez.priority_speak("Clear of conflict", 130)


def simple_collision_detection(ac, traffic, mode_s=False):
    # only check if an aircraft is inside a cylinder denoted by the radar range and radar limits
    # if yes, set prio to 2 (TA), else 4 (no collision)
    # Within the inner circle (RadarRange/2) and RadarLimits/100, alarm traffic with the TA logic
    if ac['gps_distance'] <= situation['RadarRange']/2 and abs(ac['hdiff']) <= round(situation['RadarLimits'] / 100):
        ac['prio'] = 2
    else:
        ac['prio'] = 4
    audio_output(ac, mode_s)
    # no clear of traffic spoken


def clear_aircraft_list():
    global aircraft_changed
    global last_arcposition

    now = time.time()
    to_remove = []
    for icao, ac in all_ac.items():
        if now - ac.get('last_contact_timestamp', now) > RADAR_CUTOFF:  # remove aircraft not updated for a while
            to_remove.append(icao)
            rlog.log(AIRCRAFT_DEBUG, "Cutting of " + hex(icao))
            aircraft_changed = True
    for icao in to_remove:
        all_ac.pop(icao, None)
    # remove position and speed of aircraft that have not been updated for a while, but keep them in the list
    for icao, ac in all_ac.items():
        if ac.get('position_valid', False) and 'last_position_timestamp' in ac and now - ac['last_position_timestamp'] > POSITION_VALID_DELTA:
            rlog.log(AIRCRAFT_DEBUG, f"Invalidating position of {hex(icao)} due to age {now - ac['last_position_timestamp']:.1f} seconds")
            ac['position_valid'] = False
            # now remove display coordinates give a new arcposition to this aircraft for circle
            del ac['x']
            del ac['y']
            if 'arcposition' not in ac:
                # calc arcposition if not present
                last_arcposition = display_control.next_arcposition(last_arcposition)  # display specific
                ac['arcposition'] = last_arcposition
            aircraft_changed = True
        if ac.get('speed_valid', False) and 'last_speed_timestamp' in ac and now - ac['last_speed_timestamp'] > SPEED_VALID_DELTA:
            rlog.log(AIRCRAFT_DEBUG, f"Invalidating speed of {hex(icao)} due to age {now - ac['last_speed_timestamp']:.1f} seconds")
            ac['speed_valid'] = False
            aircraft_changed = True

# remarks to the all_ac list: aircraft are stored with their ICAO address as key
# cases:
# - 1090 traffic always comes with an estimated distance, this creates distcirc, independent of a valid position
# - OGN traffic has no estimated distance, but always a valid position
# if we receive a valid position and at this time our own position is valid, we can calculate the distance and angle.
# For display driver:
#   if ac['x'] is set display the aircraft at this position
#   if ac['circradius'] is set, display the circle for the aircraft
#
# use cases:
#    1. mode-s traffic: ac['position_valid'] = False, ac['circradius'] is set
#    2. adsb traffic: ac['position_valid'] = True, ac['circradius'] is set
#    3- OGN traffic: ac['position_valid'] = True, ac['circradius'] is not set
# if ac['position_valid'] and at this time our own position is valid, x and y are set
# position_valid is invalidated after POSITION_VALID_DELTA seconds by the display_driver,
# also x and y are invalidated, but the aircraft remains in the list,
# so that it can be displayed as mode-s traffic (circle) if we have a circradius

def new_traffic(json_str):
    global last_arcposition
    global aircraft_changed

    aircraft_changed = True
    rlog.log(AIRCRAFT_DEBUG, "New Traffic" + json_str)
    try:
        traffic = json.loads(json_str)
        if is_steering_message(traffic):
            return    # was message without aircraft content
        if traffic.get('Last_source') == SOURCE_1090:
            source = "1090"
        elif traffic.get('Last_source') == SOURCE_FLARM:
            source = "FLARM"
        else:
            source = "Unknown source"
        now = time.time()
        if traffic['Icao_addr'] not in all_ac.keys():
            # new traffic, insert
            all_ac[traffic['Icao_addr']] = {
                'gps_distance': 0,
                'prio': 0,
                'speed_valid': False,
                'position_valid': False,
            }
        ac = all_ac[traffic['Icao_addr']]
        if traffic['Age'] <= traffic['AgeLastAlt']:
            ac['last_contact_timestamp'] = now - traffic['Age']
        else:
            ac['last_contact_timestamp'] = now - traffic['AgeLastAlt']
        ac['hdiff'] = round((traffic['Alt'] - situation['own_altitude']) / 100)
        ac['alt'] = traffic['Alt']
        ac['last_alt_timestamp'] = now - traffic['AgeLastAlt']
        if traffic['Speed_valid']:    # Airborne velocity message is valid, update speed, track and vertical speed
            ac['nspeed'] = traffic.get('Speed', 0)
            ac['vspeed'] = traffic.get('Vvel', 0)
            ac['direction'] = traffic.get('Track', 0) - situation['course']
            # Vvel and track should only be set if Speed_valid is true
            ac['last_speed_timestamp'] = now
            ac['speed_valid'] = True
            nspeed_rad = ac['nspeed'] * SPEED_ARROW_TIME / 3600  # distance in nm in that time
            ac['nspeed_length'] = round(max_pixel / 2 * nspeed_rad / situation['RadarRange'])

        tail = traffic.get('Tail')
        if isinstance(tail, str):
            tail = tail.strip()
            if tail:
                ac['tail'] = tail
            # do not give up registration, if it is once received and now is not present or empty string,
            # happens e.g. when same ICAO hex comes from FLARM without ddb entry
        if traffic.get('Last_source') == SOURCE_1090:
            distcirc = traffic.get('DistanceEstimated', 0) / 1852.0
            ac['gps_distance'] = distcirc     # estimated, but used for audio output and for sorting the display
            ac['circradius'] = round(max_pixel / 2 * distcirc / situation['RadarRange'])

        if traffic['Position_valid'] and situation['gps_active']:
            # adsb or ogn traffic and stratux has valid gps signal
            rlog.log(AIRCRAFT_DEBUG, f"RADAR: {source} traffic {traffic['Icao_addr']:X} at hdiff {ac['hdiff']}")
            rlog.log(AIRCRAFT_DEBUG, f"Traffic is: {traffic}")
            ac['position_valid'] = True
            ac['last_position_timestamp'] = time.time()
            ac['last_position_source'] = source  # we need to know where the last position was recorded from
            ac['gps_distance'], ac['gps_angle'] = calc_gps_distance(traffic['Lat'], traffic['Lng'])
            if ac['gps_distance'] <= situation['RadarRange'] and abs(ac['hdiff']) <= round(situation['RadarLimits'] / 100):
                res_angle = (ac['gps_angle'] - situation['course']) % 360
                gpsx = math.sin(math.radians(res_angle)) * ac['gps_distance']
                gpsy = - math.cos(math.radians(res_angle)) * ac['gps_distance']
                ac['x'] = round(max_pixel / 2 * gpsx / situation['RadarRange'] + zerox)
                ac['y'] = round(max_pixel / 2 * gpsy / situation['RadarRange'] + zeroy)
            else: # outside of display
                ac['x'] = -1
                ac['y'] = -1
            collision_detection(ac, traffic, False)
            update_collision_indication()
        elif traffic.get('Last_source') == SOURCE_1090:   # only modes traffic comes with an estimated distance
            rlog.log(AIRCRAFT_DEBUG, f"RADAR: No position traffic {traffic['Icao_addr']:X} from source {source} "
                                     f"in {distcirc:.1f} nm")
            if 'arcposition' not in ac:
                # calc argposition if new or adsb before
                last_arcposition = display_control.next_arcposition(last_arcposition)  # display specific
                ac['arcposition'] = last_arcposition
            collision_detection(ac, traffic, True)
            update_collision_indication()
    except json.JSONDecodeError:
        rlog.debug(f"JSONDecodeError decoding traffic payload: {json_str}")
    except KeyError:  # to be safe in case keys are changed in Stratux
        rlog.debug(f"KeyError decoding {json_str}")
        rlog.debug(f"Own situation was: {situation}")
        rlog.debug(f"traceback: {traceback.format_exc()}")


def update_time(time_str):  # time_str has format "2021-04-18T15:58:58.1Z"
    global last_bt_checktime

    try:
        gps_datetime = datetime.strptime(time_str, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        # stratux will deliver "0001-01-01T00:00:00Z" if not time signal is valid, this will also raise an ValueError
        # rlog.debug("Radar: ERROR converting GPS-Time: " + time_str)
        # also full seconds, will not give fractions and raise this, but it's ok
        return
    gps_datetime = gps_datetime.replace(tzinfo=timezone.utc)  # make sure that time is interpreted as utc
    if abs(time.time() - gps_datetime.timestamp()) > MAX_TIMER_OFFSET:
        # raspi system timer differs from received GPSTime
        rlog.debug("Setting Time from GPS-Time to: " + time_str + ". System time was " +
                   time.strftime("%H:%M:%S", time.gmtime()))
        res = subprocess.run(["sudo", "date", "--utc", "-s", "@" + str(gps_datetime.timestamp())])
        if res.returncode != 0:
            rlog.debug("Radar: Error setting system time")
        else:
            timerui.reset_timer()  # all timers are reset to be on the safe side!
            last_bt_checktime = 0.0  # reset timer


def update_field_if_changed(target_dict, field_name, new_value, changed_flag_dict=None):
    """Update a field if the value changed and mark as changed."""
    if target_dict[field_name] != new_value:
        target_dict[field_name] = new_value
        if changed_flag_dict:
            changed_flag_dict['was_changed'] = True
        return True
    return False


def new_situation(json_str):
    global vertical_max
    global vertical_min

    rlog.log(SITUATION_DEBUG, "New Situation" + json_str)
    sit = json.loads(json_str)
    try:
        situation['last_update'] = time.monotonic()  # monotonic: not affected by setting system time from GPS
        if not situation['connected']:
            situation['connected'] = True
            situation['was_changed'] = True
            ahrs['was_changed'] = True  # connection also relevant for ahrs
            gmeter['was_changed'] = True  # connection also relevant for ahrs
        gps_active = sit['GPSHorizontalAccuracy'] < 999999.00
        if situation['gps_active'] != gps_active:
            situation['gps_active'] = gps_active
            situation['was_changed'] = True
        if not basemode:
            update_field_if_changed(situation, 'course', round(sit['GPSTrueCourse']), situation)
        
        # Update situation fields
        fields_to_update = [
            ('own_altitude', sit['BaroPressureAltitude']),
            ('latitude', sit['GPSLatitude']),
            ('longitude', sit['GPSLongitude']),
            ('gps_quality', sit['GPSFixQuality']),
            ('gps_h_accuracy', sit['GPSHorizontalAccuracy']),
            ('gps_v_accuracy', sit['GPSVerticalAccuracy']),
            ('gps_speed', sit['GPSGroundSpeed']),
            ('gps_altitude', sit['GPSAltitudeMSL'])
        ]
        
        for field_name, new_value in fields_to_update:
            update_field_if_changed(situation, field_name, new_value, situation)

        if sit['BaroSourceType'] == 1 or sit['BaroSourceType'] == 2 or sit['BaroSourceType'] == 3:
            # 1 = BMP280, 2 = OGN device, 3 = NMEA device
            if situation['vertical_speed'] != sit['BaroVerticalSpeed']:
                situation['vertical_speed'] = sit['BaroVerticalSpeed']
                situation['was_changed'] = True
                if situation['vertical_speed'] > vertical_max:
                    vertical_max = situation['vertical_speed']
                if situation['vertical_speed'] < vertical_min:
                    vertical_min = situation['vertical_speed']
            if not situation['baro_valid']:
                situation['baro_valid'] = True
                situation['was_changed'] = True
                vertical_max = 0  # invalidate min/max
                vertical_min = 0
        else:  # no baro (=0) or ADSB estimation (=4), not enough data for vertical speed
            if situation['baro_valid']:
                situation['baro_valid'] = False
                situation['vertical_speed'] = 0.0
                situation['was_changed'] = True
                vertical_max = 0  # invalidate min/max
                vertical_min = 0
        # set system time if not synchronized properly
        if situation['gps_active']:
            if sit['GPSLastFixLocalTime'].split('.')[0] == sit['GPSLastGPSTimeStratuxTime'].split('.')[0]:
                # take GPSTime only if last fix time and last stratux time match (in seconds),
                # sometimes a fix is there, but
                # not yet an update time value from GPS, but the old one is transmitted by stratux
                update_time(sit['GPSTime'])
        # ahrs
        ahrs_fields_to_update = [
            ('pitch', round(sit['AHRSPitch'])),
            ('roll', round(sit['AHRSRoll'])),
            ('heading', round(sit['AHRSGyroHeading'])),
            ('slipskid', round(sit['AHRSSlipSkid'])),
            ('gps_hor_accuracy', round(sit['GPSHorizontalAccuracy']))
        ]
        
        for field_name, new_value in ahrs_fields_to_update:
            update_field_if_changed(ahrs, field_name, new_value, ahrs)
        
        ahrs_flag = bool(sit['AHRSStatus'] & 0x02)
        ahrs_caging = bool(sit['AHRSStatus'] & 0x08)
        update_field_if_changed(ahrs, 'is_caging', ahrs_caging, ahrs)
        update_field_if_changed(ahrs, 'ahrs_sensor', ahrs_flag, ahrs)

        # gmeter updates
        gmeter_fields_to_update = [
            ('current', round(sit['AHRSGLoad'], 2)),
            ('max', round(sit['AHRSGLoadMax'], 2)),
            ('min', round(sit['AHRSGLoadMin'], 2))
        ]
        
        for field_name, new_value in gmeter_fields_to_update:
            update_field_if_changed(gmeter, field_name, new_value, gmeter)

        if simulation_mode:
            sim_data = simulation.read_simulation_data()
            if sim_data is not None:
                if 'gps_speed' in sim_data:
                    situation['gps_speed'] = sim_data['gps_speed']
                if 'own_altitude' in sim_data:
                    situation['own_altitude'] = sim_data['own_altitude']
                gps_active = True

        # automatic time measurement
        new_mode = flighttime.trigger_measurement(gps_active, situation, ahrs, Globals.mode)
        if new_mode != Modes.NO_CHANGE:
            Globals.refresh = True  # trigger refresh of display
            Globals.mode = new_mode  # automatically change to display of flight times, or back

    except KeyError:  # to be safe when stratux changes its message-format
        rlog.log(SITUATION_DEBUG, "KeyError decoding situation:" + json_str)


async def listen_forever(path, name, callback):
    import websockets   # imported lazily, not needed without stratux connection
    rlog.debug(name + " waiting for " + path)
    while True:
        # outer loop restarted every time the connection fails
        rlog.debug(name + " active ...")
        try:
            async with websockets.connect(path, ping_timeout=None, ping_interval=None, close_timeout=2) as ws:
                # stratux does not respond to pings! close timeout set down to get earlier disconnect
                rlog.debug(name + " connected on " + path)
                while True:
                    # listener loop
                    try:
                        message = await asyncio.wait_for(ws.recv(), timeout=CHECK_CONNECTION_TIMEOUT)
                        # message = await ws.recv()
                    except asyncio.TimeoutError:
                        # No situation received or traffic in CHECK_CONNECTION_TIMEOUT seconds, retry to connect
                        # rlog.debug(name + ': TimeOut received waiting for message.')
                        if situation['connected'] is False:  # Probably connection lost
                            rlog.debug(name + ': Watchdog detected connection loss.' +
                                         ' Retrying connect in {} sec '.format(LOST_CONNECTION_TIMEOUT))
                            await asyncio.sleep(LOST_CONNECTION_TIMEOUT)
                            break
                    except websockets.exceptions.ConnectionClosed:
                        rlog.debug(
                            name + ' ConnectionClosed. Retrying connect in {} sec '.format(LOST_CONNECTION_TIMEOUT))
                        await asyncio.sleep(LOST_CONNECTION_TIMEOUT)
                        break
                    except asyncio.CancelledError:
                        rlog.debug(name + " shutting down ... ")
                        raise
                    else:
                        try:
                            callback(message)
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            rlog.debug(name + ': Callback error while processing message. Keeping listener alive.')
                            rlog.debug(f"traceback: {traceback.format_exc()}")
                    await asyncio.sleep(MINIMAL_WAIT_TIME)  # do a minimal wait to let others do their jobs

        except (socket.error, websockets.exceptions.WebSocketException, asyncio.TimeoutError):
            rlog.debug(name + ' WebSocketException. Retrying connection in {} sec '.format(RETRY_TIMEOUT))
            if name == 'SituationHandler' and situation['connected']:
                situation['connected'] = False
                ahrs['was_changed'] = True
                situation['was_changed'] = True
                gmeter['was_changed'] = True
            await asyncio.sleep(RETRY_TIMEOUT)
            continue
        except asyncio.CancelledError:
            rlog.debug(name + " shutting down in connect ... ")
            raise
        finally:
            pass   # no ressource to free, websockets are closed automatically on exit of the context manager


async def user_interface():
    global bt_devices
    global vertical_max
    global vertical_min
    global last_bt_checktime

    try:
        while True:
            await asyncio.sleep(UI_REACTION_TIME)
            if Globals.mode == Modes.RADAR:  # Radar mode
                next_mode, toggle_sound = radarui.user_input(situation['RadarRange'], situation['RadarLimits'])
                if toggle_sound:
                    radarui.sound_on = not radarui.sound_on
                    if radarui.sound_on:
                        radarbluez.speak_sound(radarbluez.radar_sound_on_sound, "Radar sound on")
                    else:
                        radarbluez.stop_sounds()  # immediately stop all sound output and thread clears queue
                        radarbluez.speak_sound(radarbluez.radar_sound_off_sound, "Radar sound off")
                    Globals.refresh = True
            elif Globals.mode == Modes.TIMER:  # Timer mode
                next_mode = timerui.user_input()
            elif Globals.mode == Modes.SHUTDOWN:  # shutdown mode
                next_mode = shutdownui.user_input()
            elif Globals.mode == Modes.AHRS:  # ahrs
                next_mode = ahrsui.user_input()
            elif Globals.mode == Modes.STATUS:  # status
                next_mode = statusui.user_input(extsound_active, bluetooth_active)
            elif Globals.mode == Modes.GMETER:  # gmeter
                next_mode = gmeterui.user_input()
            elif Globals.mode == Modes.COMPASS:  # compass
                next_mode = compassui.user_input()
            elif Globals.mode == Modes.VSI:  # vertical speed indicator
                next_mode, reset_vsi = verticalspeed.user_input()
                if reset_vsi:
                    vertical_max = 0.0
                    vertical_min = 0.0
            elif Globals.mode == Modes.STRATUX_STATUS:  # stratux status
                if not no_stratux:
                    stratuxstatus.start()  # starts status_listener couroutine if not yet running
                next_mode = stratuxstatus.user_input()
                if next_mode != Modes.NO_CHANGE and next_mode != Modes.STRATUX_STATUS:
                    stratuxstatus.stop()  # stops status_listener
            elif Globals.mode == Modes.FLIGHTTIME:  # display flighttimes
                next_mode = flighttime.user_input()
            elif Globals.mode == Modes.COWARNER:  # co warner
                next_mode = cowarner.user_input()
            elif Globals.mode == Modes.SITUATION:  # ground distance
                next_mode, reset_situation = distance.user_input()
                if reset_situation:
                    distance.reset_values(situation)
            elif Globals.mode == Modes.CHECKLIST:  # display checklist
                next_mode = checklist.user_input()
            elif Globals.mode == Modes.COUNTDOWN_DISTANCE:  # display countdown distance
                next_mode, reset_countdown = grounddistance.user_input()
                if reset_countdown:
                    grounddistance.reset_values()
            else:
                next_mode = Modes.NO_CHANGE   # fallback, should never happen

            if next_mode != Modes.NO_CHANGE:
                Globals.refresh = True
                rlog.debug("User Interface: global mode changing from: " + Globals.mode.name + " to " + next_mode.name)
                Globals.mode = next_mode

            current_time = time.time()
            if bluetooth_active and current_time > last_bt_checktime + BLUEZ_CHECK_TIME:
                last_bt_checktime = current_time
                new_devices, devnames = radarbluez.connected_devices()
                if new_devices > 0:
                    rlog.debug("User Interface: Bluetooth " + str(new_devices) + " devices connected.")
                if new_devices != bt_devices:
                    if new_devices > bt_devices:  # new or additional device
                        radarbluez.speak("Radar connected")
                    bt_devices = new_devices
                    Globals.refresh = True
    except asyncio.CancelledError:
        rlog.debug("UI task terminating ...")
        raise
    finally:
        # Loop through and safely close every active gpiozero device
        radarui.shutdown()   # release GPIO


def refresh_display(manual = False):
    global last_auto_refresh

    if not manual and auto_refresh_time == 0:   # no autorefresh option provided, do no automatic refresh
        return
    if not manual and last_auto_refresh == 0:   # first run, only set the time
        last_auto_refresh = time.time()
        return
    if display_control is not None:
        if manual or time.time() - last_auto_refresh > auto_refresh_time:
            last_auto_refresh = time.time()
            display_control.refresh()
            display_control.display()   # show last content
            if not manual:
                rlog.debug("Display driver - Auto Refreshing")


loop_heartbeat = time.monotonic()   # updated by loop_heartbeat_task, checked by loop_monitor thread


async def loop_heartbeat_task():   # shows the loop_monitor thread that the event loop is running
    global loop_heartbeat
    while True:
        loop_heartbeat = time.monotonic()
        await asyncio.sleep(LOOP_HEARTBEAT_TIME)


def loop_monitor(loop_thread_id):   # separate thread: logs the stack of the event loop thread while it is blocked
    reported = False
    while True:
        time.sleep(LOOP_HEARTBEAT_TIME)
        blocked = time.monotonic() - loop_heartbeat
        if blocked > LOOP_LAG_THRESHOLD:
            if not reported:   # one stack per stall, taken while the blocking call is still running
                reported = True
                frame = sys._current_frames().get(loop_thread_id)
                stack = ''.join(traceback.format_stack(frame)) if frame is not None else 'not available'
                rlog.debug(f"LOOP MONITOR: event loop blocked for {blocked:.1f} seconds, currently executing:\n{stack}")
        else:
            reported = False


async def display_and_cutoff():
    global aircraft_changed

    try:
        # startup screen: draw it and wait with asyncio, so websockets, sensors and buttons already run meanwhile
        if ble_address is None:
            startup_host = "No Stratux" if no_stratux else url_host_base
        else:
            startup_host = f"BLE-{ble_address}"
        display_control.startup(RADAR_VERSION, startup_host)
        startup_begin = time.monotonic()
        if args['advanced_collision_detection']:
            # load scipy based kalman filters in a thread while the startup screen is shown, not in the event loop
            await asyncio.to_thread(collisiondetect.preload_filters)
        await asyncio.sleep(max(0.0, STARTUP_SCREEN_TIME - (time.monotonic() - startup_begin)))

        last_pass = time.monotonic()   # end of the previous pass, to measure event loop lag
        while True:
            planned_sleep = MIN_DISPLAY_REFRESH_TIME
            await asyncio.sleep(MIN_DISPLAY_REFRESH_TIME)
            if display_control.is_busy():
                planned_sleep += display_refresh_time / 3
                await asyncio.sleep(display_refresh_time / 3)
                # try it several times to be as fast as possible
            else:
                refresh_display()   # for automatic refresh, if necessary
                if Globals.mode == Modes.RADAR:  # Radar
                    draw_display()
                elif Globals.mode == Modes.TIMER:  # Timer'
                    timerui.draw_timer(display_control, display_refresh_time)
                elif Globals.mode == Modes.SHUTDOWN:  # shutdown
                    shutdownui.draw_shutdown(display_control)
                elif Globals.mode == Modes.REFRESH_RADAR:  # refresh display, only relevant for epaper, mode was radar
                    rlog.debug("Radar: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.RADAR
                elif Globals.mode == Modes.AHRS:  # ahrs'
                    ahrsui.draw_ahrs(display_control, situation['connected'], Globals.refresh or ahrs['was_changed'],
                                     ahrs['pitch'], ahrs['roll'], ahrs['heading'], ahrs['slipskid'],
                                     ahrs['gps_hor_accuracy'], ahrs['ahrs_sensor'], ahrs['is_caging'])
                    ahrs['was_changed'] = False
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_AHRS:  # refresh display, only relevant for epaper, mode was ahrs
                    rlog.debug("AHRS: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.AHRS
                elif Globals.mode == Modes.STATUS:  # status display
                    statusui.draw_status(display_control, bluetooth_active, extsound_active)
                elif Globals.mode == Modes.REFRESH_STATUS:  # refresh display, only relevant for epaper, mode was status
                    rlog.debug("Status: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.STATUS
                elif Globals.mode == Modes.GMETER:  # gmeter display
                    gmeterui.draw_gmeter(display_control, Globals.refresh, situation['connected'], gmeter)
                    gmeter['was_changed'] = False
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_GMETER:  # refresh display, only relevant for epaper, mode was gmeter
                    rlog.debug("Gmeter: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.GMETER
                elif Globals.mode == Modes.COMPASS:  # compass display
                    compassui.draw_compass(display_control, situation['was_changed'] or Globals.refresh, situation['connected'],
                                           situation['course'])
                    situation['was_changed'] = False
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_COMPASS:  # refresh display, only relevant for epaper, mode was compass
                    rlog.debug("Compass: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.COMPASS
                elif Globals.mode == Modes.VSI:  # vsi display
                    verticalspeed.draw_vsi(display_control, situation['was_changed'] or Globals.refresh,
                                           situation['connected'], situation['vertical_speed'],
                                           situation['own_altitude'], situation['gps_speed'],
                                           situation['course'], situation['gps_altitude'], vertical_max, vertical_min,
                                           situation['gps_active'],
                                           situation['baro_valid'])
                    situation['was_changed'] = False
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_VSI:  # refresh display, only relevant for epaper, mode was vsi
                    rlog.debug("VSI: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.VSI
                elif Globals.mode == Modes.STRATUX_STATUS:  # stratux_status display
                    stratuxstatus.draw_status(display_control, Globals.refresh, situation['connected'],
                                              situation['own_altitude'], situation['gps_altitude'],
                                              situation['gps_quality'])
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_STRATUX_STATUS:  # refresh display, only relevant for epaper, mode was stratux_status
                    rlog.debug("StratusStatus: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.STRATUX_STATUS
                elif Globals.mode == Modes.FLIGHTTIME:  # display flight time
                    flighttime.draw_flighttime(display_control, Globals.refresh)
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_FLIGHTTIME:  # refresh display, only relevant for epaper, mode was flighttime
                    rlog.debug("StratusStatus: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.FLIGHTTIME
                elif Globals.mode == Modes.COWARNER:  # co-warner
                    cowarner.draw_cowarner(display_control, Globals.refresh)
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_CO_WARNER:  # refresh display, only relevant for epaper, mode was co-warner
                    rlog.debug("CO-Warner: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.COWARNER
                elif Globals.mode == Modes.SITUATION:  # situation
                    distance.draw_distance(display_control, situation['was_changed'] or Globals.refresh,
                                           situation['connected'], situation, ahrs)
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_SITUATION:  # refresh display, only relevant for epaper, mode was situation
                    rlog.debug("Situation: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.SITUATION
                elif Globals.mode == Modes.CHECKLIST:  # checklist
                    checklist.draw_checklist(display_control, Globals.refresh)
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_CHECKLIST:  # refresh display, only relevant for epaper, mode was checklist
                    rlog.debug("Checklist: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.CHECKLIST
                elif Globals.mode == Modes.COUNTDOWN_DISTANCE:  # Full screen distance
                    distance.draw_countdown_distance(display_control, situation)
                    Globals.refresh = False
                elif Globals.mode == Modes.REFRESH_COUNTDOWN_DISTANCE:  # refresh display, only relevant for epaper, mode was countdown distance
                    rlog.debug("Countdown Distance: Display driver - Refreshing")
                    refresh_display(manual=True)
                    Globals.mode = Modes.COUNTDOWN_DISTANCE

            clear_aircraft_list()
            # remove aircraft not updated for a while as well as position and speed data of aircraft

            to_delete = []
            cutoff = time.time() - RADAR_CUTOFF
            for icao, ac in all_ac.items():
                if ac['last_contact_timestamp'] < cutoff:
                    rlog.log(AIRCRAFT_DEBUG, "Cutting of " + hex(icao))
                    to_delete.append(icao)
                    aircraft_changed = True
            for i in to_delete:
                del all_ac[i]
            update_collision_indication()   # release indication if RA/TA traffic was removed

            # loop lag: time of this pass beyond the planned sleeps, i.e. the event loop was blocked
            # (by this task, e.g. an e-paper refresh, or by any other task during the sleeps)
            now = time.monotonic()
            loop_lag = now - last_pass - planned_sleep
            last_pass = now
            loop_blocked = loop_lag > LOOP_LAG_THRESHOLD
            if loop_blocked:
                rlog.debug(f"LOOP LAG: event loop blocked for {loop_lag:.1f} seconds (mode {Globals.mode})")

            # watchdog
            # if the loop was blocked, buffered situation messages could not be processed yet, so skip this pass
            # to avoid a false "no connection"; the next pass (0.1 secs later) checks again
            situation_age = now - situation['last_update']
            if situation_age > WATCHDOG_MAX_TIMER or (situation_age > WATCHDOG_TIMER and not loop_blocked):
                if situation['connected']:
                    situation['connected'] = False
                    situation['was_changed'] = True
                    ahrs['was_changed'] = True
                    gmeter['was_changed'] = True
                    rlog.debug(f"WATCHDOG: No situation update received in {situation_age:.1f} seconds")
    except asyncio.CancelledError:
        rlog.debug("Display task terminating ...")
        raise
    finally:
        rlog.debug("CleanUp Display ...")
        display_control.cleanup()  # cleanup display on exit


async def coroutines():
    try:
        tasks = []
        if ble_address is not None:
            import ble
            tasks.append(asyncio.create_task(ble.listen_to_ble(), name="BLEHandler"))
        elif not no_stratux:
            tasks.extend([
                asyncio.create_task(listen_forever(url_radar_ws, "TrafficHandler", new_traffic), name="TrafficHandler"),
                asyncio.create_task(listen_forever(url_situation_ws, "SituationHandler", new_situation), name="SituationHandler"),
            ])
        if aircraft_simulation is not None:
            tasks.append(asyncio.create_task(
                airsimulation.sim_handler(aircraft_simulation, new_traffic, new_situation), name="AirSimHandler"))
        dis_cutoff = asyncio.create_task(display_and_cutoff(), name="DisplayHandler")
        sensor_reader = asyncio.create_task(cowarner.read_sensors(), name="SensorReader")
        ground_sensor_reader = asyncio.create_task(grounddistance.read_ground_sensor(), name="GroundDistanceReader")
        u_interface = asyncio.create_task(user_interface(), name="UserInterface")
        heartbeat = asyncio.create_task(loop_heartbeat_task(), name="LoopHeartbeat")
        threading.Thread(target=loop_monitor, args=(threading.get_ident(),), name="LoopMonitor",
                         daemon=True).start()   # daemon: ends with the process, no cleanup needed
        tasks.extend([dis_cutoff, u_interface, sensor_reader, ground_sensor_reader, heartbeat])
        await asyncio.gather(*tasks)
        # With python 3.11 a TaskGroup could be used to ensure theat coroutine exceptions are propagated to main task
    except asyncio.CancelledError:
        rlog.debug("Coroutines cancelled")
        raise
    finally:
        pass   # no special cleanup necessary, all tasks are cancelled in quit_gracefully

def initialize_ui_components():
    """Initialize UI components and related services."""
    if not radarui.init(url_settings_set, button_api_active, ble_address):
        rlog.debug("GPIO Error, is  another radar process running? Terminating.")
        return False
    
    shutdownui.init(url_shutdown, url_reboot)
    timerui.init(global_config)
    ahrsui.init(url_calibrate, url_caging)
    statusui.init(CONFIG_FILE, url_status_get, url_host_base, display_refresh_time)
    gmeterui.init(url_gmeter_reset)
    stratuxstatus.init(url_status_ws, url_settings_get, url_settings_set)
    flighttime.init(measure_flighttime, SAVED_FLIGHTS)
    checklist.init(xml_checklist)
    if ble_address is not None:
        import ble   # imported lazily, only needed with option -ble
        ble.init(ble_address, situation)
    return True


def setup_event_handlers():
    """Register radar callbacks in the neutral dispatcher."""
    if not no_stratux or ble_address is not None:
        dispatcher.register_traffic_handler(new_traffic)
        dispatcher.register_situation_handler(new_situation)
    dispatcher.register_shutdown_handler(quit_gracefully)


def initialize_audio_system():
    """Initialize audio system and prepare sounds."""
    global extsound_active, bluetooth_active
    
    extsound_active, bluetooth_active = radarbluez.sound_init(global_config, bluetooth, sound_mixer)


def initialize_sensors_and_simulation():
    """Initialize sensor systems and simulation."""
    cowarner.init(co_warner_activated, global_config, SITUATION_DEBUG, co_indication, co_simulation_mode, co_i2c_0)
    grounddistance.init(grounddistance_activated, SAVED_STATISTICS, SITUATION_DEBUG,
                        groundbeep, countdown, gear_indication, situation, simulation_mode,
                        grounddistance_fallback_cm, grounddistance_fixed_cm)
    simulation.init(simulation_mode)
    if resol_adv_indication or traffic_adv_indication:
        radarbuttons.init_collision_indicator(resol_adv_indication, traffic_adv_indication)


def main():
    global max_pixel, zerox, zeroy, display_refresh_time
    print("Stratux Radar Display " + RADAR_VERSION + " running ...")
    setup_event_handlers()
    # Initialize UI components
    if not initialize_ui_components():
        return 1
    # Initialize audio system
    initialize_audio_system()
    # Initialize display
    display_control.reset16 = args.get('reset16', False)
    max_pixel, zerox, zeroy, display_refresh_time = display_control.init(fullcircle, args.get('dark', False))
    # Initialize sensors and simulation
    initialize_sensors_and_simulation()
    rlog.debug(f"Initialization finished. Global config {global_config}")
    # startup screen is shown by display_and_cutoff() without blocking the event loop
    try:
        asyncio.run(coroutines())
    except asyncio.CancelledError:
        rlog.debug("Main cancelled")
        raise
    finally:
        rlog.debug("Main exiting ...")


def quit_gracefully(*argus):
    print("Keyboard interrupt or shutdown. Quit gracefully ...")
    dispatcher.clear_handlers()
    try:
        tasks = asyncio.all_tasks()
        for ta in tasks:
            ta.cancel()
        # wait for all tasks to finish to make sure all resources are released properly
        asyncio.get_event_loop().run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
    except (RuntimeError, AttributeError, asyncio.CancelledError):
        pass
    radarbluez.sound_terminate()
    cowarner.shutdown()  # release GPIO
    radarbuttons.release_collision_indicator()  # release RA/TA GPIOs


def radar_excepthook(exc_type, exc_value, exc_traceback):
    syslog.openlog("stratux-radar-display", syslog.LOG_PID, syslog.LOG_USER)
    # log file will be stored under /var/log/user.log
    syslog.syslog(syslog.LOG_ERR, f"Uncaught exception: {exc_type.__name__}: {exc_value}")
    stack_trace = traceback.format_exception(exc_type, exc_value, exc_traceback)
    for line in stack_trace:
        syslog.syslog(syslog.LOG_ERR, line.strip())
    syslog.closelog()
    # for interactive mode give some output
    print(f"Uncaught exception: {exc_type.__name__}: {exc_value}")
    for line in stack_trace:
        print(line.strip())


if __name__ == "__main__":
    # set uncaught exception logging to /var/log/messages/user
    sys.excepthook = radar_excepthook
    shutdownui.clear_lingering_radar()
    # parse arguments for different configurations
    ap = argparse.ArgumentParser(description='Stratux radar display')
    arguments.add(ap)
    args = vars(ap.parse_args())
    # set up logging
    if args['verbose'] == 0:
        rlog.setLevel(logging.INFO)
    elif args['verbose'] == 1:
        rlog.setLevel(logging.DEBUG)  # log events without situation and aircraft
    elif args['verbose'] == 2:
        rlog.setLevel(COLLISION_DEBUG)  # log collision detection
    elif args['verbose'] == 3:
        rlog.setLevel(AIRCRAFT_DEBUG)  # log including situation messages
    else:
        rlog.setLevel(SITUATION_DEBUG)  # log including situation messages
    if args['logfile']:  # set a log file
        log_dir = Path(arguments.FULL_LOG_DIR)
        log_dir.mkdir(parents=True, exist_ok=True)  # Create directory and parents for log file if they don't exist
        loghandler = RotatingFileHandler(filename=arguments.FULL_LOG_FILE, mode='a', encoding="utf-8",
                                                          maxBytes=10 * 1024 * 1024, backupCount=5)
        formatter = logging.Formatter('%(asctime)-15s > %(message)s')
        loghandler.setFormatter(formatter)
        rlog.addHandler(loghandler)

    rlog.debug("\n\n")
    rlog.debug(f"Stratux-Radar-Display started.\nArgs: {args}")
    url_host_base = args['connect']
    no_stratux = args['nostratux'] or args['ble'] is not None
    try:
        display_control_module = importlib.import_module('displays.' + args['device'] + '.controller')
        display_control = display_control_module.radar_display  # inherited instance of GenericDisplay in imported module
    except ModuleNotFoundError:
        print("Error: Controller for device '{0}' not found. Aborting. ".format(args['device']))
        syslog.syslog(syslog.LOG_ERR, "Error: Controller for device '{0}' not found. Aborting. ".format(args['device']))
        sys.exit(1)
    bluetooth = args['bluetooth']
    basemode = args['north']
    fullcircle = args['fullcircle']
    measure_flighttime = not args['noflighttime']
    co_warner_activated = not args['nocowarner']
    co_indication = args['coindicate']
    co_i2c_0 = args['coi2c0']
    grounddistance_activated = args['grounddistance']
    grounddistance_fallback_cm = args['fallback_distance']
    grounddistance_fixed_cm = args['fixeddistance']
    groundbeep = args['groundbeep']
    countdown = args['countdown']
    gear_indication = args['gearindicate']
    resol_adv_indication = args['resoladv']
    traffic_adv_indication = args['trafficadv']
    simulation_mode = args['simulation']
    co_simulation_mode = args['cosimulation']
    button_api_active = args['buttonapi']
    xml_checklist = args['checklist']
    sound_mixer = args['mixer']
    auto_refresh_time = args['refresh']
    radarmodes.parse_modes(args['displaymodes'])
    Globals.mode = radarmodes.first_mode_sequence()
    global_config['display_tail'] = args['registration']  # display registration if set
    global_config['distance_warnings'] = args['speakdistance']  # display registration if set
    global_config['sound_volume'] = args['extsound']  # 0 if not enabled
    if global_config['sound_volume'] < 0 or global_config['sound_volume'] > 100:
        global_config['sound_volume'] = 50  # set to a medium value if strange number used
    # used for welcome message only: True in real standalone mode, BLE counts as a radar connection
    global_config['nostratux'] = args['nostratux'] and args['ble'] is None
    global_config['grounddistance'] = grounddistance_activated   # used for welcome message only
    aircraft_simulation = args['aircraftsim']  # set to None if parameter is not set
    ble_address = args['ble']

    # check config file, if existent use config from there
    saved_config = statusui.read_config(CONFIG_FILE)
    rlog.debug(f"Saved config read: {saved_config}")
    if saved_config is not None:
        if 'CO_warner_R0' in saved_config:
            global_config['CO_warner_R0'] = saved_config['CO_warner_R0']
    if not no_stratux:
        url_situation_ws = "ws://" + url_host_base + "/situation"
        url_radar_ws = "ws://" + url_host_base + "/radar"
        url_status_ws = "ws://" + url_host_base + "/status"
        url_shutdown = "http://" + url_host_base + "/shutdown"
        url_reboot = "http://" + url_host_base + "/reboot"
        url_settings_set = "http://" + url_host_base + "/setSettings"
        url_settings_get = "http://" + url_host_base + "/getSettings"
        url_gmeter_reset = "http://" + url_host_base + "/resetGMeter"
        url_status_get = "http://" + url_host_base + "/getStatus"
        url_status_set = "http://" + url_host_base + "/setStatus"
        url_caging = "http://" + url_host_base + "/cageAHRS"
        url_calibrate = "http://" + url_host_base + "/calibrateAHRS"

    try:
        signal.signal(signal.SIGTERM, quit_gracefully)  # shutdown initiated e.g. by stratux shutdown
        main()
    except (KeyboardInterrupt, CancelledError):
        quit_gracefully()
        sys.exit(0)