#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# testmodule for the PFLAA parsing of ble.py
# usage:   python3 test_ble_pflaa.py

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'main'))
import ble
import dispatcher


class PflaaTest(unittest.TestCase):
    def setUp(self):
        self.received = []
        dispatcher.register_traffic_handler(lambda message: self.received.append(json.loads(message)))
        self.addCleanup(dispatcher.clear_handlers)
        ble.init(None, {'latitude': 50.0, 'longitude': 8.0, 'own_altitude': 3000})

    def parse(self, data):
        checksum = 0
        for char in data:
            checksum ^= ord(char)
        ble.handle_nmea_data(f"${data}*{checksum:02X}")
        self.assertEqual(len(self.received), 1)
        return self.received.pop()

    def test_mode_s(self):     # RelativeEast is empty, RelativeNorth is the estimated distance
        traffic = self.parse('PFLAA,0,5556,,-305,2,3C0004,,,,,9')
        self.assertFalse(traffic['Position_valid'])
        self.assertFalse(traffic['Speed_valid'])
        self.assertEqual(traffic['DistanceEstimated'], 5556)
        self.assertEqual(traffic['Last_source'], ble.TRAFFIC_SOURCE_1090ES)
        self.assertAlmostEqual(traffic['Alt'], 1999.3, 1)

    def test_exactly_north(self):
        traffic = self.parse('PFLAA,0,1852,0,152,2,3D02A4,115,,50,1.5,1')
        self.assertTrue(traffic['Position_valid'])
        self.assertEqual(traffic['DistanceEstimated'], 0)
        self.assertEqual(traffic['Last_source'], ble.TRAFFIC_SOURCE_OGN)
        self.assertGreater(traffic['Lat'], 50.0)
        self.assertAlmostEqual(traffic['Lng'], 8.0)

    def test_position(self):
        traffic = self.parse('PFLAA,0,1234,-567,120,2,3D02A4,115,,25,1.5,3')
        self.assertTrue(traffic['Position_valid'])
        self.assertLess(traffic['Lng'], 8.0)


if __name__ == '__main__':
    unittest.main()
