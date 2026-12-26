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

import os
import re
import subprocess
import alsaaudio
import hashlib
import tempfile
from pathlib import Path
from os import environ
environ['PYGAME_HIDE_SUPPORT_PROMPT'] = '1'  # disable pygame hello message
from queue import PriorityQueue
import threading    # for text to speech so that there is no blocking of other sensor functions during that time
import time
from globals import rlog
import radarui    # to check if radarui.sound_on
# DBus object paths
BLUEZ_SERVICE = 'org.bluez'
ADAPTER_PATH = '/org/bluez/hci0'

# global variables
bus = None
manager = None
adapter = None
bluetooth_active = False
extsound_active = False
bt_devices = 0          # no of active bluetooth devices last time checked via connected devices
mixer = None
global_config = None
sound_queue = None    # external sound queue with priorities, Priority 1 is for RA messages with priority_speak
sound_thread = None
sound_card = None     # number of sound card, is initialized if external_sound_output is True
audio_device = None   # name of audio device selected by mixer name
pygame = None         # imported lazily in sound_init, only if sound output is active
radar_sound_on_sound = None
radar_sound_off_sound = None

# generated speech files are cached, so that pico2wave is not called on every start for fixed texts
TTS_CACHE_DIR = Path.home() / '.cache' / 'stratux-radar-display' / 'tts'

def find_mixer(mixer_name):    # searches for an "Audio" mixer, independent whether it was selected
    found = False
    mix = None
    devicename = None
    for cardno in alsaaudio.card_indexes():
        kwargs = {'cardindex': cardno}
        for m in alsaaudio.mixers(**kwargs):
            rlog.debug("Audio: Available Card:" + alsaaudio.card_name(cardno)[0] + " Mixer: " + m)
            if m == mixer_name:
                rlog.debug("Audio: Selected Mixer:" + alsaaudio.card_name(cardno)[0] + " Mixer: " + m)
                devicename = alsaaudio.card_name(cardno)[0]
                found = True
                break
        if found:   # stop outer loop as well, if first suitable mixer is found
            break
    if not found:
        return -1, None, None

    try:
        master = alsaaudio.Mixer()    # retrieve "Master" mixer, which means pipewire connection itself
    except alsaaudio.ALSAAudioError:
        rlog.debug("Radarbluez: Error setting Master volume to 100%")
    else:
        master.setvolume(100)       # set Master volume for pipewire to 100%

    try:
        mix = alsaaudio.Mixer(mixer_name, **kwargs)
    except alsaaudio.ALSAAudioError:
        rlog.debug("Radarbluez: Could not get mixer '" + mixer_name + "'")
    rlog.debug("Radarbluez: Mixer '" + mixer_name + "' selected")
    return cardno, mix, devicename


def sound_init(config, bluetooth, mixer_name):
    global bluetooth_active
    global extsound_active
    global mixer
    global sound_queue
    global sound_thread
    global sound_card
    global audio_device
    global global_config
    global pygame
    global radar_sound_on_sound, radar_sound_off_sound

    extsound_active = False
    bluetooth_active = False
    radar_sound_on_sound = None
    radar_sound_off_sound = None
    global_config = config
    sound_card, mixer, audio_device = find_mixer(mixer_name)   # search for mixer in any case
    if not mixer:
        rlog.debug("Radarbluez: Mixer not found!")
    else:
        mixer.setvolume(global_config['sound_volume'])
        extsound_active = True
        rlog.debug("Radarbluez: Setting ExtSound to " + str(global_config['sound_volume']))
    if bluetooth:
        bluetooth_active = bluez_init()

    if bluetooth_active or extsound_active:
        import pygame as pygame_module   # slow to import, so only done if sound is used
        pygame = pygame_module
        try:
            pygame.mixer.init()  # for what reason soever, init with a devicename only works after a sucessful init
            #  pygame.mixer.init(devicename=audio_device)  # initialize pygame mixer with devicename
        except pygame.error as error:
            rlog.debug(f"SoundInit: Error pygame.init - {error} ")
        # rlog.debug(f"SoundInit: Mixer initialized with device '{audio_device}'")
        sound_queue = PriorityQueue()
        sound_thread = threading.Thread(target=audio_speaker, args=(sound_queue,))  # external thread that speaks
        sound_thread.start()
        if not global_config.get('nostratux', False):
            welcome_message = "Radar connected"
        elif global_config.get('grounddistance', False):
            welcome_message = "Groundsensor ready"  # only ground sensor working without stratux
        else:
            welcome_message = None   # standalone without ground sensor: nothing to announce
        if welcome_message is not None:
            welcome_sound = prepare_sounds_string(welcome_message)  # prepare sound for welcome message, so that it is cached
            speak_sound(welcome_sound, welcome_message)
        radar_sound_on_sound = prepare_sounds_string("Radar sound on")
        radar_sound_off_sound = prepare_sounds_string("Radar sound off")
    rlog.debug(f"SoundInit: Bluetooth active: {bluetooth_active} ExtSound active: {extsound_active} "
               f"ExtSound volume: {global_config['sound_volume']}.")
    return extsound_active, bluetooth_active


