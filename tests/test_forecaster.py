import unittest

from inference_autoscaling_bench.forecaster import Arrivals, PodCount


class ArrivalsTests(unittest.TestCase):
    def test_the_first_look_counts_nothing(self):
        arrivals = Arrivals()
        self.assertEqual(arrivals.observe({"a": PodCount(100, 5)}), 0.0)
        self.assertEqual(arrivals.total, 0.0)

    def test_arrivals_are_finished_requests_plus_the_change_in_the_system(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(100, 5)})
        # 12 finished, and the system grew from 5 to 8: 15 arrived
        self.assertEqual(arrivals.observe({"a": PodCount(112, 8)}), 15.0)
        # 10 finished, and it shrank from 8 to 2: 4 arrived
        self.assertEqual(arrivals.observe({"a": PodCount(122, 2)}), 4.0)
        self.assertEqual(arrivals.total, 19.0)

    def test_a_new_pod_brings_all_of_its_own(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(10, 1)})
        self.assertEqual(arrivals.observe({"a": PodCount(10, 1), "b": PodCount(3, 2)}), 5.0)

    def test_a_pod_that_is_gone_is_left_out(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(10, 1), "b": PodCount(20, 6)})
        # b's six requests in the system are not counted as leaving: what b finished after the last look is not known
        self.assertEqual(arrivals.observe({"a": PodCount(14, 1)}), 4.0)

    def test_a_counter_that_resets_counts_from_zero(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(500, 3)})
        self.assertEqual(arrivals.observe({"a": PodCount(4, 2)}), 6.0)

    def test_arrivals_never_go_negative(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(10, 8)})
        # in the system fell by more than finished rose: a sample from two different moments; nothing arrived
        self.assertEqual(arrivals.observe({"a": PodCount(11, 2)}), 0.0)
