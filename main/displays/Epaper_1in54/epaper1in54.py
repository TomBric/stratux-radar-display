#!/usr/bin/python3
# BSD 3-Clause License
# Copyright (c) 2026, Thomas Breitbach https://github.com/TomBric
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
#
# Based on work from Waveshare and Mike Causer
# Copyright (c) 2017 Waveshare
# Copyright (c) 2018 Mike Causer https://github.com/mcauser/micropython-waveshare-epaper
#
# Driver for the Waveshare 1.54 inch epaper V2, ported from epaper1in54.py of radar-esp32.
# Command sequences and waveform tables should be kept identical in both projects.

import numpy
from . import epdconfig

# Display resolution
EPD_WIDTH = 200
EPD_HEIGHT = 200

# Display commands
DRIVER_OUTPUT_CONTROL = 0x01
DEEP_SLEEP_MODE = 0x10
DATA_ENTRY_MODE_SETTING = 0x11
SW_RESET = 0x12
MASTER_ACTIVATION = 0x20
DISPLAY_UPDATE_CONTROL_2 = 0x22
WRITE_RAM = 0x24
WRITE_LUT_REGISTER = 0x32
BORDER_WAVEFORM_CONTROL = 0x3C
SET_RAM_X_ADDRESS_START_END_POSITION = 0x44
SET_RAM_Y_ADDRESS_START_END_POSITION = 0x45
SET_RAM_X_ADDRESS_COUNTER = 0x4E
SET_RAM_Y_ADDRESS_COUNTER = 0x4F

BUSY = 1  # 1=busy, 0=idle