def sound_terminate():
    if sound_queue:
        sound_queue.put((0, 'STOP'))    # top prio
    if sound_thread:
        sound_thread.join()    # wait for termination


def bluez_init():
    global bus
    global manager
    global adapter
    global bluetooth_active

    import pydbus   # imported lazily, only needed for bluetooth
    bus = pydbus.SystemBus()

    if bus is None:
        rlog.debug("Systembus not received")
        return False
    try:
        manager = bus.get(BLUEZ_SERVICE, '/')
        adapter = bus.get(BLUEZ_SERVICE, ADAPTER_PATH)
    except (KeyError, TypeError):
        rlog.debug("Bluetooth: BLUEZ-SERVICE not initialised")
        return False
    bluetooth_active = True
    rlog.debug("Bluetooth: BLUEZ-SERVICE successfully activated.")
    connected_devices()     # check if already devices are connected
    return True


def setvolume(new_volume):
    if mixer is not None:
        mixer.setvolume(new_volume)

def stop_sounds():      # if mute button is pressed, stop immediately sound output and clear queue
    if (extsound_active and global_config['sound_volume'] > 0) or (bluetooth_active and bt_devices > 0):
        pygame.mixer.stop()


def speak(text, speed_percent = 100):
    if (extsound_active and global_config['sound_volume'] > 0) or (bluetooth_active and bt_devices > 0):
        output_text = f"<speed level='{speed_percent}'> {text} </speed>"    # include string for setting speed
        sound_queue.put((2, output_text))
    rlog.debug("Speak: "+text)


def priority_speak(text, speed_percent = 130, pitch_level = 130):
    if (extsound_active and global_config['sound_volume'] > 0) or (bluetooth_active and bt_devices > 0):
        output_text = f"<speed level='{speed_percent}'> <pitch level = '{pitch_level}'> {text} </pitch></speed>"    # include string for setting speed
        sound_queue.put((1, output_text))
    rlog.debug("PrioritySpeak: "+text)


