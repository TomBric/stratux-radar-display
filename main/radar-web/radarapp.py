#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PYTHON_ARGCOMPLETE_OK
#
# BSD 3-Clause License
# Copyright (c) 2024, Thomas Breitbach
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

import argparse
import logging
import signal
import threading
# add parent path to syspath
import sys
import os
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import arguments
import alsaaudio
import subprocess
import ipaddress
import asyncio
import re
import shlex
from werkzeug.utils import secure_filename
import xmltodict
import ble

from flask import Flask, render_template, request, flash, redirect, url_for, send_from_directory
from markupsafe import Markup
from flask_wtf import FlaskForm, CSRFProtect
from flask_wtf.file import FileField
from wtforms.validators import Length, Regexp, NumberRange, ValidationError
from wtforms.fields import FloatField, IntegerField, RadioField, StringField, SubmitField
from flask_bootstrap import Bootstrap5, SwitchField

RADAR_WEB_VERSION = "1.2"
START_RADAR_FILE = "../../image/stratux_radar.sh"
RADAR_COMMAND = "radar.py"       # command line to search in start_radar.sh
RADARAPP_COMMAND = "radarapp.py"  # command line to search in start_radar.sh
REBOOT_TIMEOUT = 5    # time to wait till reboot is triggered after input
MAX_SEQUENCE = 99   # maximum value accepted as sequence of modes
MAX_CHECKLIST_SIZE = 256 * 1024  # max size of checklist, set to 256K
BLE_ADDRESS_PATTERN = r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$'
BLE_ADDRESS_RE = re.compile(BLE_ADDRESS_PATTERN)
DEFAULT_IP_DIRECT_ON_STRATUX = "127.0.0.1"
# IP address of stratux when running on stratux. The field is not rendered in stratux-mode,
# so it has to be set explicitly after each request

stratux_mode = False  # if this mode is True (--stratux) start configuration for radar directly on stratux
app = Flask(__name__)
app.secret_key = 'radar-web-51Hgfw'

# set default button sytle and size, will be overwritten by macro parameters
app.config['BOOTSTRAP_SERVE_LOCAL'] = True      # use local instances of css etc.
app.config['BOOTSTRAP_USE_MINIFIED'] = True
app.config['BOOTSTRAP_BTN_STYLE'] = 'primary'
app.config['BOOTSTRAP_BTN_SIZE'] = 'md'
# define max download file, is used for checklist, maximum length set to 256 K
app.config['MAX_CONTENT_LENGTH'] = MAX_CHECKLIST_SIZE
# app.config['UPLOAD_FOLDER'] =

bootstrap = Bootstrap5(app)
csrf = CSRFProtect(app)

rlog = None  # radar specific logger
watchdog = None  # watchdog to shut dow
ble_scan_results = []
ble_scan_timed_out = False

class Watchdog:
    def __init__(self, timeout=180):
        self.timeout = timeout
        self._t = None

    @staticmethod
    def do_expire():
        rlog.debug('radar-web: watchdog timeout expired! Stopping flask-app. ')
        os.kill(os.getpid(),signal.SIGINT)

    def _expire(self):
        rlog.debug('radar-web: watchdog timeout expired! ')
        self.do_expire()

    def start(self):
        if self.timeout > 0 and self._t is None:
            self._t = threading.Timer(self.timeout, self._expire)
            self._t.start()

    def stop(self):
        if self._t is not None:
            self._t.cancel()
            self._t = None

    def refresh(self):
        if self._t is not None:
             self.stop()
             self.start()

    def new_timeout(self, timeout):
        self.stop()
        self.timeout = timeout
        self.start()


def logging_init():
    global rlog
    logging.basicConfig(level=logging.INFO, format='%(asctime)-15s > %(message)s')
    rlog = logging.getLogger('stratux-radar-web-log')

class ChecklistForm(FlaskForm):
    upload_file = FileField('Select file')
    filename = StringField(f'Store as    (in "{arguments.FULL_CONFIG_DIR}")', default=arguments.DEFAULT_CHECKLIST)
    upload = SubmitField('Upload File')
    exit = SubmitField('Back to configuration')

class DisplayLogForm(FlaskForm):
    exit = SubmitField('Back to configuration')
    reload = SubmitField('Reload Log File')