class EPD:
    def __init__(self, reset16=False):
        self.reset_pin = 23 if reset16 else epdconfig.RST_PIN
        epdconfig.set_reset_pin(self.reset_pin)
        self.dc_pin = epdconfig.DC_PIN
        self.busy_pin = epdconfig.BUSY_PIN
        self.width = EPD_WIDTH
        self.height = EPD_HEIGHT
        self.powered = False   # True: SPI is open and the panel is switched on

    LUT_FULL_UPDATE = bytes(b'\x80\x48\x40\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                            b'\x40\x48\x80\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                            b'\x80\x48\x40\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                            b'\x40\x48\x80\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                            b'\x0A\x00\x00\x00\x00\x00\x00'
                            b'\x08\x01\x00\x08\x01\x00\x02'
                            b'\x0A\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x00\x00\x00\x00\x00\x00\x00'
                            b'\x22\x22\x22\x22\x22\x22\x00\x00\x00'
                            b'\x22\x17\x41\x00\x32\x20')
    LUT_PARTIAL_UPDATE = bytes(b'\x00\x40\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                               b'\x80\x80\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                               b'\x40\x40\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x80\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'
                               b'\x0F\x00\x00\x00\x00\x00\x00'
                               b'\x01\x01\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x00\x00\x00\x00\x00\x00\x00'
                               b'\x22\x22\x22\x22\x22\x22\x00\x00\x00'
                               b'\x02\x17\x41\xB0\x32\x28')

    # chip select is handled by the SPI driver

    def _command(self, command, data=None):
        epdconfig.digital_write(self.dc_pin, 0)
        epdconfig.spi_writebyte([command])
        if data is not None:
            self._data(data)

    def _data(self, data):   # write a full buffer
        epdconfig.digital_write(self.dc_pin, 1)
        epdconfig.spi_writebyte2(data)

    def set_windows(self, xstart, ystart, xend, yend):
        self._command(SET_RAM_X_ADDRESS_START_END_POSITION, bytes(((xstart >> 3) & 0xFF, (xend >> 3) & 0xFF)))
        self._command(SET_RAM_Y_ADDRESS_START_END_POSITION,
                      bytes((ystart & 0xFF, (ystart >> 8) & 0xFF, yend & 0xFF, (yend >> 8) & 0xFF)))

    def set_cursor(self, xstart, ystart):
        self._command(SET_RAM_X_ADDRESS_COUNTER, bytes((xstart & 0xFF,)))
        self._command(SET_RAM_Y_ADDRESS_COUNTER, bytes((ystart & 0xFF, (ystart >> 8) & 0xFF)))

    def init(self):   # clears the panel completely, then switches to partial updates
        self._init_full()
        self.clear(0xFF)
        self._init_partial()
        self.clear(0xFF)
        self._set_addressing()

    def _init_full(self):
        if not self.powered:
            epdconfig.module_init()
            self.powered = True
        self._reset()
        self.wait_until_idle()
        self._command(SW_RESET)
        self.wait_until_idle()

        self._command(DRIVER_OUTPUT_CONTROL, b'\xC7\x00\x01')
        self._command(DATA_ENTRY_MODE_SETTING, b'\x01')
        self.set_windows(0, self.height - 1, self.width - 1, 0)
        self._command(BORDER_WAVEFORM_CONTROL, b'\x01')
        self._command(0x18, b'\x80')   # internal temperature sensor
        self._command(DISPLAY_UPDATE_CONTROL_2, b'\xB1')
        self._command(MASTER_ACTIVATION)
        self.set_cursor(0, self.height - 1)
        self.wait_until_idle()
        self._set_lut(self.LUT_FULL_UPDATE)

    def _init_partial(self):
        self._reset()
        self.wait_until_idle()
        self._set_lut(self.LUT_PARTIAL_UPDATE)
        self._command(0x37, b'\x00\x00\x00\x00\x00\x40\x00\x00\x00\x00')
        self._command(BORDER_WAVEFORM_CONTROL, b'\x80')
        self._command(DISPLAY_UPDATE_CONTROL_2, b'\xC0')
        self._command(MASTER_ACTIVATION)
        self.wait_until_idle()

    def _set_addressing(self):   # rotation 0 of the esp32 driver, the image itself is rotated in getbuffer()
        self._command(DATA_ENTRY_MODE_SETTING, b'\x01')   # X first, X increment, Y decrement
        self.set_windows(0, self.height - 1, self.width - 1, 0)
        self.set_cursor(0, self.height - 1)

    def _reset(self):
        epdconfig.digital_write(self.reset_pin, 1)
        epdconfig.delay_ms(200)
        epdconfig.digital_write(self.reset_pin, 0)
        epdconfig.delay_ms(5)
        epdconfig.digital_write(self.reset_pin, 1)
        epdconfig.delay_ms(200)

    def _set_lut(self, lut):
        self._command(WRITE_LUT_REGISTER, lut[0:153])
        self._command(0x3f, lut[153:154])
        self._command(0x03, lut[154:155])
        self._command(0x04, lut[155:158])
        self._command(0x2c, lut[158:159])

    def busy(self):
        return epdconfig.digital_read(self.busy_pin) == BUSY

    def wait_until_idle(self):
        while self.busy():
            epdconfig.delay_ms(20)

    def clear(self, color):
        self._command(WRITE_RAM, bytes((color,)) * (self.width // 8 * self.height))
        self._command(DISPLAY_UPDATE_CONTROL_2, b'\xC7')
        self._command(MASTER_ACTIVATION)
        self.wait_until_idle()

    def getbuffer(self, image):   # image in mode '1' with the size of the panel
        return numpy.packbits(numpy.rot90(numpy.asarray(image)))

    def display_part(self, buf):   # starts the update, check busy() for the end
        self.wait_until_idle()     # the panel ignores commands during an update
        self._command(WRITE_RAM, buf)
        # 0xFC: load temperature and the waveform of the panel for partial updates, keep the analog part switched on.
        # This gives a better contrast than 0xCF, which uses LUT_PARTIAL_UPDATE
        self._command(DISPLAY_UPDATE_CONTROL_2, b'\xFC')
        self._command(MASTER_ACTIVATION)

    def sleep(self):   # to wake up call init()
        self._command(DEEP_SLEEP_MODE, b'\x01')
        epdconfig.module_exit()
        self.powered = False
