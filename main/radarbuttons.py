#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PYTHON_ARGCOMPLETE_OK
#
# BSD 3-Clause License
# Copyright (c) 2021, Thomas Breitbach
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

from globals import rlog
from gpiozero import Button, DigitalOutputDevice

btn = None   # will be set in init
gear_down_btn = None   # will be set ini int
ra_indicator = None   # output for resolution advisory indication (option -ra), set in init_collision_indicator
ta_indicator = None   # output for traffic advisory indication (option -ta), set in init_collision_indicator
co_indicator = None   # output for co warning indication (option -ci), set in init_co_indicator

# global constants
HOLD_TIME = 0.8 # time to trigger the hold activity if one button is pressed longer
GEAR_HOLD_TIME = 0.3   # time until gear is indicated to be down
BOUNCE_TIME = 0.05
LEFT = 26
MIDDLE = 20
RIGHT = 21
GEAR_DOWN = 19
CO_INDICATION = 16   # GPIO16, physical pin #36 (ground #34), HIGH on co alarm, LOW otherwise
# collision indication outputs, active low (pulled to GND while RA/TA traffic is present, released otherwise)
# GPIO16 (co indication, -ci) and GPIO13 (UART5 RX of ground sensor on pi4) are already in use, so 5 and 6 are used
RESOL_ADV = 5     # GPIO5, physical pin #29, low while at least one aircraft is in RA (prio 1)
TRAFFIC_ADV = 6   # GPIO6, physical pin #31, low while at least one aircraft is in TA (prio 2)
# all GPIOs (BCM) already used by the radar, to make sure that collision indication does not conflict
USED_GPIOS = {LEFT, MIDDLE, RIGHT, GEAR_DOWN,
              CO_INDICATION,           # co warning indication (cowarner.py)
              0, 1, 2, 3,              # I2C bus 0 and 1 (co sensor)
              7, 8, 9, 10, 11,         # SPI (displays)
              17, 18, 23, 24, 25,      # epaper RST, PWR, RST alternative, BUSY, DC
              12, 13, 14, 15}          # UART5 (ground sensor on pi4) and UART0

button_api_active = False
last_api_input = 0, 0


# section for button api, only used when option "-api" is set
# to trigger interactively you can use CURL
# e.g. to trigger middle-long:
# curl -s -o /dev/null -X POST -H "Content-Type: application/x-www-form-urlencoded" -d "middle_long=Middle Long" http://192.168.10.15/api
# e.g. to trigger right-short:
# curl -s -o /dev/null -X POST -H "Content-Type: application/x-www-form-urlencoded" -d "right_short=Right Short" http://192.168.10.15/api
def create_api_app():
    # all api related imports and definitions are done here, so nothing is loaded without option "-api"
    from flask import Flask, render_template
    from flask_wtf import FlaskForm
    from wtforms.fields import SubmitField
    from flask_bootstrap import Bootstrap5

    app = Flask(__name__, template_folder='radar-web/templates')
    app.secret_key = 'radar-api'
    # Bootstrap configuration
    app.config['BOOTSTRAP_SERVE_LOCAL'] = True      # use local instances of css etc.
    app.config['BOOTSTRAP_USE_MINIFIED'] = True
    app.config['BOOTSTRAP_BTN_STYLE'] = 'primary'
    app.config['BOOTSTRAP_BTN_SIZE'] = 'sm'
    app.config['WTF_CSRF_ENABLED'] = False    # to enable api call without csrf token
    Bootstrap5(app)

    class ApiForm(FlaskForm):
        left_short =   SubmitField('  Left Short ')
        left_long =    SubmitField('  Left Long  ')
        middle_short = SubmitField(' Middle Short')
        middle_long =  SubmitField(' Middle Long ')
        right_short =  SubmitField(' Right Short ')
        right_long =   SubmitField(' Right Long  ')

    @app.route('/api', methods=['GET', 'POST'])
    def api():
        global last_api_input

        api_form = ApiForm()
        if api_form.validate_on_submit() is True:  # POST request
            if api_form.left_short.data is True:
                last_api_input = 1, 0
            elif api_form.left_long.data is True:
                last_api_input = 2, 0
            elif api_form.middle_short.data is True:
                last_api_input = 1, 1
            elif api_form.middle_long.data is True:
                last_api_input = 2, 1
            elif api_form.right_short.data is True:
                last_api_input = 1, 2
            elif api_form.right_long.data is True:
                last_api_input = 2, 2
            else:
                last_api_input = 0, 0
        rlog.debug(f"API: api_input={last_api_input}")
        return render_template('api.html', api_form=api_form)

    return app


def read_api_input():
    global last_api_input

    if not button_api_active:
        return 0, 0
    else:
        ret = last_api_input
        last_api_input = 0, 0
        return ret


def run_flask():
    import subprocess

    rlog.debug(f"radar-buttons: sudo systemctl start nginx")
    res = subprocess.run(["sudo", "systemctl", "start", "nginx"], check=False)
    if res.returncode != 0:
        rlog.error(f"radarbuttons: Failed to start nginx, return code: {res.returncode}")
    else:
        rlog.debug(f"radarbuttons: starting flask app")
    create_api_app().run(port=5001, debug=False, use_reloader=False)


class RadarButton:
    def __init__(self,gpio_number):
        self.btn = Button(gpio_number, bounce_time=BOUNCE_TIME, hold_time=HOLD_TIME)
        self.short = False
        self.long = False
        self.already_triggered = False
        self.btn.when_released = self.released
        self.btn.when_held = self.held

    def released(self):
        if not self.already_triggered:
            self.short = True
        else:
            self.already_triggered = False

    def held(self):
        self.long = True
        self.already_triggered = True

    def check_button(self):
        if self.long:
            self.long = False
            return 2
        if self.short:
            self.short = False
            return 1
        return 0

    def close(self):
        self.btn.close()


