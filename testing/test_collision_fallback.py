#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# testmodule for the collision detection of radar.py with incomplete data of the aircraft
# usage:   python3 test_collision_fallback.py

import importlib
import json
import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'main'))


def import_radar():     # modules of the Raspberry are replaced, if they are not available
    while True:
        try:
            return importlib.import_module('radar')
        except ModuleNotFoundError as e:
            sys.modules[e.name] = MagicMock()


radar = import_radar()


class FallbackTest(unittest.TestCase):
    def setUp(self):
        self.spoken = []
        radar.radarbluez = MagicMock()
        radar.radarbluez.speak = radar.radarbluez.priority_speak = lambda text, *_: self.spoken.append(text)
        radar.display_control = MagicMock()
        radar.display_control.next_arcposition.return_value = 0
        radar.max_pixel = 200
        radar.global_config['distance_warnings'] = False
        radar.all_ac.clear()
        radar.situation.update(gps_active=True, latitude=50.0, longitude=8.0, own_altitude=3000, course=0,
                               gps_speed=120, RadarRange=5, RadarLimits=50000, vertical_speed=0, climb_rate=0)
        self.advanced(True)

    def advanced(self, value):
        radar.args = {'advanced_collision_detection': value}

    def prio(self, **values):      # aircraft is 1.8 nm north
        traffic = {'Icao_addr': 1, 'Tail': 'D-EABC', 'Lat': 50.03, 'Lng': 8.0, 'Alt': 3000, 'Position_valid': True,
                   'Speed_valid': False, 'Speed': 0, 'Track': 0, 'Vvel': 0, 'Age': 0.1, 'AgeLastAlt': 0.1,
                   'Last_source': 1, 'DistanceEstimated': 3000}
        traffic.update(values)
        radar.new_traffic(json.dumps(traffic))
        return radar.all_ac[1]['prio']

    def test_no_speed(self):       # simple detection, but only within 1000 ft
        for alt, prio in ((33000, 4), (4100, 4), (4000, 2), (2000, 2), (1900, 4)):
            self.assertEqual(self.prio(Alt=alt), prio, alt)
        radar.situation['RadarLimits'] = 500     # a smaller limit is still used
        self.assertEqual(self.prio(Alt=3700), 4)
        self.assertNotIn('Clear of conflict', self.spoken)
        radar.situation['RadarLimits'] = 50000
        self.advanced(False)                     # simple detection is not limited
        self.assertEqual(self.prio(Alt=33000), 2)

    def test_last_speed_is_used(self):
        self.assertEqual(self.prio(Speed_valid=True, Speed=400, Track=180), 1)    # 12 s
        self.assertEqual(self.prio(), 1)

    def test_own_aircraft_does_not_move(self):   # no warnings of the advanced detection, as before
        radar.situation['gps_speed'] = 0
        self.assertEqual(self.prio(), 0)

    def test_unknown_altitude(self):             # Stratux sends altitude 0 until it is received
        radar.situation['own_altitude'] = 200
        for advanced in (True, False):
            self.advanced(advanced)
            for speed_valid in (True, False):
                values = dict(Speed_valid=speed_valid, Speed=400, Track=180)
                self.assertEqual(self.prio(Alt=0, **values), 0)
                self.assertEqual(self.prio(Alt=200, AgeLastAlt=35, **values), 0)
        self.assertEqual(self.spoken, [])

    def test_altitude_lost(self):                # this is not clear of conflict
        values = dict(Speed_valid=True, Speed=400, Track=180)
        self.assertEqual(self.prio(**values), 1)
        self.assertEqual(self.prio(AgeLastAlt=35, **values), 0)
        self.assertEqual(len(self.spoken), 1)
        self.assertEqual(self.prio(**values), 1)
        self.assertEqual(self.prio(Lat=49.9, **values), 4)
        self.assertEqual(self.spoken[-1], 'Clear of conflict')

    def test_unknown_distance(self):
        for advanced in (True, False):
            self.advanced(advanced)
            self.assertEqual(self.prio(Position_valid=False, DistanceEstimated=0), 0)
            self.assertNotIn('circradius', radar.all_ac[1])
        self.assertEqual(self.spoken, [])


if __name__ == '__main__':
    unittest.main()
