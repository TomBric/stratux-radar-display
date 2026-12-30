#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# testmodule for the kalman filters and the own climb rate of collisiondetect.py
# usage:   python3 test_collision_filters.py

import os
import random
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'main'))
import collisiondetect


class FilterTest(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        patcher = patch.object(collisiondetect.time, 'monotonic', lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.random = random.Random(1)

    def message(self, ac, dist, alt=5000, interval=1.0):    # like radar.py: last_contact_timestamp is set before
        self.now += interval
        age = self.random.uniform(0, 0.3)
        ac.update(gps_distance=dist, alt=alt, hdiff=round((alt - 5000) / 100),
                  last_contact_timestamp=self.now - age, last_alt_timestamp=self.now - age)
        return collisiondetect.update_traffic_adaptive(ac)

    def test_closing_speed_does_not_depend_on_age(self):    # 180 kt are 0.05 nm/s
        ac = {}
        for i in range(80):
            dist, velocity, _ = self.message(ac, 6 - 0.05 * i)
        self.assertAlmostEqual(dist, 6 - 0.05 * 79, 2)
        self.assertAlmostEqual(velocity, -0.05, 3)

    def test_outliers_do_not_change_the_filter(self):
        ac = {}
        for i in range(60):
            dist, velocity, _ = self.message(ac, 25 if i in (50, 51, 52, 53, 54) else 6 - 0.05 * i)
            if i >= 40:
                self.assertAlmostEqual(dist, 6 - 0.05 * i, 1)
                self.assertAlmostEqual(velocity, -0.05, 2)

    def test_reset_after_many_outliers(self):
        ac = {}
        for i in range(20):
            self.message(ac, 2.0)
        for i in range(11):
            dist, _, _ = self.message(ac, 9.0, interval=0.5)
        self.assertEqual(dist, 9.0)

    def test_vertical_speed(self):    # 600 ft/min, a new altitude only with each 5th message
        ac = {}
        for i in range(300):
            self.now += 0.2
            alt_time = self.now - self.now % 1
            ac.update(gps_distance=3.0, alt=4000 + 10 * alt_time,
                      last_alt_timestamp=alt_time + self.random.uniform(0, 0.005))
            _, _, v_fpm = collisiondetect.update_traffic_adaptive(ac)
        self.assertAlmostEqual(v_fpm, 600, delta=10)

    def test_own_climb_rate(self):
        climb = collisiondetect.ClimbRate()
        for i in range(600):    # 10 Hz, 500 ft/min
            rate = climb.update(3000 + 500 / 60 * i / 10, 100 + i / 10)
        self.assertAlmostEqual(rate, 500, delta=10)
        self.assertEqual(climb.update(9000, 160.1), 0)    # jump of the altitude: start again

    def test_own_climb_rate_is_used(self):
        # traffic 1000 ft above, own aircraft climbs with 2000 ft/min and is there in 30 s
        ac = {}
        for i in range(60):
            self.message(ac, 4 - 0.05 * i, alt=6000)
        situation = {'own_altitude': 5000, 'vertical_speed': 0.0}
        state = lambda: collisiondetect.calc_modes_tcas_state(dict(ac, gps_distance=1.0), situation)
        self.assertEqual(state(), 'potential_collision')
        situation['climb_rate'] = 2000
        self.assertIn(state(), ('RA', 'TA'))


if __name__ == '__main__':
    unittest.main()