def init(button_api):
    global btn
    global button_api_active

    try:
        btn = [RadarButton(LEFT), RadarButton(MIDDLE), RadarButton(RIGHT)]
    except Exception as e:
        rlog.debug(f"ERROR: GPIO-Pins busy! No input possible. Please clarify! ({e})")
        return False  # indicate errors
    rlog.debug("Radarbuttons: Initialized.")
    if button_api: # start an api for the buttons
        button_api_active = True
        import threading   # for flask server in case of button api
        rlog.debug("Radarbuttons UI: Starting button API via flask")
        flask_thread = threading.Thread(target=run_flask)
        flask_thread.daemon = True # to stop the thread when the main program stops
        flask_thread.start()
    return True    # indicate everything is fine


def check_buttons():  # returns 0=nothing 1=short press 2=long press and returns Button (0,1,2)
    if btn is None:
        return read_api_input()
    for index, but in enumerate(btn):
        stat = but.check_button()
        if stat > 0:
            rlog.debug(f"Button pressed: {'LEFT' if index==0 else 'MIDDLE' if index==1 else 'RIGHT'} {'SHORT' if stat==1 else 'LONG'}")
            return stat, index
    # nothing pressed, now also check button_api
    return read_api_input()


def gear_is_down():
    return gear_down_btn.is_held if gear_down_btn is not None else False

def init_gear_indicator():
    global gear_down_btn

    try:
        gear_down_btn = Button(GEAR_DOWN, bounce_time=BOUNCE_TIME, hold_time=GEAR_HOLD_TIME)
    except Exception as e:
        rlog.debug("Radarbuttons ERROR: GPIO-Pin {0} for gear down indication busy! Please clarify! ({1})".format(GEAR_DOWN, e))
        return False
    rlog.debug("Radarbuttons: Gear down indicator on GPIO{0} initialized.".format(GEAR_DOWN))
    return True

def release_gear_indicator():
    global gear_down_btn

    if gear_down_btn is not None:
        gear_down_btn.close()
        gear_down_btn = None
        rlog.debug("Radarbuttons: Gear down indicator released.")


class GpioIndicator:
    # indication output, starts inactive
    # active_high=False: pin is pulled to LOW while indication is active, HIGH otherwise (RA, TA)
    # active_high=True: pin is HIGH while indication is active, LOW otherwise (CO)
    def __init__(self, gpio_number, name, active_high=False):
        self.gpio = gpio_number
        self.name = name
        self.out = DigitalOutputDevice(gpio_number, active_high=active_high, initial_value=False)

    def set(self, active):
        if active != self.out.is_active:
            if active:
                self.out.on()
            else:
                self.out.off()
            level = 'HIGH' if active == self.out.active_high else 'LOW'
            rlog.debug(f"Radarbuttons: {self.name} indication on GPIO{self.gpio} "
                       f"{'active' if active else 'released'} ({level})")

    def close(self):
        self.out.off()
        self.out.close()


def init_collision_indicator(resol_adv, traffic_adv):
    # initialize gpio outputs for RA (option -ra) and TA (option -ta) indication, returns True if all requested are ok
    global ra_indicator, ta_indicator

    ok = True
    for requested, gpio, name in ((resol_adv, RESOL_ADV, 'RA'), (traffic_adv, TRAFFIC_ADV, 'TA')):
        if not requested:
            continue
        try:
            indicator = GpioIndicator(gpio, name)
        except Exception as e:
            rlog.debug(f"Radarbuttons ERROR: GPIO-Pin {gpio} for {name} indication busy! Please clarify! ({e})")
            ok = False
            continue
        if name == 'RA':
            ra_indicator = indicator
        else:
            ta_indicator = indicator
        rlog.debug(f"Radarbuttons: {name} indicator on GPIO{gpio} initialized.")
    return ok


def collision_indication(ra_active, ta_active):
    # set outputs according to collision state: active (LOW) as long as aircraft with prio RA/TA exist
    if ra_indicator is not None:
        ra_indicator.set(ra_active)
    if ta_indicator is not None:
        ta_indicator.set(ta_active)


def release_collision_indicator():
    global ra_indicator, ta_indicator

    for indicator in (ra_indicator, ta_indicator):
        if indicator is not None:
            indicator.close()
    ra_indicator = None
    ta_indicator = None


def init_co_indicator():
    # initialize gpio output for co warning indication (option -ci), returns True if ok
    global co_indicator

    try:
        co_indicator = GpioIndicator(CO_INDICATION, 'CO', active_high=True)
    except Exception as e:
        rlog.debug(f"Radarbuttons ERROR: GPIO-Pin {CO_INDICATION} for CO indication busy! Please clarify! ({e})")
        return False
    rlog.debug(f"Radarbuttons: CO indicator on GPIO{CO_INDICATION} initialized.")
    return True


def co_indication(active):
    # set CO output: HIGH as long as co alarm is present
    if co_indicator is not None:
        co_indicator.set(active)


def release_co_indicator():
    global co_indicator

    if co_indicator is not None:
        co_indicator.close()
        co_indicator = None
        rlog.debug("Radarbuttons: CO indicator released.")


def explicit_release_on_exit():
    # release all acquired gpios
    release_collision_indicator()
    release_co_indicator()
    if btn is None:
        return
    for but in btn:
        but.close()