def tts_cached_file(text):   # returns the path of a wave file for text, generated by pico2wave only if not cached
    key = hashlib.sha1(text.encode('utf-8')).hexdigest()
    try:
        TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_dir = TTS_CACHE_DIR
    except OSError:
        cache_dir = Path(tempfile.gettempdir())
    wav = cache_dir / f"radar_{key}.wav"
    if wav.exists() and wav.stat().st_size > 0:
        rlog.debug(f"Radarbluez: Using cached sound file for '{text}': {wav}")
        return wav
    # write to a temporary file first and move it into place atomically, so that a power cut
    # during generation never leaves a truncated file under the final cache name
    tmp = cache_dir / f".radar_{key}.{os.getpid()}.tmp.wav"   # pico2wave requires a .wav suffix
    try:
        pico_result = subprocess.run(["pico2wave", "-w", str(tmp), text])  # generate wave
        if pico_result.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            with open(tmp, 'r+b') as f:
                os.fsync(f.fileno())
            os.replace(tmp, wav)
            try:   # make the rename itself durable
                dir_fd = os.open(cache_dir, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
            rlog.debug(f"Radarbluez: Generated sound file for '{text}': {wav}")
            return wav
    except OSError as error:
        rlog.debug(f"Radarbluez: Error generating sound file for '{text}': {error}")
    tmp.unlink(missing_ok=True)
    return None


def load_cached_sound(text):   # returns a pygame Sound for text, regenerates the cached file once if it is corrupt
    for attempt in range(2):
        wav = tts_cached_file(text)
        if wav is None:
            return None
        try:
            return pygame.mixer.Sound(str(wav))
        except pygame.error as error:
            rlog.debug(f"Radarbluez: Cached sound file for '{text}' unusable ({error}), regenerating.")
            wav.unlink(missing_ok=True)
    return None


def prepare_sounds_tuple(int_tuple):  # done during init without parallel coroutines
    out = []
    if bluetooth_active or extsound_active:
        for i in int_tuple:
            sound = load_cached_sound(str(i))
            if sound is not None:
                out.append(sound)
            else:
                rlog.debug(f"Radarbluez: Error creating sound for tuple element '{i}'.")
    return out


def prepare_sounds_string(tospeak):   # done during init without parallel coroutines
    if bluetooth_active or extsound_active:
        sound = load_cached_sound(tospeak)
        if sound is not None:
            return sound
        rlog.debug("Radarbluez: Error creating sound string.")
    return None

def speak_sound(sound, text=""):    # used to instantly speak sounds which are already prepared (warnings, heights)
    if (extsound_active and global_config['sound_volume'] > 0) or (bluetooth_active and bt_devices > 0):
        if sound is None:
            rlog.error("Radarbluez: Prepared sound unavailable: %s", text)
            return
        pygame.mixer.stop()    # stop conflicting sounds
        sound.play()
    rlog.debug("SpeakSound: " + text)


def audio_speaker(queue):
    rlog.debug("Radarbluez: Audio-Speaker thread active.")
    while True:
        priority, msg = queue.get()
        if msg == 'STOP':
            break
        if radarui.sound_on:    # if not ignore sound, clears queue
            pico_result = subprocess.run(["pico2wave", "-w", "/tmp/radar.wav", msg])  # generate wave
            if pico_result.returncode == 0:
                if (bluetooth_active and bt_devices > 0) or (extsound_active and global_config['sound_volume'] > 0):
                    while pygame.mixer.get_busy():
                        time.sleep(0.05)    # is a different thread, other threads continue, just audio speaker waits
                    pygame.mixer.Sound("/tmp/radar.wav").play()   # serialized via this thread
            else:
                rlog.debug("Radarbluez: Error using pico2wave TTS")
    rlog.debug("Radarbluez: Audio-Speaker thread terminated.")


def connected_devices():
    global bt_devices

    if not bluetooth_active:
        return 0, []
    managed_objects = manager.GetManagedObjects()
    r = re.compile(r'\/org\/bluez\/hci\d*\/dev_(.*)')
    # to match strings like /org/bluez/hci0/dev_58_C9_35_2F_A1_EF
    device_names = []
    for key, value in managed_objects.items():
        m = r.match(key)
        if m is not None:
            if 'org.bluez.Device1' in value:
                if value['org.bluez.Device1']['Connected']:
                    device_names.append(value['org.bluez.Device1']['Name'])
    bt_devices = len(device_names)
    return bt_devices, device_names


def trust_pair_connect(bt_addr):
    res = subprocess.run(["bluetoothctl", "pair", bt_addr])
    if res.returncode != 0:
        rlog.debug("Bluetooth: pair failed for adr " + str(bt_addr))
        return False
    res = subprocess.run(["bluetoothctl", "connect", bt_addr])
    if res.returncode != 0:
        rlog.debug("Bluetooth: pair failed for adr " + str(bt_addr))
        return False
    res = subprocess.run(["bluetoothctl", "trust", bt_addr])
    # trust made at the end due to strange behaviour of bluez
    if res.returncode != 0:
        rlog.debug("Bluetooth: trust failed for adr " + str(bt_addr))
        return False
    return True