class RadarForm(FlaskForm):

    connection_mode = RadioField('Connection type',
                                 choices=[('stratux', 'Stratux WiFi connection'),
                                          ('ble', 'Flarm NMEA via BLE'),
                                          ('standalone', 'standalone without stratux connection')],
                                 default='stratux')
    stratux_ip = StringField('IP address of Stratux', default='192.168.10.1')
    ble_address = StringField('BLE device address', default='', validators=[
        Length(max=17),
        Regexp(r'^$|' + BLE_ADDRESS_PATTERN,
               message='BLE address must look like 00:11:22:33:44:55')
    ])
    scan_ble_devices = SubmitField('Search BLE devices')
    ble_device_choice = RadioField('Found BLE devices', choices=[], validate_choice=False)
    display = RadioField('Display type to use',choices=[('NoDisplay', 'No display'),
            ('Oled_1in5', 'Oled 1.5 inch'), ('Epaper_1in54', 'Epaper display 1.54 inch'),
            ('Epaper_3in7', 'Epaper display 3.7 inch'), ('Epaper_3in7_Round', 'Epaper display 3.7 inch - Round front'),
            ('ST7789', 'ST7789 controller based displays 240x320px')  ], default='Epaper_3in7')

    radar = SwitchField('Radar', description=' ', default=True)
    radar_seq = IntegerField('', default=1, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    timer = SwitchField('Timer', default=True)
    timer_seq = IntegerField('', default=2, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    ahrs = SwitchField('Artificial horizon', default=True)
    ahrs_seq = IntegerField('', default=3, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    gmeter = SwitchField('G-Meter', default=True)
    gmeter_seq = IntegerField('', default=4, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    compass = SwitchField('GPS based compass', default=True)
    compass_seq = IntegerField('', default=5, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    vspeed = SwitchField('Vertical speed', default=True)
    vspeed_seq = IntegerField('', default=6, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    cowarner = SwitchField('CO warner', default=False)
    cowarner_seq = IntegerField('', default=7, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    flogs = SwitchField('Flight logs', default=True)
    flogs_seq = IntegerField('', default=8, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    gps_dist = SwitchField('GPS distance measuring', default=False)
    gps_dist_seq = IntegerField('', default=9, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    status = SwitchField('Display status', default=True)
    status_seq = IntegerField('', default=10, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    stratux = SwitchField('Stratux status', default=True)
    stratux_seq = IntegerField('', default=11, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    checklist = SwitchField('Checklists', default=False)
    checklist_seq = IntegerField('', default=12, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    grounddistance = SwitchField('Grounddistance', default=False)
    grounddistance_seq = IntegerField('', default=13, validators=[NumberRange(min=1, max=MAX_SEQUENCE)])
    checklist_filename = StringField(f'Local checklist file (in "{arguments.FULL_CONFIG_DIR}")',
                                     default=arguments.DEFAULT_CHECKLIST)
    download_checklist = SubmitField('Download checklist')
    upload_checklist = SubmitField('Upload a checklist')

    #traffic options
    registration = SwitchField('Display call sign', default=True)
    ground_mode = SwitchField('Ground mode, north always up', default=False)
    full_circle = SwitchField('Full circle on epaper 3.7 or ST7789', default=False)

    # sound options
    bluetooth = SwitchField('Bluetooth sound', default=False)
    external_sound = SwitchField('External sound output', default=False)
    sound_volume = IntegerField('Sound volume in %', default=100, validators=[NumberRange(min=0, max=100)])
    mixername = StringField("Specify 'other' mixer name", default = 'Speaker', validators=[Length(1, 40)])
    speakdistance = SwitchField('Speak distance to target', default=False)

    # web options
    webtimeout = RadioField('Configuration shutdown',
                             choices=[ ('0', 'never shutdown'), ('10', 'after 10 mins inactivity'),('3', 'after 3 mins inactivity'),
                                      ('1', 'after 1 min inactivity'), ('-1', 'disable web server configuration'),], default='10')


    save_restart = SubmitField('Save and reboot radar')
    save = SubmitField('Save configuration only')
    restart = SubmitField('Reboot radar only')

    # special options
    no_cowarner = SwitchField('Suppress activation of co sensor', default=False)
    coindicate = SwitchField('Indicate CO warning on GPIO16', default = False)
    coi2c0 = SwitchField('Use I2C bus 0 for CO sensor (GPIO 0 and GPIO 1)', default = False)
    no_flighttime = SwitchField('Suppress detection and display of flighttime', default=False)
    advanced_collision_detection = SwitchField('Advanced collision detection', default=False)
    resoladv = SwitchField('Indicate RA traffic on GPIO5 (low active)', default=False)
    trafficadv = SwitchField('Indicate TA traffic on GPIO6 (low active)', default=False)
    autorefresh = RadioField('E-paper display autorefresh cycle',
                            choices=[('0', 'no automatic refresh (recommended)'), ('300', 'after 5 mins'),
                                     ('600', 'after 10 mins'),
                                     ('1800', 'after 30 mins'), ],
                            default='0')

    #ground-distance options
    groundsensor = SwitchField('Activate ground sensor via UART', default=False)
    ground_distance_mode = RadioField('Ground distance calibration',
                                      choices=[('measure', 'Measure distance at boot with fallback distance'),
                                               ('fixed', 'Fixed distance')], default='measure')
    fallback_ground_distance = FloatField('Fallback ground distance [cm]', default=50.0,
                                          render_kw={'min': arguments.GROUND_DISTANCE_MIN_CM,
                                                     'max': arguments.GROUND_DISTANCE_MAX_CM, 'step': 'any'})
    fixed_ground_distance = FloatField('Fixed ground distance [cm]', default=50.0,
                                       render_kw={'min': arguments.GROUND_DISTANCE_MIN_CM,
                                                  'max': arguments.GROUND_DISTANCE_MAX_CM, 'step': 'any'})
    groundbeep = SwitchField('Indicate ground distance via sound', default=False)
    countdown = SwitchField('Indicate ground distance via countdown screen', default=False)
    gearindicate = SwitchField('Speak gear warning (GPIO19)', default=False)
    darkmode = SwitchField('Enable dark mode', default=False)
    reset16pin = SwitchField('Epaper: Use Pin 16 for RST instead of Pin 11', default=False)
    all_mixers = RadioField('Select detected devices/mixers', choices=[('other', 'Other')], default='other')
    # logging options
    logging=SwitchField('Enable logging of radar for debugging', default=False)
    display_log = SubmitField('Display log')


    def __init__(self, detected_mixers, on_stratux = False):   # detected mixers is a list of (device, mixername) tuples
        FlaskForm.__init__(self)
        options = [(t[1],t[0]+'/'+t[1]) for t in detected_mixers]
        self.all_mixers.choices += options
        if on_stratux:
            self.stratux_ip.data = DEFAULT_IP_DIRECT_ON_STRATUX

    def validate_ble_address(self, field):
        if self.connection_mode.data != 'ble':
            return
        ble_address = (field.data or '').strip()
        if len(ble_address) == 0:
            selected_choice = (self.ble_device_choice.data or '').strip()
            known_choices = self.ble_device_choice.choices or []
            is_known_choice = any(len(choice) > 0 and choice[0] == selected_choice for choice in known_choices)
            if is_known_choice and BLE_ADDRESS_RE.fullmatch(selected_choice):
                ble_address = selected_choice
                field.data = ble_address
                return
            raise ValidationError('BLE device address is required when FLARM NMEA via BLE is enabled.')

    def validate_stratux_ip(self, field):
        if self.connection_mode.data != 'stratux':
            return
        value = (field.data or '').strip()
        if len(value) == 0:
            raise ValidationError('IP address of Stratux is required when Stratux Wifi connection is enabled.')
        try:
            ipaddress.ip_address(value)
        except ValueError:
            raise ValidationError('Please enter a valid IP address for Stratux.')

    def validate_fallback_ground_distance(self, field):
        if self.groundsensor.data and self.ground_distance_mode.data == 'measure':
            self.validate_ground_distance(field)

    def validate_fixed_ground_distance(self, field):
        if self.groundsensor.data and self.ground_distance_mode.data == 'fixed':
            self.validate_ground_distance(field)

    @staticmethod
    def validate_ground_distance(field):
        if field.data is None:
            raise ValidationError('Enter a ground distance in cm.')
        try:   # same validation as radar.py uses for -fd/-fb, so the form never saves a value radar.py rejects
            arguments.ground_distance_cm(field.data)
        except argparse.ArgumentTypeError as error:
            raise ValidationError(str(error))


def cards_and_mixers():  # returns a list of (cardname, mixer) tuples, called from radar_app
    retvalue = []
    try:
        for cardno in alsaaudio.card_indexes():
            kwargs = {'cardindex': cardno}
            for m in alsaaudio.mixers(**kwargs):
                retvalue.append((alsaaudio.card_name(cardno)[0], m))
    except alsaaudio.ALSAAudioError as e:
        rlog.debug(f"ALSAAudioError retrieving cards and mixers: {e}")
    rlog.debug(f"Available Mixers: {retvalue} ")
    return retvalue


def update_ble_device_choices(radar_form):
    choices = []
    for device in ble_scan_results:
        address = device.get('address', '')
        name = device.get('name', f'Unknown ({address})')
        if len(address) > 0:
            choices.append((address, f"{name} - {address}"))
    radar_form.ble_device_choice.choices = choices
    ble_address = radar_form.ble_address.data or ''
    if ble_address in dict(choices):
        radar_form.ble_device_choice.data = ble_address
    elif len(choices) > 0:
        radar_form.ble_device_choice.data = choices[0][0]
        if len(ble_address.strip()) == 0:
            radar_form.ble_address.data = choices[0][0]


def scan_ble_devices():
    global ble_scan_results
    global ble_scan_timed_out
    try:
        scan_result = asyncio.run(ble.search_ble())
        ble_scan_results = scan_result.get('devices', [])
        ble_scan_timed_out = scan_result.get('timed_out', False)
        rlog.debug(f'BLE scan returned devices: {ble_scan_results}')
        return ble_scan_results, ble_scan_timed_out
    except Exception as e:
        rlog.debug(f'BLE scan failed: {e}')
        ble_scan_results = []
        ble_scan_timed_out = False
        return [], False


def read_options_in_file(file_path, word):
    try:
        with open(file_path, 'r') as fp:
            for line in fp:
                if not line.lstrip().startswith('#') and word in line:
                    w_index = line.find(word)
                    radar_arguments = line[w_index + len(word):].strip()
                    if radar_arguments.endswith('&'):
                        radar_arguments = radar_arguments[:-1].rstrip()
                    break
            else:
                rlog.error(f'Radar-app: {word} not found in {file_path}')
                return None
    except FileNotFoundError:
        rlog.debug(f'Radar-app: {file_path} not found!')
        return
    except Exception as e:
        rlog.debug(f'Radar-app: Error {e} reading {file_path}')
        return
    return radar_arguments

def modify_line_in_file(file_path, word, new_text):    # search word in file and replace after word with new_text
    try:
        with open(file_path, 'r') as file:
            lines = file.readlines()
        if not any(not line.lstrip().startswith('#') and word in line for line in lines):
            rlog.error(f'Radar-app: {word} not found in {file_path}')
            return False
        with open(file_path, 'w') as file:
            for line in lines:
                if not line.lstrip().startswith('#') and word in line:
                    word_index = line.find(word)
                    suffix = " &" if line.rstrip().endswith('&') else ""
                    new_line = line[:word_index + len(word)] + " " + new_text + suffix + "\n"
                    file.write(new_line)
                else:
                    file.write(line)
            file.flush()  # Ensure data is written to disk immediately
        return True
    except FileNotFoundError:
        rlog.debug(f'Radar-app: {file_path} not found!')
        return False
    except Exception as e:
        rlog.debug(f'Radar-app: Error {e} modifying {file_path}')
        return False


def find_line_in_file(file_path, word):
    try:
        with open(file_path, 'r') as file:
            lines = file.readlines()
    except FileNotFoundError:
        rlog.debug(f'Radar-app: {file_path} not found!')
    except Exception as e:
        rlog.debug(f'Radar-app: Error {e} modifying {file_path}')
    for line in lines:
        if word in line:
            return line
    return None

modes = { 'R': 'radar', 'T': 'timer', 'A': 'ahrs', 'D': 'status', 'G': 'gmeter','K': 'compass','V': 'vspeed',
        'S': 'stratux', 'I': 'flogs', 'C': 'cowarner', 'M': 'gps_dist', 'L': 'checklist', 'W': 'grounddistance'}

def parsemodes(options, radarform):
    rlog.debug(f'parsing options: {options}')
    for att in modes.values():     # set default to false
        getattr(radarform, att).data = False
        getattr(radarform, att + '_seq').data = 1   # preset if later on this is selected
    sequence = 1
    for c in options:
        att = modes.get(c)
        if att is not None:
            getattr(radarform, att).data = True
            getattr(radarform, att + '_seq').data = sequence
            sequence += 1

def read_arguments(rf):
    options = read_options_in_file(START_RADAR_FILE, RADAR_COMMAND)
    if options is None:
        rlog.debug(f'Error reading options from "{START_RADAR_FILE}"')
        return
    rlog.debug(f'radar_arguments read from "{START_RADAR_FILE}": {options}')
    radar_ap = argparse.ArgumentParser(description='Stratux options', exit_on_error=False)
    arguments.add(radar_ap)
    try:
        args = vars(radar_ap.parse_args(shlex.split(options)))
    except (SystemExit, argparse.ArgumentError, argparse.ArgumentTypeError, ValueError) as e:
        rlog.debug(f'Error parsing radar arguments in "{START_RADAR_FILE}": {type(e)}')
        return
    rf.display.data = args['device']
    rf.stratux_ip.data = args['connect']
    if args['ble'] is not None:
        rf.connection_mode.data = 'ble'
    elif args['nostratux']:
        rf.connection_mode.data = 'standalone'
    else:
        rf.connection_mode.data = 'stratux'
    rf.ble_address.data = '' if args['ble'] is None else args['ble']
    rf.display.data = args['device']

    # radar options
    rf.ground_mode.data = args['north']
    rf.full_circle.data = args['fullcircle']
    rf.registration.data = args['registration']

    # sound options
    rf.bluetooth.data = args['bluetooth']
    rf.sound_volume.data = args['extsound']
    if rf.sound_volume.data < 0 or rf.sound_volume.data > 100:
        rf.sound_volume.data = 50
    rf.external_sound.data = args['extsound'] > 0
    rf.mixername.data = args['mixer']
    rf.speakdistance.data = args['speakdistance']
    # ground-options
    rf.groundsensor.data = args['grounddistance']
    fixed_option = args['fixeddistance']
    fallback_option = args['fallback_distance']
    if fixed_option is not None:
        rf.ground_distance_mode.data = 'fixed'
        rf.fixed_ground_distance.data = fixed_option
    else:
        rf.ground_distance_mode.data = 'measure'
    if isinstance(fallback_option, (int, float)) and fallback_option >= 0.0:
        rf.fallback_ground_distance.data = float(fallback_option)
    rf.groundbeep.data = args['groundbeep']
    rf.countdown.data = args['countdown']
    rf.gearindicate.data = args['gearindicate']
    if args['dark'] is True:
        rf.darkmode.data = True
    if args['reset16'] is True:
        rf.reset16pin.data = True
    # special options
    rf.no_cowarner.data = args['nocowarner']
    rf.coindicate.data = args['coindicate']
    rf.coi2c0.data = args['coi2c0']
    rf.no_flighttime.data = args['noflighttime']
    rf.advanced_collision_detection.data = args['advanced_collision_detection']
    rf.resoladv.data = args['resoladv']
    rf.trafficadv.data = args['trafficadv']
    rf.checklist_filename.data = args['checklist']
    if args['refresh'] is not None:
        rf.autorefresh.data = str(args['refresh'])
    if args['verbose'] is not None and args['verbose'] > 0:   # configurable is only logging with level 1
        rf.logging.data = True

    rlog.debug(f'RadarForm Autorefresh: {rf.autorefresh.data}')
    rlog.debug(f'RadarForm IP: {rf.stratux_ip.data}')

    parsemodes(args['displaymodes'], rf)

def read_app_arguments(rf):
    options = read_options_in_file(START_RADAR_FILE, RADARAPP_COMMAND)
    if options is None:
        rlog.debug(f'Error reading options from "{START_RADAR_FILE}"')
        return
    rlog.debug(f'radarapp_arguments read from "{START_RADAR_FILE}": {options}')
    try:
        app_args = vars(ap.parse_args(shlex.split(options)))
    except (SystemExit, argparse.ArgumentError, argparse.ArgumentTypeError, ValueError) as e:
        rlog.debug(f'Error parsing radar-app arguments in "{START_RADAR_FILE}": {type(e)}')
        return
    rf.webtimeout.data = str(app_args['timer'])
    rlog.debug(f'Read web timeout of {rf.webtimeout.data} mins')

def app_option_string(radarform):
        option = '--stratux' if stratux_mode else ''
        return f'{option} -t {radarform.webtimeout.data}'

def build_mode_string(radarform):
    res = ''
    modestring = ''
    skip_modes = set()
    if radarform.connection_mode.data != 'stratux':
        skip_modes = {'D', 'S'}
    for i in range(1, MAX_SEQUENCE+1):    # this is a simple enumeration, no sorting
        for (key, value) in modes.items():
            if key in skip_modes:
                continue
            if getattr(radarform, value + '_seq').data == i and getattr(radarform, value).data is True:
                modestring += key
    if len(modestring) > 0:
        res = f' -modes {modestring}'
    return res

def preserved_radar_options(options):
    # options not managed by the web form are kept. They are re-serialized from the parsed values,
    # so that every form argparse accepts (abbreviations, attached values like -y50) is handled.
    parser = argparse.ArgumentParser(exit_on_error=False)
    arguments.add(parser)
    args = parser.parse_args(shlex.split(options))
    result = []
    for flag, dest in (('-api', 'buttonapi'), ('-sim', 'simulation'), ('-cosim', 'cosimulation')):
        if getattr(args, dest):
            result.append(flag)
    if args.aircraftsim is not None:
        result.extend(['-airsim', args.aircraftsim])
    return shlex.join(result)


def write_arguments(rf):
    options = read_options_in_file(START_RADAR_FILE, RADAR_COMMAND)
    app_options = read_options_in_file(START_RADAR_FILE, RADARAPP_COMMAND)
    if options is None or app_options is None:
        return False
    try:
        preserved = preserved_radar_options(options)
        app_tokens = shlex.split(app_options)
        app_args = ap.parse_args(app_tokens)
    except (SystemExit, argparse.ArgumentError, ValueError) as e:
        rlog.error(f'Radar-app: Cannot preserve radar options: {e}')
        return False
    new_options_app = app_option_string(rf)
    if any(token.split('=', 1)[0] in ('-v', '--verbose') for token in app_tokens):
        new_options_app += f' -v {app_args.verbose}'
    rlog.debug(f'New option string for radar web: "{new_options_app}"')
    if modify_line_in_file(START_RADAR_FILE, RADARAPP_COMMAND, new_options_app) is False:
        return False
    new_options = build_option_string(rf)
    if preserved:
        new_options += ' ' + preserved
    rlog.debug(f'New option string for radar: "{new_options}"')
    if modify_line_in_file(START_RADAR_FILE, RADAR_COMMAND, new_options) is False:
        return False
    return True

def build_option_string(rf):
    out = f'-d {rf.display.data}'
    if rf.connection_mode.data == 'stratux':
        out += f' -c {rf.stratux_ip.data}'
    elif rf.connection_mode.data == 'ble':
        ble_addr = (rf.ble_address.data or '').strip()
        if len(ble_addr) > 0:
            out += f' -ble {ble_addr}'
    elif rf.connection_mode.data == 'standalone':
        out += ' --nostratux'
    out += build_mode_string(rf)
    if rf.ground_mode.data is True:
        out += ' -n'
    if rf.full_circle.data is True:
        out += ' -e'
    if rf.registration.data is True:
        out += ' -r'
    if rf.bluetooth.data is True:
        out += ' -b'
    if rf.external_sound.data is True:
        if rf.sound_volume.data < 0 or rf.sound_volume.data > 100:
            rf.sound_volume.data = 50
        out += f' -y {rf.sound_volume.data}'
        if rf.all_mixers.data != 'other':
            out += f' -mx {shlex.quote(rf.all_mixers.data)}'
        elif len(rf.mixername.data) > 0:
            out += f' -mx {shlex.quote(rf.mixername.data)}'
    if rf.speakdistance.data is True:
        out += ' -sd'
    if rf.groundsensor.data is True:
        out += ' -gd'
        if rf.ground_distance_mode.data == 'fixed':
            out += f' -fd {rf.fixed_ground_distance.data}'
        else:
            out += f' -fb {rf.fallback_ground_distance.data}'
    if rf.groundbeep.data is True:
        out += ' -gb'
    if rf.countdown.data is True:
        out += ' -cd'
    if rf.gearindicate.data is True:
        out += ' -gi'
    if rf.darkmode.data is True:
        out += ' --dark'
    if rf.reset16pin.data is True:
        out += ' --reset16'
    if rf.no_cowarner.data is True:
        out += ' -nc'
    if rf.coindicate.data is True:
        out += ' -ci'
    if rf.coi2c0.data is True:
        out += ' -cb0'
    if rf.no_flighttime.data is True:
        out += ' -nf'
    if rf.advanced_collision_detection.data is True:
        out += ' -acd'
    if rf.resoladv.data is True:
        out += ' -ra'
    if rf.trafficadv.data is True:
        out += ' -ta'
    if rf.checklist.data is True and len(rf.checklist_filename.data) > 0:
        out += f' -chl {secure_filename(rf.checklist_filename.data)}'
    if rf.autorefresh.data != '0':
        out += f' -ref {rf.autorefresh.data}'
    if rf.logging.data is True:
        out += ' -v 1'      # only level 1 supported via radar app to keep it simple
        out += ' -log'   # send log to standard log file
    return out


def do_reboot():
    rlog.debug('Rebooting now')
    subprocess.run(["sudo", "reboot"])


def restart_radar():    # shutdown after some seconds to give the option for a web response
    rlog.debug(f'Starting reboot in {REBOOT_TIMEOUT} seconds')
    reboot = threading.Timer(REBOOT_TIMEOUT, do_reboot)
    reboot.start()

result_message = "Wait"
local_checklist_filename = ""

@app.route('/')
@app.route('/', methods=['GET', 'POST'])
def index():
    global result_message
    global local_checklist_filename

    watchdog.refresh()
    radar_form = RadarForm(cards_and_mixers(), stratux_mode)
    update_ble_device_choices(radar_form)
    rlog.debug(f'index(): webtimeout is {radar_form.webtimeout.data}')
    rlog.debug(f'index(): stratux-ip is {radar_form.stratux_ip.data}')
    if request.method == 'POST' and radar_form.scan_ble_devices.data is True:
        rlog.debug('BLE scan requested by user')
        found_devices, timed_out = scan_ble_devices()
        update_ble_device_choices(radar_form)
        if timed_out and len(found_devices) > 0:
            flash(Markup(f'BLE scan timed out - showing {len(found_devices)} partial result(s).'), 'warning')
        elif timed_out:
            flash(Markup('BLE scan timed out - no matching devices found before timeout.'), 'warning')
        elif len(found_devices) > 0:
            flash(Markup(f'Found {len(found_devices)} BLE device(s) with service FFE0.'), 'success')
        else:
            flash(Markup('No BLE devices found with service FFE0.'), 'warning')
        return render_template('index.html', radar_form=radar_form, on_stratux=stratux_mode)
    if request.method == 'POST' and radar_form.connection_mode.data != 'stratux':
        if radar_form.connection_mode.data == 'ble':
            ble_address = (radar_form.ble_address.data or '').strip()
            if len(ble_address) == 0:
                selected_choice = (radar_form.ble_device_choice.data or '').strip()
                known_choices = radar_form.ble_device_choice.choices or []
                is_known_choice = any(len(choice) > 0 and choice[0] == selected_choice for choice in known_choices)
                if is_known_choice and BLE_ADDRESS_RE.fullmatch(selected_choice):
                    radar_form.ble_address.data = selected_choice
        # These fields are disabled in the browser for non-Stratux modes.
        # Keep deterministic values so NumberRange validators do not fail on None.
        if radar_form.status_seq.data is None:
            radar_form.status_seq.data = 1
        if radar_form.stratux_seq.data is None:
            radar_form.stratux_seq.data = 1
    is_valid_submit = radar_form.validate_on_submit()
    if is_valid_submit is not True:   # GET request or validation errors
        if request.method == 'POST':
            rlog.debug(f'index(): form validation failed: {radar_form.errors}')
        else:
            read_arguments(radar_form)
            read_app_arguments(radar_form)
            update_ble_device_choices(radar_form)
        rlog.debug(f'index() after read_arguments: stratux-ip is {radar_form.stratux_ip.data}')
    else:
        rlog.debug(f'index() in else for POST: stratux-ip is {radar_form.stratux_ip.data}')
        if radar_form.save_restart.data is True:
            if write_arguments(radar_form) is False:
                flash(Markup('File error saving configuration'), 'error')
                return redirect(url_for('index'))
            flash(Markup('Configuration saved!'), 'success')
            read_arguments(radar_form)  # reread arguments to get sequence nice
            read_app_arguments(radar_form)
            restart_radar()
            result_message = 'Rebooting Radar. Please wait ...'
            return redirect(url_for('result'))
        elif radar_form.save.data is True:
            if write_arguments(radar_form) is False:
                flash(Markup('File error saving configuration'), 'error')
                return redirect(url_for('index'))
            flash(Markup('Configuration successfully saved!'), 'success')
            read_arguments(radar_form)   # reread arguments to get sequence nice
            read_app_arguments(radar_form)
            return redirect(url_for('index'))
        elif radar_form.restart.data is True:
            flash(Markup('Rebooting radar ..'), 'success')
            restart_radar()
            result_message = "Rebooting Radar. Please wait  ..."
            return redirect(url_for('result'))
        elif radar_form.upload_checklist.data is True:
            local_checklist_filename = secure_filename(radar_form.checklist_filename.data)
            return redirect(url_for('checklist'))
        elif radar_form.download_checklist.data is True:
            rlog.debug(f'Sending file: {arguments.FULL_CONFIG_DIR}/{radar_form.checklist_filename.data}')
            return send_from_directory(arguments.FULL_CONFIG_DIR, radar_form.checklist_filename.data,
                                       mimetype='application/xml', as_attachment=True)
        elif radar_form.display_log.data is True:
            return redirect(url_for('display_log'))
    return render_template('index.html',radar_form=radar_form, on_stratux=stratux_mode)


def validate_uploaded_xml(xml_string):
    try:
        xml_dict = xmltodict.parse(xml_string, force_list=('CHECKLIST', 'ITEM'))
        # force_list ensures that there is a list generated, even if there is only one CHECKLIST or ITEM
    except Exception as e:
        rlog.debug(f'Parsing of xml-checklist failed with error <{str(e)}>. File not uploaded!')
        return "File not uploaded! XML errors in file: " + str(e)
    try:
        xml_dict['ALL_CHECKLISTS']['CHECKLIST']
    except KeyError:
        rlog.debug("Checklist - KeyError understanding dict from xml")
        return("KeyError parsing XML. File not uploaded!")
    rlog.debug('Checklist - XML parsed')
    return None

@app.route('/checklist', methods=['GET', 'POST'])
def checklist():
    watchdog.refresh()
    cf = ChecklistForm()
    if cf.validate_on_submit() is True:  # POST request
        # check if the post request has the file part
        if cf.exit.data is True:
            return redirect(url_for('index'))
        if cf.upload_file.data:
            xml_file = os.path.join(arguments.FULL_CONFIG_DIR, secure_filename(cf.filename.data))
            xml_file_tmp = xml_file + ".tmp"
            try:
                cf.upload_file.data.save(xml_file_tmp)
                # FileField is somehow buggy, so no read before the save, thus we save to .tmp
                with open(xml_file_tmp, 'r') as cl_file:
                    xml_string = cl_file.read()
                error = validate_uploaded_xml(xml_string)
                if error is not None:
                    rlog.debug(f'Error {error} in xml, removing temp file {xml_file_tmp}')
                    os.remove(xml_file_tmp)
                    flash(Markup(error), 'error')
                    return redirect(url_for('checklist'))
                # parsing successful, now save
                rlog.debug(f'Checklist - storing checklist on target destination {xml_file}')
                os.rename(xml_file_tmp, xml_file)
                flash(Markup(f'Checklist successully uploaded to {secure_filename(cf.filename.data)}'), 'success')
                return redirect(url_for('checklist'))
            except FileNotFoundError:
                flash(Markup(f'File not found: {os.path.basename(xml_file)}'), 'error')
                return redirect(url_for('checklist'))
            except PermissionError:
                flash(Markup(f'Permission Error: {os.path.basename(xml_file)}'), 'error')
                return redirect(url_for('checklist'))
            except Exception as e:
                # Allgemeine Ausnahmebehandlung
                flash(Markup(f'File Error: {e} '), 'error')
                return redirect(url_for('checklist'))
        else:
            flash(Markup('No file provided!'), 'error')
            return redirect(url_for('checklist'))
    return render_template('checklist.html', checklist_form = cf)


@app.route('/result', methods=['GET', 'POST'])
def result():
    watchdog.refresh()
    return render_template('result.html', result_message=result_message, countdown=150)

@app.route('/display_log', methods=['GET', 'POST'])
def display_log():
    watchdog.refresh()
    dlf = DisplayLogForm()
    if dlf.validate_on_submit() is True:  # POST request
        # check if the post request has the file part
        if dlf.exit.data is True:
            return redirect(url_for('index'))
        if dlf.reload.data is True:
            return redirect(url_for('display_log'))
    try:
        with open(arguments.FULL_LOG_FILE, "r") as f:
            content = f.read()
    except FileNotFoundError:
        content = f"Log file {arguments.FULL_LOG_FILE} not found."
    except Exception as e:
        content = f"Error reading log file: {str(e)}"
    return render_template('display_log.html', display_log_form=dlf, content=content)

if __name__ == '__main__':
    print("Radar Display Web Configuration Server " + RADAR_WEB_VERSION + " running ...")
    logging_init()
    ap = argparse.ArgumentParser(description='Stratux radar web configuration')
    ap.add_argument("-t", "--timer", type=int, required=False,
                    help="Inactivity timer after which server will shut down", default=10)
    ap.add_argument("-v", "--verbose", type=int, required=False, help="Debug level [0-1]", default=0)
    ap.add_argument("-s", "--stratux", required=False, help="Configuration for radar directly on stratux",
                    action="store_true", default=False)
    args = vars(ap.parse_args())
    flask_debug = False
    if args['verbose'] == 0:
        flask_debug = False
        rlog.setLevel(logging.INFO)
    elif args['verbose'] == 1:
        flask_debug = True
        rlog.setLevel(logging.DEBUG)  # log events without situation and aircraft
    stratux_mode = args['stratux']
    shutdown_timer = 60 * args['timer']
    rlog.debug(f"radar-web: setting watchdog timer to {shutdown_timer} seconds")
    watchdog = Watchdog(shutdown_timer)
    if shutdown_timer > 0:  # if zero: set no timeout
        watchdog.start()
    if shutdown_timer < 0:
        rlog.debug("radar-web: not starting")
        watchdog.do_expire()   # do not start at all, terminate nginx and this process

    rlog.debug("radar-web: sudo systemctl start nginx")
    os.system('sudo systemctl start nginx')  # just in case it has been stopped before
    rlog.debug("radar-web: starting flask app")
    app.run(debug=False)
